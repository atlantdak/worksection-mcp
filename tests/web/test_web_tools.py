"""Every web-mode tool, called the way a client calls it, against a stand-in site."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from tests.web.fake import FakeSite, make_web, new_task
from worksection_mcp.errors import DestructiveOperationDisabled, PathNotAllowedError
from worksection_mcp.tooling import ToolContext, dispatch
from worksection_mcp.web import login
from worksection_mcp.web.errors import NotSaved, RequestRejected


@pytest.fixture(autouse=True)
def _no_real_window(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(login, "open_window", lambda: pytest.fail("a window was opened"))
    yield


@pytest.fixture
def site() -> FakeSite:
    return FakeSite()


@pytest.fixture
def web(site: FakeSite, tmp_path: Path) -> ToolContext:
    workspace = tmp_path / "files"
    workspace.mkdir()
    return make_web(
        site, tmp_path / "state", allow_destructive_operations=True, file_workspace_dir=workspace
    )


async def test_reading(web: ToolContext) -> None:
    assert await dispatch(web, "get_projects", {}) == {"projects": [{"id": "7", "name": "Site"}]}
    options = await dispatch(web, "get_options", {})
    assert {"id": 100, "name": "Doing"} in options["statuses"]
    listed = await dispatch(web, "get_tasks", {"project_id": 7, "assignee": "ann", "text": "ON"})
    assert [t["title"] for t in listed["tasks"]] == ["One"]
    assert (await dispatch(web, "get_tasks", {"project_id": 7, "state": "closed"}))["count"] == 0
    assert (await dispatch(web, "get_task", {"task_id": 1}))["description"] == "old"


async def test_every_field_is_changed_silently_and_read_back(
    web: ToolContext, site: FakeSite
) -> None:
    wanted = {
        "title": "Two",
        "description": "a: b/c\n\nd <e>",
        "priority": 8,
        "status": "doing",
        "labels": ["IT"],
        "start": "2026-12-01",
        "due": "2026-12-31",
        "assignee": "Bob",
    }
    out = await dispatch(web, "update_task", {"task_id": 1, **wanted})
    after = {key: value["after"] for key, value in out["changed"].items()}
    assert after == {**wanted, "status": "Doing"}
    silent = [data.get("skip_notify") for action, data in site.sent if "edit_name" not in action]
    assert set(silent) == {"1"}
    cleared = await dispatch(web, "update_task", {"task_id": 1, "start": "", "due": ""})
    assert cleared["changed"]["due"]["after"] is None


async def test_notifications_are_opt_in(web: ToolContext, site: FakeSite) -> None:
    await dispatch(web, "update_task", {"task_id": 1, "priority": 5, "notify": True})
    assert site.sent[0][1]["skip_notify"] == ""


async def test_a_change_the_site_ignored_is_an_error(web: ToolContext, site: FakeSite) -> None:
    site.ignore.add("task_edit_priority:do")
    with pytest.raises(NotSaved, match='"wanted": 8, "now": 1'):
        await dispatch(web, "update_task", {"task_id": 1, "priority": 8})


@pytest.mark.parametrize(
    "bad",
    [
        {"status": "Dong"},
        {"priority": 11},
        {"due": "31.12.2026"},
        {"title": " "},
        {"title": "hi 😀"},
        {"start": "2026-12-01"},
        {"assignee": "Nobody"},
        {"unknown": 1},
        {},
    ],
)
async def test_bad_input_sends_nothing(
    web: ToolContext, site: FakeSite, bad: dict[str, Any]
) -> None:
    with pytest.raises(ValueError):
        await dispatch(web, "update_task", {"task_id": 1, **bad})
    assert site.sent == []


async def test_create_with_fields_and_subtasks(web: ToolContext) -> None:
    arguments = {"project_id": 7, "title": "New", "description": "text", "priority": 9}
    more = {"subtasks": ["s1", "s2"], "status": "Doing"}
    out = await dispatch(web, "create_task", {**arguments, **more})
    assert (out["task"]["priority"], out["task"]["status"]) == (9, "Doing")
    assert [s["title"] for s in out["task"]["subtasks"]] == ["s1", "s2"]


async def test_failure_after_creation_carries_the_id(web: ToolContext, site: FakeSite) -> None:
    site.ignore.add("task_edit_stage:apply")
    with pytest.raises(NotSaved, match=r"task 2 WAS created .* do not create it again"):
        await dispatch(web, "create_task", {"project_id": 7, "title": "New", "status": "Doing"})


async def test_complete_and_reopen(web: ToolContext) -> None:
    await dispatch(web, "create_subtask", {"task_id": 1, "title": "child"})
    out = await dispatch(web, "complete_task", {"task_id": 1})
    assert out["subtasks_changed_too"] == ["child"]
    assert "note" in await dispatch(web, "complete_task", {"task_id": 1})
    assert (await dispatch(web, "reopen_task", {"task_id": 1}))["closed"] is False


async def test_move_to_another_project_and_under_a_task(web: ToolContext, site: FakeSite) -> None:
    site.tasks["2"] = new_task("Parent", project=8)
    site.descr["2"] = ""
    out = await dispatch(web, "move_task", {"task_id": 1, "project_id": 8, "parent_id": 2})
    assert out["to"] == {"project_id": "8", "parent_id": "2"}
    assert "also_changed_by_worksection" not in out  # the assignee was carried over
    assert "note" in await dispatch(web, "move_task", {"task_id": 1, "parent_id": 2})
    with pytest.raises(ValueError, match="into itself"):
        await dispatch(web, "move_task", {"task_id": 2, "parent_id": 2})
    with pytest.raises(ValueError, match="is in project 8"):
        await dispatch(web, "move_task", {"task_id": 1, "project_id": 7, "parent_id": 2})


async def test_subscribers_and_relations(web: ToolContext) -> None:
    out = await dispatch(web, "set_subscribers", {"task_id": 1, "people": ["Ann", "Bob"]})
    assert out["after"] == ["Ann", "Bob"]
    link = {"task_id": 1, "related_task_id": 2}
    out = await dispatch(web, "add_relation", {**link, "kind": "blocked_by"})
    assert out["relations"][0]["kind"] == "blocked_by"
    with pytest.raises(ValueError, match="already linked"):
        await dispatch(web, "add_relation", link)
    out = await dispatch(web, "remove_relation", {**link, "confirm": True})
    assert out["relations"] == []


async def test_comments(web: ToolContext, site: FakeSite) -> None:
    posted = await dispatch(web, "post_comment", {"task_id": 1, "text": "first"})
    ref = {"task_id": 1, "comment_id": int(posted["comment"]["id"])}
    out = await dispatch(web, "update_comment", {**ref, "text": "second"})
    assert (out["before"], out["comment"]["text"]) == ("first", "second")
    with pytest.raises(ValueError, match="no comment 99"):
        await dispatch(web, "update_comment", {"task_id": 1, "comment_id": 99, "text": "x"})
    site.ignore.add("comment_delete:do")
    with pytest.raises(NotSaved, match="still there"):
        await dispatch(web, "delete_comment", {**ref, "confirm": True})
    site.ignore.clear()
    assert (await dispatch(web, "delete_comment", {**ref, "confirm": True}))["deleted"] is True


async def test_files_stay_inside_the_workspace(web: ToolContext, tmp_path: Path) -> None:
    (tmp_path / "files" / "a.txt").write_text("hello")
    (tmp_path / "secret").write_text("key")
    out = await dispatch(web, "upload_file", {"task_id": 1, "workspace_filename": "a.txt"})
    assert len(out["comment"]["files"]) == 1
    with pytest.raises(PathNotAllowedError):
        await dispatch(web, "upload_file", {"task_id": 1, "workspace_filename": "../secret"})
    inline = await dispatch(web, "download_file", {"file_id": 9})
    assert base64.b64decode(inline["content_base64"]) == b"x"
    save = {"file_id": 9, "save_to_workspace": True}
    names = [(await dispatch(web, "download_file", save))["saved_as"] for _ in range(2)]
    assert names == ["_.._evil.txt", "_.._evil (2).txt"]
    assert not (tmp_path / "evil.txt").exists()


async def test_deleting_is_confirmed_guarded_and_verified(web: ToolContext, site: FakeSite) -> None:
    await dispatch(web, "create_subtask", {"task_id": 1, "title": "child"})
    site.sent.clear()
    with pytest.raises(ValidationError, match="confirm=true"):
        await dispatch(web, "delete_task", {"task_id": 1})
    with pytest.raises(ValueError, match=r"nothing was deleted.*child"):
        await dispatch(web, "delete_task", {"task_id": 1, "confirm": True})
    assert site.sent == []
    everything = {"task_id": 1, "confirm": True, "with_open_subtasks": True}
    site.ignore.add("task_delete:apply")
    with pytest.raises(NotSaved, match="still in the project"):
        await dispatch(web, "delete_task", everything)
    site.ignore.clear()
    assert (await dispatch(web, "delete_task", everything))["subtasks_deleted"] == ["child"]


@pytest.mark.parametrize("name", ["delete_task", "delete_comment", "remove_relation"])
async def test_destructive_tools_are_off_by_default(
    site: FakeSite, tmp_path: Path, name: str
) -> None:
    with pytest.raises(DestructiveOperationDisabled):
        await dispatch(make_web(site, tmp_path), name, {"task_id": 1, "confirm": True})
    assert site.requests == []


async def test_a_lost_connection_is_not_retried(site: FakeSite, tmp_path: Path) -> None:
    posts = []

    def broken(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(1)
            raise httpx.ReadTimeout("late")
        return site(request)

    with pytest.raises(RequestRejected, match="check the task before repeating"):
        await dispatch(make_web(broken, tmp_path), "create_task", {"project_id": 7, "title": "New"})
    assert posts == [1]
