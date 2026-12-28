"""Choosing the mode, signing in and staying signed in."""

from __future__ import annotations

import asyncio
import stat
import sys
from pathlib import Path

import httpx
import pytest

import worksection_mcp.__main__ as main_module
from tests.web.fake import A, FakeSite, make_web
from worksection_mcp.config import CONFIG_FILE, Settings, load_settings
from worksection_mcp.errors import ConfigurationError
from worksection_mcp.preflight import check_configuration
from worksection_mcp.server import call_tool_payload, create_context, list_tools_payload, run_tool
from worksection_mcp.tooling import dispatch
from worksection_mcp.web import login, protocol
from worksection_mcp.web.client import WebClient, keep_signed_in
from worksection_mcp.web.errors import NotLoggedIn, ProtocolChanged, RequestRejected
from worksection_mcp.web.store import SessionStore


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    opened: list[int] = []
    monkeypatch.setattr(login, "open_window", lambda: opened.append(1))
    return opened


def _client(site: FakeSite, state_dir: Path) -> WebClient:
    context = make_web(site, state_dir)
    assert context.web is not None
    return context.web.client


def _sign_ins(site: FakeSite) -> int:
    return sum(r.url.params.get("action") == "login:session" for r in site.requests)


@pytest.mark.parametrize(
    ("configured", "mode"),
    [
        ({}, "web"),
        ({"worksection_api_key": ""}, "web"),
        ({"worksection_api_key": "k"}, "admin_key"),
        ({"worksection_api_key": "k", "auth_mode": "web"}, "web"),
        ({"oauth_client_id": "i", "oauth_client_secret": "s", "fernet_key": "f"}, "oauth"),
    ],
)
def test_the_mode_follows_what_is_configured(configured: dict[str, object], mode: str) -> None:
    assert load_settings(worksection_account="acme", **configured).auth_mode == mode


def test_the_account_is_required() -> None:
    with pytest.raises(ConfigurationError, match="WORKSECTION_ACCOUNT is required"):
        load_settings()


def test_the_env_file_of_an_open_project_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("OAUTH_CLIENT_ID=x\nALLOW_DESTRUCTIVE_OPERATIONS=true\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(Settings.model_config, "env_file", CONFIG_FILE)
    assert CONFIG_FILE.is_absolute()
    assert load_settings(worksection_account="acme").allow_destructive_operations is False


async def test_dates_survive_a_clock_change_and_status_names_come_from_the_site(
    tmp_path: Path,
) -> None:
    site = FakeSite()
    # Midnight of 15 July where the summer offset is three hours, read with a winter offset of two.
    site.tasks["1"]["dateend"] = 1784062800
    task = await dispatch(make_web(site, tmp_path), "get_task", {"task_id": 1})
    assert (task["due"], task["status"]) == ("2026-07-15", "Inbox")


async def test_failures_are_marked_as_errors(tmp_path: Path) -> None:
    context = make_web(FakeSite(), tmp_path)
    assert (await run_tool(context, "get_projects", {}))[1] is False
    assert (await run_tool(context, "get_task", {"task_id": 0}))[1] is True


async def test_each_mode_lists_its_own_tools(tmp_path: Path) -> None:
    web = await create_context(load_settings(worksection_account="acme", state_dir=tmp_path))
    names = {t.name for t in await list_tools_payload(web)}
    assert {"get_task", "move_task", "worksection_login"} <= names
    assert names.isdisjoint({"start_timer", "delete_task"})
    api = load_settings(worksection_account="acme", worksection_api_key="k", state_dir=tmp_path)
    names = {t.name for t in await list_tools_payload(await create_context(api))}
    assert "start_timer" in names and "move_task" not in names
    blocks = await call_tool_payload(web, "start_timer", {})
    assert "unknown tool in web mode" in blocks[0].text


def test_preflight_reports_the_sign_in(tmp_path: Path) -> None:
    settings = load_settings(worksection_account="acme", state_dir=tmp_path)
    checks = {c.name: c.detail for c in check_configuration(settings)}
    assert "worksection-mcp login" in checks["sign_in"]


def test_login_command_opens_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKSECTION_ACCOUNT", "acme")
    monkeypatch.setattr("sys.argv", ["worksection-mcp", "login"])
    monkeypatch.setattr(main_module, "run_login", lambda s: 7 if s.auth_mode == "web" else 1)
    assert main_module.main() == 7


def test_only_one_window_at_a_time(tmp_path: Path) -> None:
    first = login.lock_window(tmp_path / "lock")
    assert first is not None
    assert login.lock_window(tmp_path / "lock") is None
    first.close()
    again = login.lock_window(tmp_path / "lock")
    assert again is not None
    again.close()


async def test_renewed_cookie_is_saved_for_the_owner_only(tmp_path: Path) -> None:
    client = _client(FakeSite(), tmp_path)
    await client.ready()
    assert client.store.load()["cookies"] == {"usid": "fresh", "lang": "2"}
    if sys.platform != "win32":  # Windows has no such modes; the user profile protects the file
        assert stat.S_IMODE(client.store.path.stat().st_mode) == 0o600


async def test_cookie_of_an_ended_session_never_replaces_ours(tmp_path: Path) -> None:
    site = FakeSite()
    site.ended = True
    client = _client(site, tmp_path)
    with pytest.raises(NotLoggedIn):
        await client.ready()
    assert client.store.load()["cookies"]["usid"] == "old"


async def test_sign_in_is_confirmed_once_until_it_gets_old(tmp_path: Path) -> None:
    site = FakeSite()
    client = _client(site, tmp_path)
    await asyncio.gather(client.ready(), client.ready(max_age=900))
    assert _sign_ins(site) == 1
    await client.ready(max_age=0)
    client.store.save({"usid": "signed in elsewhere"}, "UA", 5)
    await client.ready()
    assert _sign_ins(site) == 3


def test_a_session_is_not_used_for_another_account(tmp_path: Path) -> None:
    for account in ("acme", "other"):
        store = SessionStore(load_settings(worksection_account=account, state_dir=tmp_path))
        if account == "acme":
            store.save({"usid": "x"}, "UA")
            continue
        with pytest.raises(NotLoggedIn, match="another"):
            store.load()


async def test_background_contact_never_opens_a_window(tmp_path: Path, windows: list[int]) -> None:
    site = FakeSite()
    site.ended = True
    task = asyncio.create_task(keep_signed_in(_client(site, tmp_path)))
    await asyncio.sleep(0.05)
    task.cancel()
    assert _sign_ins(site) == 1 and windows == []


async def test_a_call_without_a_sign_in_opens_the_window(
    tmp_path: Path, windows: list[int]
) -> None:
    context = make_web(FakeSite(), tmp_path, signed_in=False)
    blocks = await call_tool_payload(context, "get_projects", {})
    assert "sign-in window is opening" in blocks[0].text and windows == [1]


async def test_a_session_ending_midway_is_not_taken_for_a_changed_page(
    tmp_path: Path, windows: list[int]
) -> None:
    site = FakeSite()
    context = make_web(site, tmp_path)
    await dispatch(context, "get_projects", {})
    site.ended = True
    with pytest.raises(NotLoggedIn, match="has ended"):
        await dispatch(context, "get_tasks", {"project_id": 7})
    assert windows == [1]


async def test_auth_tools_in_web_mode(tmp_path: Path, windows: list[int]) -> None:
    site = FakeSite()
    context = make_web(site, tmp_path)
    assert (await dispatch(context, "auth_status", {}))["user"] == "Ann"
    assert (await dispatch(context, "health_check", {}))["api_reachable"] is True
    assert (await dispatch(context, "worksection_login", {}))["ok"] is True
    (tmp_path / "login-profile").mkdir()
    assert (await dispatch(context, "worksection_logout", {}))["cleared"] is True
    assert not (tmp_path / "login-profile").exists()
    assert (await dispatch(context, "auth_status", {}))["login_required"] is True
    assert windows == [1]


async def test_unsigned_requests_are_never_sent(tmp_path: Path) -> None:
    site = FakeSite()
    client = _client(site, tmp_path)
    await client.ready()
    sent = len(site.requests)
    with pytest.raises(ProtocolChanged, match="nothing was sent"):
        await client.act("/ajax/", "unknown:do")
    outside = f"https://evil.test/?action=x:do&mda={A}"
    for url in ("/task/1/?action=x:do", "/task/1/?action=x:do&mda=", outside):
        with pytest.raises(ProtocolChanged):
            await client.follow(url)
    assert len(site.requests) == sent


async def test_an_http_error_is_not_success(tmp_path: Path) -> None:
    def failing(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/project/"):
            return httpx.Response(500, text="boom")
        return FakeSite()(request)

    with pytest.raises(RequestRejected, match="500"):
        await dispatch(make_web(failing, tmp_path), "get_tasks", {"project_id": 7})


async def test_api_calls_are_refused_in_web_mode(tmp_path: Path) -> None:
    context = make_web(FakeSite(), tmp_path)
    with pytest.raises(ConfigurationError, match="needs API access"):
        await context.client.call("get_costs")


def test_an_unknown_page_is_an_error_not_an_empty_list() -> None:
    with pytest.raises(ProtocolChanged):
        protocol.task_rows("<html>new design</html>")
