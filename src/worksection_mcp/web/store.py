"""The saved web session: one owner-only file shared by every running server."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from worksection_mcp.config import Settings
from worksection_mcp.secure_io import read_secret_file, remove_secret_file, write_secret_file
from worksection_mcp.web.errors import NotLoggedIn


class SessionStore:
    def __init__(self, settings: Settings) -> None:
        self.account_url = settings.account_url
        self.state_dir = settings.state_dir
        self.path: Path = settings.state_dir / "session.json"
        self.profile: Path = settings.state_dir / "login-profile"

    def load(self) -> dict[str, Any]:
        raw = read_secret_file(self.path)
        data: dict[str, Any] = json.loads(raw) if raw else {}
        if not data.get("cookies"):
            raise NotLoggedIn("not signed in to Worksection yet")
        if data.get("account_url", self.account_url) != self.account_url:
            raise NotLoggedIn("the saved sign-in belongs to another Worksection account")
        return data

    def save(self, cookies: dict[str, str], user_agent: str, user_id: int | None = None) -> None:
        payload = {
            "account_url": self.account_url,
            "cookies": cookies,
            "user_agent": user_agent,
            "user_id": user_id,
        }
        write_secret_file(self.path, json.dumps(payload).encode())

    def clear(self) -> bool:
        return remove_secret_file(self.path)
