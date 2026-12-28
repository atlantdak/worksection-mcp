"""A small stand-in for the Worksection site that can misbehave on purpose."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

import worksection_mcp.tools  # noqa: F401 - registers every tool
from worksection_mcp.auth.base import NoApiAuth
from worksection_mcp.config import load_settings
from worksection_mcp.http.client import WorksectionClient
from worksection_mcp.tooling import ToolContext
from worksection_mcp.web.client import WebClient
from worksection_mcp.web.operations import WebOperations
from worksection_mcp.web.store import SessionStore

EPOCH = datetime(1970, 1, 1)
A, B, C = "a" * 32, "b" * 32, "c" * 32
CONFIG = (
    "{'team':{'5':{'name':\"Ann\",'email':\"ann@x.test\"},'6':{'name':\"Bob\",'email':\"\"}},"
    "'tags':{'2':{'order':0,'name':\"Inbox\",'id_group':0,'id_type':9},'100':{'order':1,'name':\"Doing\",'id_group':-1},"
    "'200':{'order':1,'name':\"IT\",'id_group':3}}}"
    # The account's clock is two hours ahead of UTC.
    "'date_sync_timestamp':1700000000,'date_sync_time':\"2023-11-15 00:13:20\""
    f"'default_hash':\"{A}\""
)
KEYS = "id_project id_parent id_parent_top id_user_to id_user_from id_stage class name status"
COLUMNS = [*KEYS.split(), "important", "datestart", "dateend"]
# opener: (action the form carries, fields it offers)
FORMS: dict[str, tuple[str, list[str]]] = {
    "task_edit_priority:show": ("task_edit_priority:do", ["important"]),
    "task_edit_stage:show": ("task_edit_stage:apply", ["id_stage"]),
    "task_edit_descr:show": ("task_edit_descr:apply", ["descr"]),
    "task_edit_tags:show": ("task_edit_tags:apply", ["tags"]),
    "task_edit_user:show": ("task_edit_user:apply", ["id_user_to"]),
    "task_edit_terms:show": ("task_edit_terms:apply", ["is_term", "datestart", "dateend"]),
    "task_edit_subscribers:show": ("task_edit_subscribers:apply", ["ids_user"]),
    "task_done:show": ("task_done:apply", []),
    "task_reopen:show": ("task_reopen:apply", []),
}


def signed(*names: str) -> str:
    return " ".join(f'"action={name}&mda={A}"' for name in names)


def form(path: str, attributes: str = "", **fields: str) -> str:
    inputs = "".join(f'<input name="{k}" value="{v}">' for k, v in fields.items())
    return f'<form method="post" action="{path}" {attributes}>{inputs}</form>'


def new_task(name: str, project: int = 7, parent: int = 0, priority: int = 1) -> dict[str, Any]:
    row = dict.fromkeys(COLUMNS, 0) | {"id_user_to": 5, "id_user_from": 5, "class": ""}
    place = {"id_project": project, "id_parent": parent, "id_parent_top": parent}
    return {**row, **place, "name": name, "important": priority}


class FakeSite:
    def __init__(self) -> None:
        self.tasks: dict[str, dict[str, Any]] = {"1": new_task("One")}
        self.descr = {"1": "<p>old</p>"}
        self.comments: dict[str, dict[str, Any]] = {}
        self.relations: dict[str, str] = {}
        self.subscribers = ["5"]
        self.requests: list[httpx.Request] = []
        self.sent: list[tuple[str, dict[str, str]]] = []
        self.ignore: set[str] = set()
        self.fail: set[str] = set()
        self.ended = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        action, path = request.url.params.get("action"), request.url.path
        body: dict[str, str] = {}
        if request.method == "POST" and b"form-data" not in request.content:
            body = dict(httpx.QueryParams(request.content.decode()))
        if action == "login:session":
            status = "login" if self.ended else "ok"
            answer = {"status": status, "action": f"action=workspace_config:show&mda={B}"}
            cookie = {"set-cookie": "usid=fresh; Max-Age=2592000"}
            return httpx.Response(200, json=answer, headers=cookie)
        if path.startswith("/file/"):
            disposition = "attachment; filename*=UTF-8''..%2F..%2Fevil.txt"
            return httpx.Response(200, content=b"x", headers={"content-disposition": disposition})
        return httpx.Response(200, text=self.answer(path, action, dict(request.url.params), body))

    def answer(self, path: str, action: str | None, query: dict[str, str], body: Any) -> str:
        if path == "/projects/":
            blob = '<script type="application/json">{"name":"Site"}</script>'
            return signed("login:session") + f'<project-name data-project="7">{blob}</project-name>'
        if action == "workspace_config:show":
            return CONFIG + signed("task_draft:show", "task_draft:publish", *FORMS)
        if self.ended:
            return "<html>sign-in page</html>"
        if path.startswith("/project/"):
            return self.grid(int(path.split("/")[2]))
        if action == "task_draft:show":
            place = {k: v for k, v in query.items() if k.startswith("id_")}
            blank = {"name": "", "descr": "", "important": "1", "skip_notify": ""}
            return form("/ajax/", 'id="taskCreate"', **place, **blank)
        if action == "task_draft:publish":
            return self.create(body)
        if path == "/ajax/":  # an uploaded file waiting to be attached
            return (
                '<input name="ufile_[file][]" value="tmp1"><input name="ufile_[name][]" value="f">'
            )
        return self.task(path, action, query, body)

    def grid(self, project: int) -> str:
        rows = {k: list(v.values()) for k, v in self.tasks.items() if v["id_project"] == project}
        data = f"'data':{json.dumps(rows)},'keys':{json.dumps(COLUMNS)}"
        data = f"{{'init':{{'type':\"inline_load\",{data}}}}}"
        return f'App.core.page.provide_params("tasks_grid", {data});'

    def create(self, body: dict[str, str]) -> str:
        self.sent.append(("task_draft:publish", body))
        new = str(max(map(int, self.tasks)) + 1)
        parent, priority = int(body.get("id_parent", 0)), int(body["important"])
        self.tasks[new] = new_task(body["name"], int(body["id_project"]), parent, priority)
        self.descr[new] = body["descr"]
        return f"App.object_state.update('task', {new}, {{\"add\":{{}}}});"

    def task(self, path: str, action: str | None, query: dict[str, str], body: Any) -> str:
        match = re.fullmatch(r"/task/(\d+)/", path)
        assert match is not None
        tid = match.group(1)
        if action in FORMS:
            carried, fields = FORMS[action]
            blank = dict.fromkeys([*fields, "skip_notify"], "")
            return form(path, action=carried, mda=A, **blank)
        if action == "task_menu:show":
            names = ("task_delete:process", "task_move_to:step1")
            return " ".join(f'x("{path}?action={name}&mda={A}")' for name in names)
        if action == "task_move_to:step1":
            blank = dict.fromkeys(["id_project_to", "id_task_to", "id_subtask_to"], "0")
            return form("#", action="task_move_to:step2", mda=A, **blank)
        if action == "task_delete:process":
            open_children = [
                t for t in self.tasks.values() if t["id_parent"] == int(tid) and not t["status"]
            ]
            step = "show" if open_children else "apply"
            return f'go("{path}?notify_action=0&action=task_delete:{step}&mda={B}")'
        if action == "task_delete:show":
            return form(path, force="1", action="task_delete:apply", mda=A)
        if action == "comment_item:show":
            return "".join(self.comment(path, i) for i in query["id_comment"].split(","))
        if action == "comment_edit:show":
            hidden = {"id_comment": query["id_comment"], "action": "comment_edit:do", "mda": A}
            return form(path, 'class="commentForm"', **hidden, descr="", skip_notify="")
        done = action or body.get("action")
        if done:
            data = body or query
            self.sent.append((done, data))
            if done in self.fail:
                return "boom"
            return "" if done in self.ignore else self.apply(path, tid, done, data)
        return self.page(path, tid)

    def comment(self, path: str, key: str) -> str:
        entry = self.comments[key]
        edit = f'<a href="{path}?action=comment_edit:show&mda={A}"></a>'
        delete = f'<a href="{path}?action=comment_delete:do&mda={A}&id_comment={key}"></a>'
        return (
            f'<div class="commentList__item" data-id="{key}" data-author="5" data-dt="1700000000">'
            f'<div class="text"><div class="page_content">{entry["text"]}</div></div>'
            f"{entry['files']}{edit}{delete}</div>"
        )

    def apply(self, path: str, tid: str, action: str, data: dict[str, str]) -> str:
        task = self.tasks[tid]
        family = [task, *(t for t in self.tasks.values() if t["id_parent"] == int(tid))]
        if action == "task_move_to:step2":
            place = {k: data[k] for k in ("id_project_to", "id_task_to", "id_subtask_to")}
            blank = {f"id_user_to[{tid}]": "", f"dateend[{tid}]": "", "skip_notify": ""}
            return form(path, action="task_move_to:apply", mda=A, **place, **blank)
        if action == "task_move_to:apply":
            parent = int(data["id_subtask_to"]) or int(data["id_task_to"])
            task |= {"id_parent": parent, "id_parent_top": parent}
            task["id_user_to"] = int(data[f"id_user_to[{tid}]"] or 0)
            for member in family:
                member["id_project"] = int(data["id_project_to"])
        elif action in {"task_edit_priority:do", "task_edit_stage:apply", "task_edit_user:apply"}:
            key: str = next(k for k in ("important", "id_stage", "id_user_to") if k in data)
            task[key] = int(data[key])
        elif action == "task_edit_name:apply":
            task["name"] = data["name"]
        elif action == "task_edit_descr:apply":
            self.descr[tid] = data["descr"]
        elif action == "task_edit_tags:apply":
            task["class"] = " ".join(f"t{x}" for x in data["tags"].split(",") if x)
        elif action == "task_edit_terms:apply":
            self.dates(task, data)
        elif action == "task_edit_subscribers:apply":
            self.subscribers = data["ids_user"].split(",")
        elif action in {"task_done:apply", "task_reopen:apply"}:
            for member in family if action == "task_done:apply" else [task]:
                member["status"] = int(action == "task_done:apply")
        elif action == "task_delete:apply":
            for key in [k for k, t in self.tasks.items() if t in family]:
                del self.tasks[key]
        elif action == "task_relations:add":
            self.relations[data["id_related_task"]] = data["type"]
        elif action == "task_relations:delete":
            del self.relations[data["id_related_task"]]
        elif action == "comment_save:do":
            card = (
                '<div class="fileItem" data-id="9"><i class="name"><a data-title="f"></a></i></div>'
            )
            files = card if data.get("ufile_[file][]") else ""
            self.comments[str(len(self.comments) + 1)] = {"text": data["descr"], "files": files}
        elif action == "comment_edit:do":
            self.comments[data["id_comment"]]["text"] = data["descr"]
        elif action == "comment_delete:do":
            del self.comments[data["id_comment"]]
        return ""

    def dates(self, task: dict[str, Any], data: dict[str, str]) -> None:
        for key, kinds in (("datestart", "2"), ("dateend", "12")):
            value = data[key] if data["is_term"] in kinds else ""
            moment = datetime.strptime(value, "%d.%m.%Y") if value else None
            task[key] = int((moment - EPOCH).total_seconds()) - 2 * 3600 if moment else 0

    def page(self, path: str, tid: str) -> str:
        children = {
            k: list(v.values()) for k, v in self.tasks.items() if v["id_parent"] == int(tid)
        }
        links = "".join(
            f'<a data-relation="{k}" data-type="{v}" data-title="x"></a>'
            for k, v in self.relations.items()
        )
        people = "".join(
            f'<a class="commentForm__subscribers__item" data-id="{i}"></a>'
            for i in self.subscribers
        )
        comment = {"action": "comment_save:do", "mda": A, "descr": "", "skip_notify": ""}
        listed = json.dumps([["comment", int(k)] for k in self.comments])
        return (
            f'<div id="taskView" data-project="{self.tasks[tid]["id_project"]}">'
            f'<div class="taskView__group-descr"><div class="descr">{self.descr[tid]}</div></div>'
            f'<div class="taskView__params__item-relations">{links}</div>{people}</div>'
            + form(path, 'class="commentForm"', **comment)
            + f'"{path}?action=task_edit_name:apply&mda={A}"'
            + signed("task_relations:add", "task_relations:delete", "comment_item:show")
            + f"App.subtasks.data.init('task', {json.dumps(children or [])}, "
            f"{json.dumps(COLUMNS if children else [])});"
            f"App.comments.set_data({tid}, {listed}, []);"
        )


def make_web(
    site: Any, state_dir: Path, *, signed_in: bool = True, **overrides: object
) -> ToolContext:
    base: dict[str, object] = {"auth_mode": "web", "worksection_account": "acme"}
    settings = load_settings(**{**base, "state_dir": state_dir, **overrides})
    store = SessionStore(settings)
    if signed_in:
        store.save({"usid": "old", "lang": "2"}, "UA", 5)
    client = WebClient(store, transport=httpx.MockTransport(site))
    web = WebOperations(client, settings.file_workspace_dir)
    return ToolContext(settings=settings, client=WorksectionClient(settings, NoApiAuth()), web=web)
