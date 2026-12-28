"""Tools of web mode: the same names as the API tools wherever the action is the same.

Changes are silent unless ``notify`` is set, and are reported only after reading them back.
"""

from __future__ import annotations

import base64
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from worksection_mcp.errors import PathNotAllowedError
from worksection_mcp.tooling import ToolContext, tool
from worksection_mcp.tools.files import DEFAULT_MAX_DOWNLOAD_BYTES, FileSource
from worksection_mcp.web import login
from worksection_mcp.web.client import REFRESH_AFTER
from worksection_mcp.web.errors import NotLoggedIn, ProtocolChanged
from worksection_mcp.web.operations import WebOperations

SIGN_IN_AGAIN = (
    "a sign-in window is opening on this computer: ask the user to sign in there, then repeat "
    "the call (if it was a change, read the task first). If no window appears, run "
    "`worksection-mcp login`"
)


class WebInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskInput(WebInput):
    task_id: int = Field(gt=0, description="Task number, as in /task/<number>/.")


class Notify(WebInput):
    notify: bool = Field(
        default=False,
        description="true sends Worksection's usual notifications; the default is silent.",
    )


class ProjectTasksInput(WebInput):
    project_id: int = Field(gt=0, description="Project to list tasks from.")
    state: Literal["open", "closed", "all"] = Field(default="open", description="Which tasks.")
    assignee: str | None = Field(default=None, description="Full name, email or id.")
    text: str | None = Field(default=None, description="Only titles containing this text.")


class TaskFields(Notify):
    description: str | None = Field(
        default=None, description="Plain text; blank lines separate paragraphs."
    )
    priority: int | None = Field(
        default=None,
        ge=0,
        le=10,
        description="10 critical, 8 high, 5 medium, 3 low, 1 none, 0 pause.",
    )


class MoreTaskFields(TaskFields):
    status: str | None = Field(default=None, description="Status name or id, see get_options.")
    labels: list[str] | None = Field(
        default=None, description="The full set of label names or ids; [] removes all."
    )
    start: str | None = Field(
        default=None, description="YYYY-MM-DD, needs a due date; an empty string clears it."
    )
    due: str | None = Field(default=None, description="YYYY-MM-DD; an empty string clears it.")
    assignee: str | None = Field(
        default=None, description="Full name, email or id, see get_options."
    )


class CreateTaskInput(MoreTaskFields):
    project_id: int = Field(gt=0, description="Project to create the task in.")
    title: str = Field(max_length=250, description="Task title, without emoji.")
    subtasks: list[str] = Field(default_factory=list, description="Titles of subtasks to add.")


class CreateSubtaskInput(TaskFields, TaskInput):
    title: str = Field(max_length=250, description="Subtask title, without emoji.")


class UpdateTaskInput(MoreTaskFields, TaskInput):
    title: str | None = Field(default=None, max_length=250, description="New title.")


class SwitchTaskInput(Notify, TaskInput):
    """A task and whether to notify."""


class MoveTaskInput(SwitchTaskInput):
    project_id: int | None = Field(
        default=None, gt=0, description="Target project; omit to stay in the current one."
    )
    parent_id: int | None = Field(
        default=None, gt=0, description="New parent task; omit for the top level."
    )


class SubscribersInput(TaskInput):
    people: list[str] = Field(description="The full list: names, emails or ids.")


class RelationInput(TaskInput):
    related_task_id: int = Field(gt=0, description="The other task.")


class AddRelationInput(RelationInput):
    kind: Literal["related", "blocked_by", "starts_after_finish", "starts_after_start"] = Field(
        default="related",
        description=(
            "blocked_by: this task waits for the other. starts_after_finish and "
            "starts_after_start tie its start to the other task."
        ),
    )


class Confirmed(WebInput):
    confirm: bool = Field(default=False, description="Must be true.")

    @model_validator(mode="after")
    def _require_confirmation(self) -> Confirmed:
        if not self.confirm:
            raise ValueError("this tool requires confirm=true")
        return self


class RemoveRelationInput(Confirmed, RelationInput):
    """A link to remove."""


class DeleteTaskInput(Confirmed, TaskInput):
    with_open_subtasks: bool = Field(
        default=False, description="Allow deleting a task that still has open subtasks."
    )


class PostCommentInput(SwitchTaskInput):
    text: str = Field(description="Comment text.")


class UpdateCommentInput(PostCommentInput):
    comment_id: int = Field(gt=0, description="Comment id, from get_task.")


class DeleteCommentInput(Confirmed, TaskInput):
    comment_id: int = Field(gt=0, description="Comment id, from get_task.")


class UploadFileInput(FileSource, SwitchTaskInput):
    text: str = Field(default="", description="Text of the comment that carries the file.")


class DownloadFileInput(WebInput):
    file_id: int = Field(gt=0, description="File id, from get_task.")
    save_to_workspace: bool = Field(
        default=False,
        description="Save into FILE_WORKSPACE_DIR instead of returning the content.",
    )


Operation = Callable[[WebOperations, Any], Awaitable[Any]]


def web_tool(
    name: str, description: str, input_model: type[BaseModel], *, destructive: bool = False
) -> Callable[[Operation], Operation]:
    """Register a web-mode tool that needs a live sign-in."""

    def decorator(operation: Operation) -> Operation:
        async def handler(context: ToolContext, args: Any) -> Any:
            if context.web is None:
                raise NotLoggedIn("this tool works in web mode only")
            client = context.web.client
            try:
                await client.ready(max_age=REFRESH_AFTER)
                try:
                    return await operation(context.web, args)
                except ProtocolChanged:
                    # An ended session looks like a changed page; tell them apart.
                    await client.ready(max_age=0)
                    raise
            except NotLoggedIn as exc:
                login.open_window()
                raise NotLoggedIn(f"{exc}; {SIGN_IN_AGAIN}") from None

        tool(
            name=name,
            description=description,
            input_model=input_model,
            destructive=destructive,
            backends=("web",),
        )(handler)
        return operation

    return decorator


@web_tool("get_projects", "List projects with their ids.", WebInput)
async def get_projects(web: WebOperations, _args: WebInput) -> Any:
    return await web.get_projects()


@web_tool("get_options", "List valid statuses, labels, people and priorities with ids.", WebInput)
async def get_options(web: WebOperations, _args: WebInput) -> Any:
    return await web.get_options()


@web_tool(
    "get_tasks",
    "List a project's tasks, subtasks included, with status, priority, dates and assignee.",
    ProjectTasksInput,
)
async def get_tasks(web: WebOperations, args: ProjectTasksInput) -> Any:
    return await web.get_tasks(str(args.project_id), args.state, args.assignee, args.text)


@web_tool(
    "get_task",
    "Fetch one task in full: description, fields, files, links, subtasks and comments.",
    TaskInput,
)
async def get_task(web: WebOperations, args: TaskInput) -> Any:
    return await web.get_task(str(args.task_id))


@web_tool(
    "create_task",
    "Create a task with any fields and subtasks, then read it back. Assigned to the signed-in "
    "user unless assignee is given. If it fails after creation, the error carries the new id.",
    CreateTaskInput,
)
async def create_task(web: WebOperations, args: CreateTaskInput) -> Any:
    return await web.create_task(**{**args.model_dump(), "project_id": str(args.project_id)})


@web_tool("create_subtask", "Create a subtask under an existing task.", CreateSubtaskInput)
async def create_subtask(web: WebOperations, args: CreateSubtaskInput) -> Any:
    return await web.create_subtask(**{**args.model_dump(), "task_id": str(args.task_id)})


@web_tool(
    "update_task",
    "Change any fields of a task; only the fields passed are touched. Returns before and after "
    "as read back from Worksection, and fails if a value was not saved.",
    UpdateTaskInput,
)
async def update_task(web: WebOperations, args: UpdateTaskInput) -> Any:
    return await web.update_task(**{**args.model_dump(), "task_id": str(args.task_id)})


@web_tool(
    "complete_task",
    "Close a task. Worksection closes its open subtasks too; the result lists them.",
    SwitchTaskInput,
)
async def complete_task(web: WebOperations, args: SwitchTaskInput) -> Any:
    return await web.complete_task(str(args.task_id), args.notify)


@web_tool("reopen_task", "Reopen a previously completed task.", SwitchTaskInput)
async def reopen_task(web: WebOperations, args: SwitchTaskInput) -> Any:
    return await web.reopen_task(str(args.task_id), args.notify)


@web_tool(
    "move_task",
    "Move a task with its subtasks to another project, under another task, or to the top level.",
    MoveTaskInput,
)
async def move_task(web: WebOperations, args: MoveTaskInput) -> Any:
    return await web.move_task(
        str(args.task_id),
        str(args.project_id) if args.project_id else None,
        str(args.parent_id) if args.parent_id else None,
        args.notify,
    )


@web_tool(
    "set_subscribers",
    "Replace the list of people subscribed to a task. The assignee always stays subscribed.",
    SubscribersInput,
)
async def set_subscribers(web: WebOperations, args: SubscribersInput) -> Any:
    return await web.set_subscribers(str(args.task_id), args.people)


@web_tool(
    "add_relation", "Link two tasks, for example as blocked by one another.", AddRelationInput
)
async def add_relation(web: WebOperations, args: AddRelationInput) -> Any:
    return await web.add_relation(str(args.task_id), str(args.related_task_id), args.kind)


@web_tool(
    "remove_relation",
    "Remove the link between two tasks; the tasks stay. Only available when "
    "ALLOW_DESTRUCTIVE_OPERATIONS=true, and requires confirm=true.",
    RemoveRelationInput,
    destructive=True,
)
async def remove_relation(web: WebOperations, args: RemoveRelationInput) -> Any:
    return await web.remove_relation(str(args.task_id), str(args.related_task_id))


@web_tool(
    "delete_task",
    "Permanently delete a task with its subtasks. Refuses, listing them, if some are still open. "
    "Only available when ALLOW_DESTRUCTIVE_OPERATIONS=true, and requires confirm=true.",
    DeleteTaskInput,
    destructive=True,
)
async def delete_task(web: WebOperations, args: DeleteTaskInput) -> Any:
    return await web.delete_task(str(args.task_id), args.with_open_subtasks)


@web_tool("post_comment", "Add a comment to a task. Colleagues can see it.", PostCommentInput)
async def post_comment(web: WebOperations, args: PostCommentInput) -> Any:
    return await web.post_comment(str(args.task_id), args.text, args.notify)


@web_tool("update_comment", "Replace the text of an existing comment.", UpdateCommentInput)
async def update_comment(web: WebOperations, args: UpdateCommentInput) -> Any:
    return await web.update_comment(str(args.task_id), str(args.comment_id), args.text, args.notify)


@web_tool(
    "delete_comment",
    "Permanently delete a comment. Only available when ALLOW_DESTRUCTIVE_OPERATIONS=true, and "
    "requires confirm=true.",
    DeleteCommentInput,
    destructive=True,
)
async def delete_comment(web: WebOperations, args: DeleteCommentInput) -> Any:
    return await web.delete_comment(str(args.task_id), str(args.comment_id))


def save_new(folder: Path | None, name: str, content: bytes) -> Path:
    """Write into the workspace under a free name; an existing file is never replaced."""
    if folder is None or not folder.is_dir():
        raise PathNotAllowedError("set FILE_WORKSPACE_DIR to an existing directory to save files")
    target, number = folder / name, 1
    while True:
        try:
            with target.open("xb") as stream:
                stream.write(content)
            return target
        except FileExistsError:
            number += 1
            target = folder / f"{Path(name).stem} ({number}){Path(name).suffix}"


@web_tool(
    "upload_file",
    "Attach a file of up to 20 MB to a task as a comment. Provide the content inline as base64, "
    "or name a file inside the configured workspace directory.",
    UploadFileInput,
)
async def upload_file(web: WebOperations, args: UploadFileInput) -> Any:
    name, content = args.read(web.workspace)
    return await web.upload_file(str(args.task_id), name, content, args.text, args.notify)


@web_tool(
    "download_file",
    "Fetch a file attached to a task. Returns it inline as base64, or saves it into the "
    "configured workspace directory without ever replacing an existing file.",
    DownloadFileInput,
)
async def download_file(web: WebOperations, args: DownloadFileInput) -> Any:
    name, content = await web.download_file(str(args.file_id))
    report = {"filename": name, "size_bytes": len(content)}
    if args.save_to_workspace:
        return {**report, "saved_as": save_new(web.workspace, name, content).name}
    if len(content) > DEFAULT_MAX_DOWNLOAD_BYTES:
        return {**report, "detail": "too large to return inline; use save_to_workspace"}
    return {**report, "content_base64": base64.b64encode(content).decode("ascii")}
