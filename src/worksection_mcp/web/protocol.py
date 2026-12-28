"""Pure parsing of what the Worksection web app sends. No network here."""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from worksection_mcp.web.errors import ProtocolChanged

_SIGNED = re.compile(r"action=([a-z0-9_]+:[a-z0-9_]+)&(?:amp;)?mda=([0-9a-f]{32})")
_JS_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|\'((?:[^\'\\]|\\.)*)\'')


def signatures(text: str) -> dict[str, str]:
    """Every action the server signed in this response: {action: mda}."""
    plain = html.unescape(text).replace("\\u0026", "&")
    return dict(_SIGNED.findall(plain))


# The app signs these with one per-session hash instead of a hash of their own.
SESSION_SIGNED = ("task_menu:show", "file_upload_temp:show")
_SESSION_HASH = re.compile(r"""\bdefault_hash['"]?\s*[:=]\s*['"]([0-9a-f]{32})['"]""")


def session_signatures(config: str) -> dict[str, str]:
    found = _SESSION_HASH.search(config)
    return dict.fromkeys(SESSION_SIGNED, found.group(1)) if found else {}


def _balanced(text: str, start: int) -> str:
    """The {...} or [...] literal beginning at `start`, honouring quoted strings."""
    depth, i, quote = 0, start, ""
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
        i += 1
    raise ProtocolChanged("unterminated data block in the page")


def js_literal(text: str, start: int) -> Any:
    """Parse the app's JS object literals: JSON, except that keys are single-quoted."""

    def fix(m: re.Match[str]) -> str:
        if m.group(1) is None:
            return m.group(0)
        return json.dumps(m.group(1).replace("\\'", "'"), ensure_ascii=False)

    try:
        return json.loads(_JS_TOKEN.sub(fix, _balanced(text, start)))
    except json.JSONDecodeError as exc:
        raise ProtocolChanged(f"unreadable data block in the page: {exc.msg}") from None


def page_params(text: str, page: str) -> dict[str, Any]:
    marker = f'App.core.page.provide_params("{page}",'
    at = text.find(marker)
    if at < 0:
        raise ProtocolChanged(f"no {page} data in the page")
    params: dict[str, Any] = js_literal(text, text.index("{", at))
    return params


def task_rows(text: str) -> list[dict[str, Any]]:
    """Tasks of a project page. The page names its own columns, so order is never guessed."""
    init = page_params(text, "tasks_grid")["init"]
    if init.get("type") != "inline_load":
        raise ProtocolChanged(f"task list arrives as {init.get('type')!r}")
    data, keys = init.get("data") or {}, init.get("keys")
    if not data:
        return []
    if not isinstance(keys, list) or not {"name", "status", "id_parent"} <= set(keys):
        raise ProtocolChanged("task list columns are not recognised")
    return [{"id": task_id, **dict(zip(keys, row, strict=True))} for task_id, row in data.items()]


def projects(text: str) -> list[dict[str, str]]:
    found: dict[str, str] = {}
    for pid, blob in re.findall(
        r'<project-name data-project="(\d+)"[^>]*><script type="application/json">(.*?)</script>',
        text,
        re.S,
    ):
        found.setdefault(pid, json.loads(blob)["name"])
    return [{"id": k, "name": v} for k, v in found.items() if k != "0"]


@dataclass
class Directory:
    """Names the workspace knows: people, statuses and labels, all keyed by id."""

    people: dict[int, dict[str, str]] = field(default_factory=dict)
    statuses: dict[int, str] = field(default_factory=dict)
    labels: dict[int, str] = field(default_factory=dict)


def _block(text: str, key: str, inner: str) -> Any:
    """The `'key':{'<id>':{...inner...}}` map of the workspace config."""
    m = re.search(rf"'{key}':(?=\{{'\d+':\{{'{inner}')", text)
    if m is None:
        raise ProtocolChanged(f"the workspace config has no {key!r}")
    return js_literal(text, m.end())


def directory(config: str) -> Directory:
    team = _block(config, "team", "name")
    tags = _block(config, "tags", "order")
    # Tasks without a status of their own show this built-in one, in the user's language.
    builtin = (v["name"] for v in tags.values() if v["id_group"] == 0 and v.get("id_type") == 9)
    backlog = next(builtin, "Backlog")
    return Directory(
        people={int(k): {"name": v["name"], "email": v.get("email", "")} for k, v in team.items()},
        statuses={
            0: backlog,
            **{int(k): v["name"] for k, v in tags.items() if v["id_group"] == -1 and int(k) > 99},
        },
        labels={int(k): v["name"] for k, v in tags.items() if v["id_group"] != -1 and int(k) > 99},
    )


def clock_offset(config: str) -> int:
    """Seconds the account's clock is ahead of UTC, from the moment the server sent both."""
    stamp = re.search(r"'date_sync_timestamp':(\d+)", config)
    wall = re.search(r"'date_sync_time':\"([\d-]+ [\d:]+)\"", config)
    if stamp is None or wall is None:
        raise ProtocolChanged("the workspace config does not say what time it is")
    moment = datetime.fromisoformat(wall.group(1)).replace(tzinfo=UTC)
    return round(moment.timestamp()) - int(stamp.group(1))


def subtasks(page: str) -> list[dict[str, Any]]:
    m = re.search(r"App\.subtasks\.data\.init\('task',\s*", page)
    if m is None:
        raise ProtocolChanged("the task page has no subtask list")
    data = js_literal(page, m.end())
    if not data:
        return []
    rest = page.index(
        "[", page.index(_balanced(page, m.end()), m.end()) + len(_balanced(page, m.end()))
    )
    keys = js_literal(page, rest)
    return [{"id": i, **dict(zip(keys, row, strict=True))} for i, row in data.items()]


def comment_ids(page: str) -> list[str]:
    m = re.search(r"App\.comments\.set_data\(\d+,\s*", page)
    if m is None:
        raise ProtocolChanged("the task page has no comment list")
    return [str(row[1]) for row in js_literal(page, m.end()) if row[0] == "comment"]


def created_task_id(script: str) -> str:
    m = re.search(r"App\.object_state\.update\('task', (\d+), \{\"add\"", script)
    if m is None:
        raise ProtocolChanged(
            "Worksection did not confirm the new task; look for it before creating it again"
        )
    return m.group(1)
