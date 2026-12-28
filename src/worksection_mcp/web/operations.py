"""What can be done through the web app.

Every change follows the same three steps: take the form the server renders for it,
send that form with one field changed, then read the task again and compare. A change
is reported as done only when the second reading shows it.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from bs4 import BeautifulSoup

from worksection_mcp.web import forms, protocol
from worksection_mcp.web.client import WebClient
from worksection_mcp.web.errors import NotSaved, ProtocolChanged

RELATIONS = {"related": 4, "blocked_by": 3, "starts_after_finish": 2, "starts_after_start": 1}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # above this the web app switches to another protocol
_ID = re.compile(r"\d{1,12}")


def _task_path(task_id: str) -> str:
    if not _ID.fullmatch(str(task_id)):
        raise ValueError(f"task_id must be a number, got {task_id!r}")
    return f"/task/{task_id}/"


def _project_path(project_id: str) -> str:
    if not _ID.fullmatch(str(project_id)):
        raise ValueError(f"project_id must be a number, got {project_id!r}")
    return f"/project/{project_id}/"


def to_html(text: str) -> str:
    """Plain text to the editor's markup; what was typed is what will be shown."""
    paragraphs = re.split(r"\n\s*\n", text.strip())
    return "".join(
        f"<p>{html.escape(p, quote=False).replace(chr(10), '<br>')}</p>" for p in paragraphs if p
    )


def to_text(node: Any) -> str:
    soup = BeautifulSoup(str(node), "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for li in soup.find_all("li"):
        li.insert_before("- ")
        li.append("\n")
    for p in soup.find_all("p"):
        p.append("\n\n")
    lines = (re.sub(r"[ \t\xa0]+", " ", x).strip() for x in soup.get_text().split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _same_text(a: str, b: str) -> bool:
    return re.sub(r"\s+", " ", a).strip() == re.sub(r"\s+", " ", b).strip()


def _title(title: str) -> str:
    title = title.strip()
    if not title or len(title) > 250:
        raise ValueError("title must be 1 to 250 characters")
    if any(ord(ch) > 0xFFFF for ch in title):
        raise ValueError(
            "Worksection replaces emoji in titles with '#'; remove them from the title"
        )
    return title


def _dmy(iso: str) -> str:
    try:
        return date.fromisoformat(iso).strftime("%d.%m.%Y")
    except ValueError:
        raise ValueError(f"dates are YYYY-MM-DD, got {iso!r}") from None


def _pick(kind: str, wanted: str | int, options: dict[int, str]) -> int:
    """An id or an exact name (any case). Anything unclear is refused, never guessed."""
    text = str(wanted).strip()
    if text.isdigit() and int(text) in options:
        return int(text)
    hits = [i for i, name in options.items() if name.casefold() == text.casefold()]
    if len(hits) == 1:
        return hits[0]
    listing = ", ".join(f"{name} ({i})" for i, name in options.items())
    raise ValueError(f"{'several' if hits else 'no'} {kind} named {text!r}. Available: {listing}")


def _relation_title(el: Any) -> str:
    chip = el.select_one("task-name script")
    return json.loads(chip.get_text())["name"] if chip else ""


def _files(node: Any) -> list[dict[str, str]]:
    out = []
    for el in node.select(".fileItem[data-id]") if node else []:
        name, size = el.select_one(".name a[data-title]"), el.select_one(".size")
        out.append(
            {
                "id": str(el["data-id"]),
                "name": str(name["data-title"]) if name else "",
                "size": size.get_text(strip=True) if size else "",
            }
        )
    return out


def _signed_link(path: str, markup: str, action: str) -> str:
    text = html.unescape(markup).replace("\\/", "/")
    m = re.search(
        rf"{re.escape(path)}\?[^\"'\s]*\baction={action}&mda=[0-9a-f]{{32}}[^\"'\s]*", text
    )
    if m is None:
        raise ProtocolChanged(
            f"Worksection does not offer {action} here (no rights, or its page changed)"
        )
    return m.group(0)


def _check(wanted: dict[str, Any], before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    changed: dict[str, Any] = {}
    wrong: dict[str, Any] = {}
    for key, value in wanted.items():
        ok = (
            _same_text(value, after[key])
            if key in {"title", "description"}
            else value == after[key]
        )
        (changed if ok else wrong)[key] = (
            {"before": before[key], "after": after[key]}
            if ok
            else {"wanted": value, "now": after[key]}
        )
    if wrong:
        raise NotSaved(
            "not saved: " + json.dumps({"not_saved": wrong, "saved": changed}, ensure_ascii=False)
        )
    return changed


def _check_priority(priority: int | None) -> None:
    if priority is not None and not 0 <= priority <= 10:
        raise ValueError("priority must be 0-10")


class WebOperations:
    def __init__(self, client: WebClient, workspace: Path | None = None) -> None:
        self.client = client
        self.workspace = workspace
        # One change at a time, so the before and after readings stay meaningful.
        self._writes = asyncio.Lock()

    def _day(self, stamp: int) -> str | None:
        """Dates arrive as local midnights. The two hours absorb a clock change between
        that day and today, when the account's offset was read."""
        if not stamp:
            return None
        local = stamp + self.client.clock_offset + 2 * 3600
        return datetime.fromtimestamp(local, UTC).date().isoformat()

    def _pick_person(self, wanted: str | int) -> int:
        people = self.client.directory.people
        for uid, who in people.items():
            if str(wanted).strip().casefold() == who["email"].casefold() != "":
                return uid
        return _pick("person", wanted, {i: p["name"] for i, p in people.items()})

    def _person(self, uid: int) -> str | None:
        if not uid:
            return None
        return self.client.directory.people.get(uid, {}).get("name") or f"id {uid}"

    def _view(self, row: dict[str, Any]) -> dict[str, Any]:
        d = self.client.directory
        labels = [int(x) for x in re.findall(r"\bt(\d+)\b", row["class"])]
        return {
            "id": row["id"],
            "title": html.unescape(row["name"]),
            "closed": bool(row["status"]),
            "status": d.statuses.get(row["id_stage"], f"id {row['id_stage']}"),
            "priority": row["important"],
            "labels": sorted(d.labels.get(x, f"id {x}") for x in labels),
            "assignee": self._person(row["id_user_to"]),
            "author": self._person(row["id_user_from"]),
            "start": self._day(row["datestart"]),
            "due": self._day(row["dateend"]),
            "parent_id": str(row["id_parent"]) if row["id_parent"] else None,
            "url": f"{self.client.store.account_url}/task/{row['id']}/",
        }

    async def _rows(self, project_id: str) -> dict[str, dict[str, Any]]:
        return {
            r["id"]: r
            for r in protocol.task_rows(await self.client.page(_project_path(project_id)))
        }

    async def _read(self, task_id: str) -> tuple[dict[str, Any], str]:
        """The task as the server shows it now, plus its page."""
        page = await self.client.page(_task_path(task_id))
        soup = BeautifulSoup(page, "html.parser")
        view = soup.select_one("#taskView[data-project]")
        descr = soup.select_one(".taskView__group-descr .descr")
        if view is None or descr is None:
            raise ProtocolChanged(f"task {task_id} is not available or its page looks different")
        project_id = str(view["data-project"])
        row = (await self._rows(project_id)).get(str(task_id))
        if row is None:
            raise ProtocolChanged(
                f"task {task_id} is missing from the list of project {project_id}"
            )
        kinds = {str(v): k for k, v in RELATIONS.items()}
        relations = [
            {
                "task_id": str(el["data-relation"]),
                "kind": kinds.get(str(el.get("data-type")), el.get("data-alias")),
                "title": to_text(el.get("data-title") or "") or _relation_title(el),
            }
            for el in soup.select(".taskView__params__item-relations [data-relation]")
        ]
        people = {
            self._person(int(str(el["data-id"])))
            for el in soup.select(".commentForm__subscribers__item[data-id]")
        }
        children = [
            self._view(r) for r in protocol.subtasks(page) if str(r["id_parent"]) == str(task_id)
        ]
        return {
            **self._view(row),
            "project_id": project_id,
            "description": "" if descr.get("data-empty") == "yes" else to_text(descr),
            "files": _files(soup.select_one(".taskView__group-descr")),
            "relations": relations,
            "subscribers": sorted(p for p in people if p),
            "subtasks": children,
        }, page

    async def _comments(self, task_id: str, page: str) -> list[dict[str, Any]]:
        ids = protocol.comment_ids(page)
        if not ids:
            return []
        markup = await self.client.act(
            _task_path(task_id), "comment_item:show", params={"id_comment": ",".join(ids)}
        )
        found = {}
        for el in BeautifulSoup(markup, "html.parser").select(".commentList__item[data-id]"):
            body = el.select_one(".text .page_content")
            found[str(el["data-id"])] = {
                "id": str(el["data-id"]),
                "author": self._person(int(str(el.get("data-author") or 0))),
                "at": datetime.fromtimestamp(int(str(el.get("data-dt") or 0)), UTC)
                .astimezone()
                .isoformat(timespec="minutes"),
                "text": to_text(body) if body else "",
                "files": _files(el),
            }
        return sorted(found.values(), key=lambda c: c["at"])

    async def _edit(self, task_id: str, opener: str, notify: bool, **changes: str) -> str:
        path = _task_path(task_id)
        form = forms.parse(await self.client.act(path, opener, params={"is_ajax": "task"}))
        missing = set(changes) - form.names()
        if missing:
            raise ProtocolChanged(
                f"the {opener} form has no field {sorted(missing)}; nothing was sent"
            )
        return await self.client.submit(
            form, form.data(skip_notify="" if notify else "1", **changes), path=path
        )

    async def get_projects(self) -> dict[str, Any]:
        return {"projects": protocol.projects(await self.client.page("/projects/"))}

    async def get_options(self) -> dict[str, Any]:
        await self.client.ready()
        d = self.client.directory

        def named(options: dict[int, str]) -> list[dict[str, Any]]:
            return [{"id": k, "name": v} for k, v in options.items()]

        return {
            "statuses": named(d.statuses),
            "labels": named(d.labels),
            "people": [{"id": k, **v} for k, v in d.people.items()],
            "priority": "0 = pause, 1 = none … 10 = critical",
        }

    async def get_tasks(
        self,
        project_id: str,
        state: str = "open",
        assignee: str | None = None,
        text: str | None = None,
    ) -> dict[str, Any]:
        if state not in {"open", "closed", "all"}:
            raise ValueError("state must be open, closed or all")
        tasks = [self._view(r) for r in (await self._rows(project_id)).values()]
        who = self._person(self._pick_person(assignee)) if assignee else None
        tasks = [
            t
            for t in tasks
            if (state == "all" or t["closed"] == (state == "closed"))
            and (who is None or t["assignee"] == who)
            and (not text or text.casefold() in t["title"].casefold())
        ]
        return {"project_id": str(project_id), "count": len(tasks), "tasks": tasks}

    async def get_task(self, task_id: str) -> dict[str, Any]:
        task, page = await self._read(task_id)
        return {**task, "comments": await self._comments(task_id, page)}

    async def _create(
        self,
        project_id: str,
        title: str,
        description: str | None,
        priority: int | None,
        notify: bool,
        parent: str | None = None,
    ) -> str:
        title = _title(title)
        _project_path(project_id)
        where = {"id_project": project_id, **({"id_parent": parent} if parent else {})}
        form = forms.parse(
            await self.client.act("/ajax/", "task_draft:show", params=where), "form#taskCreate"
        )
        data = form.data(
            name=title, descr=to_html(description or ""), skip_notify="" if notify else "1"
        )
        if priority is not None:
            data["important"] = str(priority)
        if data.get("id_project") != str(project_id) or (
            parent and data.get("id_parent") != str(parent)
        ):
            raise ProtocolChanged("the creation form is for another place; nothing was sent")
        script = await self.client.act(
            "/ajax/",
            "task_draft:publish",
            method="POST",
            data=data,
            params={"id": 0, "next_action": ""},
            referer=_project_path(project_id),
        )
        return protocol.created_task_id(script)

    async def create_task(
        self,
        project_id: str,
        title: str,
        description: str | None = None,
        priority: int | None = None,
        subtasks: list[str] | None = None,
        status: str | None = None,
        labels: list[str] | None = None,
        start: str | None = None,
        due: str | None = None,
        assignee: str | None = None,
        notify: bool = False,
    ) -> dict[str, Any]:
        await self.client.ready()
        _check_priority(priority)
        for name in [title, *(subtasks or [])]:
            _title(name)
        if start and not due:
            raise ValueError("Worksection keeps a start date only together with a due date")
        extra = self._wanted(status=status, labels=labels, start=start, due=due, assignee=assignee)
        async with self._writes:
            task_id = await self._create(project_id, title, description, priority, notify)
            # From here on the task exists: any failure must carry its id.
            try:
                for sub in subtasks or []:
                    await self._create(project_id, sub, None, None, notify, parent=task_id)
                if extra:
                    before, _ = await self._read(task_id)
                    await self._apply(task_id, extra, before, notify)
                task, _ = await self._read(task_id)
                wanted = {
                    "title": title,
                    "description": description or "",
                    **{k: v[1] for k, v in extra.items()},
                }
                if priority is not None:
                    wanted["priority"] = priority
                _check(wanted, dict.fromkeys(task), task)
                got = [s["title"] for s in task["subtasks"]]
                lost = [s for s in subtasks or [] if not any(_same_text(s, g) for g in got)]
                if lost:
                    raise NotSaved(f"subtasks missing: {lost}")
            except Exception as exc:
                raise NotSaved(
                    f"task {task_id} WAS created "
                    f"({self.client.store.account_url}/task/{task_id}/), "
                    "do not create it again; "
                    f"then: {exc}"
                ) from exc
        return {"created": True, "task": task}

    async def create_subtask(
        self,
        task_id: str,
        title: str,
        description: str | None = None,
        priority: int | None = None,
        notify: bool = False,
    ) -> dict[str, Any]:
        _check_priority(priority)
        async with self._writes:
            parent, _ = await self._read(task_id)
            new_id = await self._create(
                parent["project_id"], title, description, priority, notify, parent=task_id
            )
            task, _ = await self._read(new_id)
            _check({"title": title, "parent_id": str(task_id)}, dict.fromkeys(task), task)
        return {"created": True, "task": task}

    def _wanted(
        self,
        title: str | None = None,
        description: str | None = None,
        priority: int | None = None,
        status: str | None = None,
        labels: list[str] | None = None,
        start: str | None = None,
        due: str | None = None,
        assignee: str | None = None,
    ) -> dict[str, tuple[Any, Any]]:
        """{field: (value to send, value expected back)}, validated before anything is sent."""
        d = self.client.directory
        out: dict[str, tuple[Any, Any]] = {}
        if title is not None:
            out["title"] = (_title(title),) * 2
        if description is not None:
            out["description"] = (to_html(description), description)
        if priority is not None:
            _check_priority(priority)
            out["priority"] = (str(priority), priority)
        if status is not None:
            sid = _pick("status", status, d.statuses)
            out["status"] = (str(sid), d.statuses[sid])
        if labels is not None:
            ids = sorted({_pick("label", x, d.labels) for x in labels})
            out["labels"] = (",".join(map(str, ids)), sorted(d.labels[i] for i in ids))
        if assignee is not None:
            uid = self._pick_person(assignee)
            out["assignee"] = (str(uid), self._person(uid))
        for key, value in (("start", start), ("due", due)):
            if value is not None:
                out[key] = (_dmy(value) if value else "", value or None)
        return out

    async def _apply(
        self, task_id: str, wanted: dict[str, tuple[Any, Any]], before: dict[str, Any], notify: bool
    ) -> None:
        path = _task_path(task_id)
        if "title" in wanted:
            link = _signed_link(path, await self.client.page(path), "task_edit_name:apply")
            await self.client.follow(
                link,
                method="POST",
                data={"name": wanted["title"][0]},
                params={} if notify else {"skip_notify": "1"},
            )
        if "description" in wanted:
            await self._edit(
                task_id, "task_edit_descr:show", notify, descr=wanted["description"][0]
            )
        if "priority" in wanted:
            await self._edit(
                task_id, "task_edit_priority:show", notify, important=wanted["priority"][0]
            )
        if "labels" in wanted:
            await self._edit(task_id, "task_edit_tags:show", notify, tags=wanted["labels"][0])
        if "start" in wanted or "due" in wanted:
            kept = {k: _dmy(before[k]) if before[k] else "" for k in ("start", "due")}
            start, due = (wanted[k][0] if k in wanted else kept[k] for k in ("start", "due"))
            # The form ignores a start date silently unless is_term says "range".
            kind = "2" if start and due else "1" if due else "0"
            await self._edit(
                task_id, "task_edit_terms:show", notify, is_term=kind, datestart=start, dateend=due
            )
        if "assignee" in wanted:
            await self._edit(
                task_id, "task_edit_user:show", notify, id_user_to=wanted["assignee"][0]
            )
        if "status" in wanted:
            await self._edit(task_id, "task_edit_stage:show", notify, id_stage=wanted["status"][0])

    async def update_task(
        self,
        task_id: str,
        title: str | None = None,
        description: str | None = None,
        priority: int | None = None,
        status: str | None = None,
        labels: list[str] | None = None,
        start: str | None = None,
        due: str | None = None,
        assignee: str | None = None,
        notify: bool = False,
    ) -> dict[str, Any]:
        await self.client.ready()
        wanted = self._wanted(title, description, priority, status, labels, start, due, assignee)
        if not wanted:
            raise ValueError("nothing to change: pass at least one field")
        async with self._writes:
            before, _ = await self._read(task_id)
            final_start = wanted["start"][1] if "start" in wanted else before["start"]
            final_due = wanted["due"][1] if "due" in wanted else before["due"]
            if final_start and not final_due:
                raise ValueError("Worksection keeps a start date only together with a due date")
            if final_start and final_start > final_due:
                raise ValueError("start is later than due")
            try:
                await self._apply(task_id, wanted, before, notify)
            except Exception as exc:
                after, _ = await self._read(task_id)
                moved = {k: after[k] for k in wanted if after[k] != before[k]}
                raise NotSaved(
                    f"stopped: {exc}. Already changed: {json.dumps(moved, ensure_ascii=False)}"
                ) from exc
            after, _ = await self._read(task_id)
            changed = _check({k: v[1] for k, v in wanted.items()}, before, after)
        result = {"saved": True, "task_id": str(task_id), "url": after["url"], "changed": changed}
        side = {
            k: {"before": before[k], "after": after[k]}
            for k in ("closed", "status", "assignee", "priority")
            if k not in wanted and before[k] != after[k]
        }
        if side:
            result["also_changed_by_worksection"] = side
        return result

    async def _switch(
        self, task_id: str, opener: str, closed: bool, notify: bool
    ) -> dict[str, Any]:
        async with self._writes:
            before, _ = await self._read(task_id)
            if before["closed"] == closed:
                return {
                    "saved": True,
                    "task_id": str(task_id),
                    "closed": closed,
                    "note": "it already was",
                }
            await self._edit(task_id, opener, notify)
            after, _ = await self._read(task_id)
            if after["closed"] != closed:
                raise NotSaved(f"task {task_id} is still {'open' if closed else 'closed'}")
        was = {s["id"]: s["closed"] for s in before["subtasks"]}
        moved = [
            s["title"] for s in after["subtasks"] if s["closed"] != was.get(s["id"], s["closed"])
        ]
        return {
            "saved": True,
            "task_id": str(task_id),
            "closed": closed,
            "status": after["status"],
            "subtasks_changed_too": moved,
        }

    async def move_task(
        self,
        task_id: str,
        project_id: str | None = None,
        parent_id: str | None = None,
        notify: bool = False,
    ) -> dict[str, Any]:
        path = _task_path(task_id)
        async with self._writes:
            before, _ = await self._read(task_id)
            target = str(project_id or before["project_id"])
            _project_path(target)
            top = "0"
            if parent_id:
                parent, _ = await self._read(parent_id)
                if parent["project_id"] != target:
                    raise ValueError(
                        f"task {parent_id} is in project {parent['project_id']}, not {target}"
                    )
                if str(parent_id) == str(task_id) or parent["parent_id"] == str(task_id):
                    raise ValueError("a task cannot be moved into itself")
                row = (await self._rows(target))[str(parent_id)]
                top = str(row["id_parent_top"] or parent_id)
            if (before["project_id"], before["parent_id"]) == (
                target,
                str(parent_id) if parent_id else None,
            ):
                return {"saved": True, "task_id": str(task_id), "note": "it already is there"}
            rows = await self._rows(before["project_id"])
            place = {
                "id_project_to": target,
                "id_task_to": top,
                "id_subtask_to": str(parent_id) if parent_id and top != str(parent_id) else "0",
            }
            menu = await self.client.act(path, "task_menu:show", params={"full": 1})
            first = forms.parse(
                await self.client.follow(_signed_link(path, menu, "task_move_to:step1"))
            )
            first.action = path  # the app's script fills this in on click
            second = forms.parse(await self.client.submit(first, first.data(**place), path=path))
            data = second.data(skip_notify="" if notify else "1")
            if data.get("action") != "task_move_to:apply" or any(
                data.get(k) != v for k, v in place.items()
            ):
                raise ProtocolChanged("the move dialog is for another place; nothing was moved")
            for key in list(
                data
            ):  # the dialog leaves assignee and dates blank: carry the current ones over
                m = re.fullmatch(r"(id_user_to|important|dateend)\[(\d+)\]", key)
                if m and m.group(2) in rows:
                    row = rows[m.group(2)]
                    data[key] = (
                        (_dmy(self._day(row["dateend"]) or "") if row["dateend"] else "")
                        if m.group(1) == "dateend"
                        else str(row[m.group(1)])
                    )
            await self.client.submit(second, data, path=path)
            after, _ = await self._read(task_id)
            _check(
                {"project_id": target, "parent_id": str(parent_id) if parent_id else None},
                before,
                after,
            )
        result = {
            "saved": True,
            "task_id": str(task_id),
            "url": after["url"],
            "from": {k: before[k] for k in ("project_id", "parent_id")},
            "to": {k: after[k] for k in ("project_id", "parent_id")},
        }
        side = {
            k: {"before": before[k], "after": after[k]}
            for k in ("status", "assignee", "priority", "labels", "start", "due", "subscribers")
            if before[k] != after[k]
        }
        if side:
            result["also_changed_by_worksection"] = side
        return result

    async def set_subscribers(self, task_id: str, people: list[str]) -> dict[str, Any]:
        await self.client.ready()
        ids = sorted({self._pick_person(p) for p in people})
        async with self._writes:
            before, _ = await self._read(task_id)
            path = _task_path(task_id)
            form = forms.parse(await self.client.act(path, "task_edit_subscribers:show"))
            await self.client.submit(form, form.data(ids_user=",".join(map(str, ids))), path=path)
            after, _ = await self._read(task_id)
        wanted = {self._person(i) for i in ids}
        if not wanted <= set(after["subscribers"]) or set(after["subscribers"]) - wanted - {
            after["assignee"]
        }:
            raise NotSaved(f"wanted {sorted(map(str, wanted))}, now {after['subscribers']}")
        return {"saved": True, "before": before["subscribers"], "after": after["subscribers"]}

    async def _relate(
        self, task_id: str, related_task_id: str, action: str, params: dict[str, Any], linked: bool
    ) -> list[Any]:
        path = _task_path(task_id)
        _task_path(related_task_id)
        if str(task_id) == str(related_task_id):
            raise ValueError("a task cannot be linked to itself")
        async with self._writes:
            before, _ = await self._read(task_id)
            if any(r["task_id"] == str(related_task_id) for r in before["relations"]) == linked:
                raise ValueError(
                    f"the tasks are {'already' if linked else 'not'} linked: {before['relations']}"
                )
            await self.client.act(
                path,
                action,
                params={"id_related_task": related_task_id, "skip_notify": 1, **params},
            )
            after, _ = await self._read(task_id)
        if any(r["task_id"] == str(related_task_id) for r in after["relations"]) != linked:
            raise NotSaved(f"links are now {after['relations']}")
        relations: list[Any] = after["relations"]
        return relations

    async def add_relation(
        self, task_id: str, related_task_id: str, kind: str = "related"
    ) -> dict[str, Any]:
        if kind not in RELATIONS:
            raise ValueError(f"kind must be one of {list(RELATIONS)}")
        return {
            "saved": True,
            "relations": await self._relate(
                task_id, related_task_id, "task_relations:add", {"type": RELATIONS[kind]}, True
            ),
        }

    async def remove_relation(self, task_id: str, related_task_id: str) -> dict[str, Any]:
        return {
            "saved": True,
            "relations": await self._relate(
                task_id, related_task_id, "task_relations:delete", {"confirmed": 1}, False
            ),
        }

    async def complete_task(self, task_id: str, notify: bool = False) -> dict[str, Any]:
        return await self._switch(task_id, "task_done:show", True, notify)

    async def reopen_task(self, task_id: str, notify: bool = False) -> dict[str, Any]:
        return await self._switch(task_id, "task_reopen:show", False, notify)

    async def delete_task(self, task_id: str, with_open_subtasks: bool = False) -> dict[str, Any]:
        path = _task_path(task_id)
        async with self._writes:
            task, _ = await self._read(task_id)
            still_open = [s["title"] for s in task["subtasks"] if not s["closed"]]
            if still_open and not with_open_subtasks:
                raise ValueError(
                    f"nothing was deleted: the task has open subtasks {still_open}; "
                    "pass with_open_subtasks=true to delete them too"
                )
            menu = await self.client.act(path, "task_menu:show", params={"full": 1})
            answer = await self.client.follow(_signed_link(path, menu, "task_delete:process"))
            if "task_delete:show" in answer:  # Worksection's own warning about open subtasks
                if not with_open_subtasks:
                    raise ValueError(
                        "nothing was deleted: Worksection reports open subtasks "
                        "deeper in this task; "
                        "pass with_open_subtasks=true to delete them too"
                    )
                form = forms.parse(
                    await self.client.follow(_signed_link(path, answer, "task_delete:show"))
                )
                if form.data().get("action") != "task_delete:apply":
                    raise ProtocolChanged("the delete dialog looks different; nothing was deleted")
                await self.client.submit(form, form.data(skip_notify="1"), path=path)
            else:
                await self.client.follow(
                    _signed_link(path, answer, "task_delete:apply"), params={"skip_notify": "1"}
                )
            if str(task_id) in await self._rows(task["project_id"]):
                raise NotSaved(f"task {task_id} is still in the project")
        return {
            "deleted": True,
            "task_id": str(task_id),
            "title": task["title"],
            "subtasks_deleted": [s["title"] for s in task["subtasks"]],
        }

    async def post_comment(
        self,
        task_id: str,
        text: str,
        notify: bool = False,
        *,
        _files_fields: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:
        if not text.strip() and not _files_fields:
            raise ValueError("the comment is empty")
        path = _task_path(task_id)
        async with self._writes:
            page = await self.client.page(path)
            known = set(protocol.comment_ids(page))
            form = forms.parse(page, "form.commentForm")
            data = form.data(
                descr=to_html(text), skip_notify="0" if notify else "1", action="comment_save:do"
            )
            await self.client.submit(form, {**data, **(_files_fields or {})}, path=path)
            new = [
                c
                for c in await self._comments(task_id, await self.client.page(path))
                if c["id"] not in known
            ]
        mine = [c for c in new if _same_text(c["text"], text)]
        if len(mine) != 1:
            raise NotSaved(
                "the comment was sent but reads back differently: "
                + json.dumps(new, ensure_ascii=False)
            )
        return {"saved": True, "task_id": str(task_id), "comment": mine[0]}

    async def _own_comment(self, task_id: str, comment_id: str) -> tuple[dict[str, Any], str]:
        listed = {
            c["id"]: c
            for c in await self._comments(task_id, await self.client.page(_task_path(task_id)))
        }
        if str(comment_id) not in listed:
            raise ValueError(f"task {task_id} has no comment {comment_id}")
        markup = await self.client.act(
            _task_path(task_id), "comment_item:show", params={"id_comment": comment_id}
        )
        return listed[str(comment_id)], markup

    async def update_comment(
        self, task_id: str, comment_id: str, text: str, notify: bool = False
    ) -> dict[str, Any]:
        if not text.strip():
            raise ValueError("the comment is empty; use delete_comment to remove it")
        path = _task_path(task_id)
        async with self._writes:
            before, markup = await self._own_comment(task_id, comment_id)
            mda = protocol.signatures(markup).get("comment_edit:show")
            if mda is None:
                raise ProtocolChanged("Worksection does not let you edit this comment")
            opened = await self.client.act(
                path, "comment_edit:show", mda=mda, params={"id_comment": comment_id}
            )
            form = forms.parse(opened, "form.commentForm")
            data = form.data(descr=to_html(text), skip_notify="0" if notify else "1")
            if (
                str(data.get("id_comment")) != str(comment_id)
                or data.get("action") != "comment_edit:do"
            ):
                raise ProtocolChanged("the edit form is for another comment; nothing was sent")
            await self.client.submit(form, data, path=path)
            after, _ = await self._own_comment(task_id, comment_id)
        if not _same_text(after["text"], text):
            raise NotSaved(f"the comment now reads: {after['text']!r}")
        return {"saved": True, "before": before["text"], "comment": after}

    async def delete_comment(self, task_id: str, comment_id: str) -> dict[str, Any]:
        path = _task_path(task_id)
        async with self._writes:
            comment, markup = await self._own_comment(task_id, comment_id)
            link = _signed_link(path, markup, "comment_delete:do")
            if f"id_comment={comment_id}" not in link:
                raise ProtocolChanged("the delete link is for another comment; nothing was sent")
            await self.client.follow(link, params={"skip_notify": "1"})
            left = {c["id"] for c in await self._comments(task_id, await self.client.page(path))}
            if str(comment_id) in left:
                raise NotSaved(f"comment {comment_id} is still there")
        return {"deleted": True, "comment": comment}

    async def upload_file(
        self, task_id: str, name: str, content: bytes, text: str = "", notify: bool = False
    ) -> dict[str, Any]:
        if len(content) > MAX_UPLOAD_BYTES:
            raise ValueError(f"{name} is larger than {MAX_UPLOAD_BYTES} bytes")
        card = await self.client.upload(name, content, referer=_task_path(task_id))
        fields: dict[str, list[str]] = {}
        for key, value in forms.parse(f"<form>{card}</form>").fields:
            fields.setdefault(key, []).append(value)
        if not any(fields.get("ufile_[file][]", [])):
            raise NotSaved(f"Worksection did not take {name}: {to_text(card)[:200]}")
        out = await self.post_comment(task_id, text, notify, _files_fields=fields)
        if len(out["comment"]["files"]) != 1:
            raise NotSaved(f"the comment was added without {name}")
        return out

    async def download_file(self, file_id: str) -> tuple[str, bytes]:
        if not _ID.fullmatch(str(file_id)):
            raise ValueError("file_id must be a number, see get_task")
        response = await self.client.download(file_id)
        disposition = response.headers.get("content-disposition", "")
        m = re.search(r"filename\*=UTF-8''([^;]+)", disposition)
        if m is None:
            raise ProtocolChanged("Worksection did not send a file")
        # The name comes from the server: never let it be a path or a hidden file.
        name = re.sub(r"[/\\:\x00-\x1f]", "_", unquote(m.group(1))).lstrip(".")
        return name or f"file-{file_id}", response.content
