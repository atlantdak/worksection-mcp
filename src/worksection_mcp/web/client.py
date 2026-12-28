"""Direct HTTP client for the Worksection web app, acting as the signed-in user."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from worksection_mcp.logging_setup import get_logger
from worksection_mcp.web import protocol
from worksection_mcp.web.errors import NotLoggedIn, ProtocolChanged, RequestRejected
from worksection_mcp.web.forms import Form
from worksection_mcp.web.store import SessionStore

logger = get_logger("web")

KEEP_ALIVE_EVERY = 6 * 3600
REFRESH_AFTER = 15 * 60  # seconds; signatures are taken anew before they can go stale
_SIGNATURE = re.compile(r"[0-9a-f]{32}")


class WebClient:
    def __init__(
        self,
        store: SessionStore,
        *,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.store = store
        self._timeout = timeout
        self._transport = transport
        self._http: httpx.AsyncClient | None = None
        self._signed: dict[str, str] = {}
        self.directory = protocol.Directory()
        self.clock_offset = 0
        self.user_id: int | None = None
        self._saved: dict[str, Any] = {}
        self._confirmed_at = 0.0
        self._sent_usid: str | None = None
        self._lock = asyncio.Lock()

    @property
    def _connection(self) -> httpx.AsyncClient:
        if self._http is None:
            raise NotLoggedIn("the web session is not open")
        return self._http

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
        self._http, self._signed = None, {}

    async def ready(self, max_age: float | None = None) -> None:
        """Open the session once and learn the signatures; safe to call every time.
        With max_age, confirm it again when the last confirmation is older."""
        async with self._lock:
            saved = self.store.load()
            if (
                self._http is not None
                and saved["cookies"] == self._saved.get("cookies")
                and (max_age is None or time.monotonic() - self._confirmed_at < max_age)
            ):
                return
            await self.close()  # signed in again elsewhere: start over with the new session
            self._saved = saved
            self._sent_usid = saved["cookies"].get("usid")
            self._http = httpx.AsyncClient(
                base_url=self.store.account_url,
                cookies=saved["cookies"],
                timeout=self._timeout,
                transport=self._transport,
                follow_redirects=False,
                headers={
                    "User-Agent": saved["user_agent"],
                    "X-Requested-With": "XMLHttpRequest",
                    "x-viewport-width": "1440",
                },
            )
            try:
                await self._bootstrap()
            except BaseException:
                await self.close()
                raise

    async def _bootstrap(self) -> None:
        shell = await self._connection.get("/projects/", headers={"X-Requested-With": ""})
        self._signed = protocol.signatures(shell.text)
        answer = (await self._raw("GET", "/ajax/auth/", "login:session")).json()
        if answer.get("status") != "ok":
            raise NotLoggedIn("the saved Worksection session has ended")
        self._confirmed_at = time.monotonic()
        self._keep_cookies()
        self._signed.update(protocol.signatures(answer.get("action", "")))
        config = await self._raw("GET", "/ajax/", "workspace_config:show")
        self.directory = protocol.directory(config.text)
        self.clock_offset = protocol.clock_offset(config.text)
        self.user_id = self._saved.get("user_id")
        self._signed.update(protocol.session_signatures(config.text))
        self._signed.update(protocol.signatures(config.text))

    def _keep_cookies(self) -> None:
        """Save what the server renewed. Called only right after it confirmed the sign-in:
        an ended session also gets a new cookie, and that one must not replace ours."""
        now = {c.name: c.value for c in self._connection.cookies.jar if c.value is not None}
        self._saved = {**self._saved, "cookies": {**self._saved["cookies"], **now}}
        if (
            self.store.load()["cookies"].get("usid") == self._sent_usid
        ):  # nobody signed in anew meanwhile
            self.store.save(
                self._saved["cookies"], self._saved["user_agent"], self._saved.get("user_id")
            )

    async def _raw(
        self,
        method: str,
        path: str,
        action: str | None = None,
        *,
        mda: str | None = None,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: Any = None,
        load: str = "ajax",
        referer: str | None = None,
    ) -> httpx.Response:
        """Send one request. An unsigned action never leaves the machine: the server
        was seen ending the whole session right after one."""
        query = dict(params or {})
        if action:
            mda = mda or self._signed.get(action)
            if not mda or not _SIGNATURE.fullmatch(mda):
                raise ProtocolChanged(f"no signature for {action!r}; nothing was sent")
            query = {"action": action, "mda": mda, **query}
        headers = {"x-load-type": load}
        if referer:
            headers["Referer"] = self.store.account_url + referer
        if method == "POST":
            headers["Origin"] = self.store.account_url
        what = action or path
        try:
            response = await self._connection.request(
                method, path, params=query or None, data=data, files=files, headers=headers
            )
        except httpx.TransportError as exc:
            # Never retried here: the server may already have acted on it.
            raise RequestRejected(
                f"{what}: connection problem ({type(exc).__name__}); if this was a change, "
                "check the task before repeating it"
            ) from None
        if response.status_code == 401:
            raise NotLoggedIn(f"Worksection answered 401 to {what}")
        if response.status_code >= 300:
            raise RequestRejected(f"{what}: HTTP {response.status_code} {response.text[:200]}")
        return response

    async def page(self, path: str) -> str:
        """The content of an app page. Its own signatures are remembered."""
        await self.ready()
        response = await self._raw("GET", path, load="page", referer=path)
        self._signed.update(protocol.signatures(response.text))
        return response.text

    async def act(
        self,
        path: str,
        action: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        referer: str | None = None,
        mda: str | None = None,
    ) -> str:
        await self.ready()
        response = await self._raw(
            method, path, action, mda=mda, params=params, data=data, referer=referer or path
        )
        return response.text

    async def follow(
        self,
        signed_url: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        referer: str | None = None,
    ) -> str:
        """Use a ready-signed URL the server itself put into a form or menu."""
        await self.ready()
        parts = urlsplit(signed_url)
        if parts.netloc and parts.netloc != urlsplit(self.store.account_url).netloc:
            raise ProtocolChanged("a form points outside the Worksection account; nothing was sent")
        query = {k: v[-1] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        action, mda = query.pop("action", None), query.pop("mda", None)
        if not action or not mda:
            raise ProtocolChanged("a form has no signed address; nothing was sent")
        response = await self._raw(
            method,
            parts.path,
            action,
            mda=mda,
            params={**query, **(params or {})},
            data=data,
            referer=referer or parts.path,
        )
        return response.text

    async def submit(self, form: Form, data: dict[str, Any], *, path: str) -> str:
        """Send a form the server rendered. Its action and signature travel in the body."""
        await self.ready()
        if not data.get("action") or not _SIGNATURE.fullmatch(str(data.get("mda", ""))):
            raise ProtocolChanged("the form is not signed; nothing was sent")
        if form.action != path:
            raise ProtocolChanged(
                f"the form points to {form.action!r}, expected {path!r}; nothing was sent"
            )
        return (await self._raw("POST", path, data=data, referer=path)).text

    async def upload(self, name: str, content: bytes, *, referer: str) -> str:
        """Put a file into Worksection's temporary storage; returns the fields that attach it."""
        await self.ready()
        mda = self._signed.get("file_upload_temp:show", "")
        if not _SIGNATURE.fullmatch(mda):
            raise ProtocolChanged("uploads are not signed; nothing was sent")
        return (
            await self._raw(
                "POST",
                "/ajax/",
                data={"action": "file_upload_temp:show", "mda": mda},
                files={"ufile[]": (name, content)},
                referer=referer,
            )
        ).text

    async def download(self, file_id: str) -> httpx.Response:
        await self.ready()
        return await self._raw("GET", f"/file/{file_id}/download/")


async def keep_signed_in(client: WebClient) -> None:
    """Every contact moves Worksection's 30-day limit forward, so make contact regularly.
    Never opens a window: that happens only when a tool is actually called."""
    while True:
        try:
            await client.ready(max_age=KEEP_ALIVE_EVERY / 2)
        except Exception as exc:
            logger.warning("keep-alive: %s", type(exc).__name__)
        await asyncio.sleep(KEEP_ALIVE_EVERY)
