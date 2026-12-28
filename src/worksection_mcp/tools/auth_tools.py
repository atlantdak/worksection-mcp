"""Tools for inspecting and establishing authentication.

In admin_key mode there is nothing to log into, so worksection_login reports
that plainly instead of failing. In web mode it opens the sign-in window.
"""

from __future__ import annotations

import shutil
from typing import Any

from pydantic import BaseModel, Field

from worksection_mcp.tooling import ToolContext, tool
from worksection_mcp.web import login
from worksection_mcp.web.client import REFRESH_AFTER
from worksection_mcp.web.errors import NotLoggedIn


class NoArguments(BaseModel):
    """Tool that takes no arguments."""


class LoginInput(BaseModel):
    timeout_seconds: float = Field(
        default=300.0,
        gt=0,
        le=900.0,
        description="How long to wait for the browser login to complete.",
    )


@tool(
    name="auth_status",
    description=(
        "Report the active authentication mode and, in oauth mode, whether the server "
        "has stored login credentials. This reflects whether credentials are on file, "
        "not whether the access token happens to be fresh right now - an expired token "
        "is refreshed automatically as long as a refresh token is stored. In web mode the "
        "sign-in is checked with Worksection. Never returns token values."
    ),
    input_model=NoArguments,
    backends=("api", "web"),
)
async def auth_status(context: ToolContext, _args: NoArguments) -> dict[str, Any]:
    if context.settings.auth_mode == "admin_key":
        return {
            "auth_mode": "admin_key",
            "authenticated": True,
            "login_required": False,
            "detail": "using the account admin API key; no browser login is needed",
        }
    if context.web is not None:
        client = context.web.client
        try:
            await client.ready(max_age=REFRESH_AFTER)
        except NotLoggedIn as exc:
            return {
                "auth_mode": "web",
                "authenticated": False,
                "login_required": True,
                "detail": f"{exc}; call worksection_login",
            }
        person = client.directory.people.get(client.user_id or 0, {})
        return {
            "auth_mode": "web",
            "authenticated": True,
            "login_required": False,
            "user": person.get("name"),
            "detail": "stays signed in for 30 days from the last contact, renewed automatically",
        }
    provider = context.auth
    if provider is not None and hasattr(provider, "status"):
        status = provider.status()
    else:
        status = {"authenticated": False}
    return {"auth_mode": "oauth", "login_required": not status.get("authenticated"), **status}


@tool(
    name="worksection_login",
    description=(
        "Start the browser login. In oauth mode it opens the authorization page, waits for "
        "the loopback redirect, and stores the resulting tokens encrypted on disk. In web "
        "mode it opens a window where the user signs in to Worksection as usual, and "
        "returns at once. Has nothing to do in admin_key mode and reports that instead of "
        "failing."
    ),
    input_model=LoginInput,
    backends=("api", "web"),
)
async def worksection_login(context: ToolContext, args: LoginInput) -> dict[str, Any]:
    if context.settings.auth_mode == "admin_key":
        return {
            "ok": False,
            "detail": (
                "this server is configured for admin_key mode, which needs no login; "
                "set AUTH_MODE=oauth to use the browser flow"
            ),
        }
    if context.web is not None:
        login.open_window()
        return {
            "ok": True,
            "detail": (
                "a sign-in window is opening on this computer; once the user has signed in, "
                "check with auth_status. If no window appears, run `worksection-mcp login`"
            ),
        }
    provider = context.auth
    if provider is None or not hasattr(provider, "login"):
        return {"ok": False, "detail": "no OAuth provider is configured"}
    tokens = await provider.login(timeout=args.timeout_seconds)
    return {
        "ok": True,
        "expires_at": tokens.expires_at,
        "scope": tokens.scope,
        "detail": "authorization complete; tokens stored encrypted",
    }


@tool(
    name="worksection_logout",
    description=(
        "Delete the stored OAuth tokens or web session from disk. Only local credentials "
        "are removed; "
        "nothing in Worksection itself is affected."
    ),
    input_model=NoArguments,
    backends=("api", "web"),
)
async def worksection_logout(context: ToolContext, _args: NoArguments) -> dict[str, Any]:
    if context.web is not None:
        store = context.web.client.store
        await context.web.client.close()
        shutil.rmtree(store.profile, ignore_errors=True)
        return {"cleared": store.clear(), "detail": "saved sign-in removed from this computer"}
    provider = context.auth
    if context.settings.auth_mode == "admin_key" or provider is None:
        return {"cleared": False, "detail": "admin_key mode stores no tokens"}
    if not hasattr(provider, "logout"):
        return {"cleared": False, "detail": "the active provider stores no tokens"}
    return {"cleared": provider.logout(), "detail": "stored credentials removed"}
