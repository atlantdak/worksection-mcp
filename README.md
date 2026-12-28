# worksection-mcp

[![CI](https://github.com/atlantdak/worksection-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/atlantdak/worksection-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A Model Context Protocol (MCP) server for the [Worksection](https://worksection.com)
project-management service. It speaks MCP over stdio, so any MCP-capable client can drive
Worksection projects, tasks, subtasks, comments, files and more.

One install covers everyone:

- **You have API access** (an admin key or an OAuth2 application): the server uses the
  official API and offers every tool, including time tracking and reports.
- **You do not** (it depends on the plan, and only an administrator can turn it on): the
  server works through your ordinary web sign-in. You sign in once in a browser window,
  and it stays signed in.

The server picks the mode from what you configure.

> This is an independent project, not affiliated with or endorsed by Worksection.

**Status: beta.** Web mode has been used on a real account. The API modes are covered by
tests but have not been confirmed on a live account yet; see
[API limitations](docs/API-LIMITATIONS.md). Reports from people with API access are welcome.

## Requirements

- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/)
- A Worksection account. API access is optional
- For web mode: Google Chrome or Microsoft Edge

## Quick start

1. **Point your MCP client at it — no clone needed.** `uv`'s `uvx` (the
   Python equivalent of `npx`) fetches and runs the server straight from
   this repository. For Claude Desktop or Claude Code, add:

   ```json
   {
     "mcpServers": {
       "worksection": {
         "command": "uvx",
         "args": ["--from", "git+https://github.com/atlantdak/worksection-mcp.git@v0.2.0", "worksection-mcp"],
         "env": {
           "WORKSECTION_ACCOUNT": "your-account"
         }
       }
     }
   }
   ```

   `your-account` is the first part of `https://your-account.worksection.com`. To update
   later, change `v0.2.0` to a newer [release](https://github.com/atlantdak/worksection-mcp/releases).

   In Claude Code the same is one command:

   ```bash
   claude mcp add worksection --scope user --env WORKSECTION_ACCOUNT=your-account -- \
     uvx --from git+https://github.com/atlantdak/worksection-mcp.git@v0.2.0 worksection-mcp
   ```

2. **Have an admin API key?** Add `"WORKSECTION_API_KEY": "your-key"` next to the account.
   For OAuth2, see [Authentication](#authentication--three-modes). Without either, leave it
   as it is.

3. Restart the client, then ask it to list your Worksection projects. Without API access a
   browser window opens: sign in there as usual and repeat the request.

### Running it standalone / hacking on the code

To run it directly from a terminal, or to modify the code:

```bash
git clone https://github.com/atlantdak/worksection-mcp.git
cd worksection-mcp
uv sync
export WORKSECTION_ACCOUNT=your-account   # the slug in https://your-account.worksection.com
export WORKSECTION_API_KEY=your-key
uv run worksection-mcp
```

No output and no error means it's working — it's now waiting on stdio for
an MCP client to connect. To use a local clone from an MCP client config instead
of `uvx`, replace `command`/`args` above with
`"command": "uv", "args": ["--directory", "/absolute/path/to/worksection-mcp", "run", "worksection-mcp"]`.

## Configuration

All settings are read from environment variables, or from `~/.worksection-mcp/.env` (start
from [`.env.example`](.env.example)). A `.env` in the current directory is not read: the
server runs inside whatever project is open, and that project must not change its settings.
None of the names have a prefix.

| Variable | Default | Purpose |
|---|---|---|
| `AUTH_MODE` | `auto` | `auto` uses `admin_key` when an API key is set, else `oauth` when an OAuth client id is set, else `web`. Set one of the three to force it |
| `WORKSECTION_ACCOUNT` | _(empty)_ | Bare account slug from `https://<slug>.worksection.com` (admin_key and web modes) |
| `WORKSECTION_API_KEY` | _(empty)_ | Admin API key (admin_key mode) |
| `OAUTH_CLIENT_ID` | _(unset)_ | OAuth2 application client id (oauth mode) |
| `OAUTH_CLIENT_SECRET` | _(unset)_ | OAuth2 application client secret (oauth mode) |
| `OAUTH_REDIRECT_PORT` | `18030` | Loopback port the login listener binds to; `0` picks a free ephemeral port |
| `FERNET_KEY` | _(unset)_ | Key used to encrypt stored OAuth tokens (oauth mode) |
| `ALLOW_DESTRUCTIVE_OPERATIONS` | `false` | Registers `delete_task`, `delete_comment`, `delete_costs` and `remove_relation` when `true` |
| `FILE_WORKSPACE_DIR` | _(unset)_ | Absolute path to the only directory files may be read from, or saved to in web mode |
| `STATE_DIR` | `~/.worksection-mcp` | Where tokens, the web session, certificates, cache and offloaded responses are stored |
| `REQUEST_TIMEOUT_SECONDS` | `30` | HTTP request timeout |
| `MAX_RETRIES` | `3` | Retry attempts for retryable HTTP failures |
| `RATE_LIMIT_RPS` | `3` | Outbound request rate limit |
| `CACHE_ENABLED` | `true` | Enables the in-process response cache |
| `CACHE_TTL_SECONDS` | `60` | Cache entry lifetime |
| `OFFLOAD_THRESHOLD_BYTES` | `50000` | Responses larger than this are written to disk instead of returned inline |
| `LOG_LEVEL` | `INFO` | Standard Python logging level |

## Authentication — three modes

### Admin API key (recommended for a single user)

Find your admin API key in Worksection under account settings, then set:

```bash
AUTH_MODE=admin_key
WORKSECTION_ACCOUNT=your-account
WORKSECTION_API_KEY=your-key
```

There is no browser step at all in this mode. The server authenticates every request
directly with the key.

### OAuth2 (per-user)

Register an OAuth2 application in Worksection, then set:

```bash
AUTH_MODE=oauth
OAUTH_CLIENT_ID=your-client-id
OAUTH_CLIENT_SECRET=your-client-secret
FERNET_KEY=your-generated-key
```

Generate the Fernet key with:

```bash
uv run python -m worksection_mcp.auth.token_store
```

Then call the `worksection_login` tool from your MCP client to complete the one-time
login. A short-lived HTTPS listener starts on `127.0.0.1:18030` (configurable via
`OAUTH_REDIRECT_PORT`) to receive the OAuth2 redirect. Its certificate is self-signed,
so your browser will show a one-time warning before you can continue. Once
authenticated, tokens are stored Fernet-encrypted with `0600` permissions under
`~/.worksection-mcp/` (or `STATE_DIR`), and refreshed automatically as needed —
no further browser interaction is required.

**Two-factor authentication:** if your Worksection account has two-factor
authentication enabled, it affects only the one-time browser login step of OAuth2
mode — you complete the 2FA prompt in the browser exactly as you normally would.
Nothing in this server touches, stores or bypasses your second factor. For a fully
non-interactive setup, use admin API key mode, which needs no browser login at all.

**"Connected" in your MCP client is not the same as "logged in."** A client's
connection status (e.g. Claude Code's `/mcp` list) reflects whether the stdio
process started and speaks MCP — it says nothing about Worksection login,
which in OAuth mode is a separate, explicit step. Call the `auth_status` tool
(or just ask your assistant) to check whether you're actually logged in; if
not, it will report that and point you at `worksection_login`.

### Web sign-in (no API access needed)

Set only the account:

```bash
WORKSECTION_ACCOUNT=your-account
```

The first call opens a browser window. You can also open it yourself:

```bash
WORKSECTION_ACCOUNT=your-account \
  uvx --from git+https://github.com/atlantdak/worksection-mcp.git@v0.2.0 worksection-mcp login
```

The password and the second factor are typed into Worksection's own page. The server
keeps only the session cookies, readable by your user alone.

- **It stays signed in.** Worksection ends a session after 30 days without contact. The
  server makes contact when it starts and every 6 hours while it runs. A new sign-in is
  needed after 30 days without use, a password change, or "log out from all accounts".
- **It can do what you can do on the site**, with your rights and no more.
- **Changes are silent** unless `notify` is set, and are reported only after the task has
  been read again and shows them.
- **It is unofficial.** This mode sends the same requests as the Worksection site. If the
  site changes, the server stops with an error instead of guessing. Prefer the API if you
  have it.
- **Not available:** time tracking, reports, tags management, creating projects.

## Safety: destructive operations

`ALLOW_DESTRUCTIVE_OPERATIONS` defaults to `false`. While it is `false`, the
destructive tools — `delete_task`, `delete_comment`, `delete_costs` and, in web mode,
`remove_relation` — are not even
listed to the connected client; they simply don't exist as far as the client can see.
When it is set to `true`, they become available, and each additionally requires the
caller to pass `confirm: true` before it will run. This two-layer guard exists
specifically to protect against prompt-injection-driven data loss: a client has to be
deliberately configured to allow destructive actions, and every individual call has to
opt in explicitly.

## Safety: file access

No tool accepts an arbitrary filesystem path. `upload_file` takes either inline
base64 content or the name of a file inside the configured `FILE_WORKSPACE_DIR` —
any path outside that directory, including via traversal or symlinks, is rejected.
`download_file` returns attachment content inline as base64, capped at a maximum
size. In web mode it can also save the file, only into `FILE_WORKSPACE_DIR` and never over
an existing file.

## Large responses

Responses larger than `OFFLOAD_THRESHOLD_BYTES` are written to disk instead of
returned inline. The tool call instead gets back a summary containing a
`worksection://offload/...` resource URI. The full content can be read back in
bounded chunks with the `read_offloaded_response` tool, or fetched directly as an
MCP resource.

## Tools in web mode

Actions that exist in both modes have the same names; their parameters differ, because the
site needs only a task id.

| Tool | Description |
|---|---|
| `get_projects`, `get_tasks`, `get_task` | Read projects and tasks, with files, links, subtasks and comments. |
| `get_options` | Valid statuses, labels, people and priorities. |
| `create_task`, `create_subtask`, `update_task` | Title, description, status, priority, labels, dates, assignee. |
| `complete_task`, `reopen_task`, `move_task` | Close, reopen, or move a task to another project or parent. |
| `post_comment`, `update_comment` | Write and correct comments. |
| `set_subscribers`, `add_relation` | Subscribers and links between tasks. |
| `upload_file`, `download_file`, `list_workspace_files` | Files of a task. |
| `delete_task`, `delete_comment`, `remove_relation` (destructive) | Need `ALLOW_DESTRUCTIVE_OPERATIONS=true` and `confirm=true`. |
| `auth_status`, `worksection_login`, `worksection_logout`, `health_check`, `validate_configuration`, `read_offloaded_response` | The server itself. |

## Tools with API access

| Tool | Description |
|---|---|
| `activate_project` | Restore an archived project to active status. |
| `add_costs` | Log time (and optionally money) against a task. |
| `add_task_tags` | Add tags to a task, keeping the tags it already has. |
| `archive_project` | Close a project and move it to the archive. Reversible with activate_project. |
| `auth_status` | Report the active authentication mode and, in oauth mode, whether the server has stored login credentials. This reflects whether credentials are on file, not whether the access token happens to be fresh right now - an expired token is refreshed automatically as long as a refresh token is stored. Never returns token values. |
| `complete_task` | Mark a task as done, closing it in Worksection. |
| `create_project` | Create a project, optionally with a manager, description and dates. |
| `create_subtask` | Create a subtask under an existing task. |
| `create_task` | Create a task in a project, optionally assigned, dated and prioritised. |
| `delete_comment` (destructive) | Permanently delete a comment. Only available when ALLOW_DESTRUCTIVE_OPERATIONS=true, and requires confirm=true. |
| `delete_costs` (destructive) | Permanently delete a time entry. Only available when ALLOW_DESTRUCTIVE_OPERATIONS=true, and requires confirm=true. |
| `delete_task` (destructive) | Permanently delete a task. Only available when ALLOW_DESTRUCTIVE_OPERATIONS=true, and requires confirm=true. |
| `download_file` | Fetch one attachment and return it inline as base64. Refuses files larger than max_bytes instead of writing anywhere on disk. |
| `get_activity_log` | List recent account or project activity events over a date range. |
| `get_all_tasks` | List tasks across every project the account can see. Status and assignee filters are re-applied locally because the API's own filtering is unreliable for some combinations. |
| `get_comments` | List the comments on a task, oldest first. |
| `get_contacts` | List external contacts (clients) registered in the account. |
| `get_costs` | List logged time and cost entries, optionally scoped to a project or task, a date range, or one person. |
| `get_member` | Find one account member by email or id. |
| `get_member_groups` | List the member groups (teams) configured for the account. |
| `get_members` | List the people in the account with their ids, emails and roles. |
| `get_overdue_tasks` | List open tasks whose due date has passed, most overdue first. |
| `get_project` | Fetch a single project by id, including its status and dates. |
| `get_project_groups` | List the task groups (folders) configured inside a project. |
| `get_project_members` | List the people who have access to one project. |
| `get_project_stats` | Count a project's tasks by status and priority bucket. |
| `get_projects` | List projects visible to the authenticated account. |
| `get_running_timers` | List every timer currently running in the account. |
| `get_subtasks` | List the subtasks of a task. |
| `get_tags` | List the tag groups and tags configured for the account. |
| `get_task` | Fetch one task, optionally with its description text, files and subtasks. |
| `get_task_files` | List the files attached to a task, with their ids, names and sizes. |
| `get_task_tags` | List the tag names currently applied to a task. |
| `get_tasks` | List tasks inside one project, with local status and assignee filtering. |
| `get_tasks_by_priority` | Group tasks into high, normal and low priority buckets. |
| `get_tasks_by_status` | Group tasks by status, with counts and the tasks in each group. |
| `get_team_workload` | Group open and completed tasks by assignee across the account or one project. |
| `get_time_report` | Summarise logged time and money for an account, project or task over a date range, totalled per person. |
| `health_check` | Verify that the configured credentials can reach the Worksection API. Returns a status report instead of raising when the call fails. |
| `list_workspace_files` | List the files available in the configured workspace directory. Returns an empty list when FILE_WORKSPACE_DIR is not set. |
| `post_comment` | Add a comment to a task. |
| `read_offloaded_response` | Read one bounded chunk of a response that was too large to return inline. Use the resource_uri and total_chunks from the offload summary. |
| `reopen_task` | Reopen a previously completed task. |
| `search_tasks` | Search tasks by text, status, assignee, priority and due date, across the account or inside one project. Filtering is applied locally for reliability. |
| `set_task_tags` | Replace every tag on a task with the given list. |
| `start_timer` | Start a running timer on a task. |
| `stop_timer` | Stop the running timer on a task and store the elapsed time. |
| `update_comment` | Replace the text of an existing comment. |
| `update_costs` | Change the hours, comment, date or amount of an existing time entry. |
| `update_project` | Change a project's title, description, manager or dates. |
| `update_subtask` | Change the title, description, assignee, due date or priority of a subtask. |
| `update_task` | Change the title, description, assignee, dates or priority of a task. |
| `upload_file` | Attach a file to a task. Provide the content inline as base64, or name a file inside the configured workspace directory. Arbitrary filesystem paths are rejected. |
| `validate_configuration` | Report the server's effective configuration and the result of every local startup check. Contacts no external service and never returns secret values. |
| `worksection_login` | Start the OAuth2 browser login. Opens the authorization page, waits for the loopback redirect, and stores the resulting tokens encrypted on disk. Has nothing to do in admin_key mode and reports that instead of failing. |
| `worksection_logout` | Delete the stored OAuth tokens from disk. Only local credentials are removed; nothing in Worksection itself is affected. |

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run mypy
uv run python scripts/import_sweep.py
uv run python scripts/preflight.py
```

## API limitations

Known quirks and undocumented behaviour of the upstream Worksection API, and how
each was verified, are tracked in [`docs/API-LIMITATIONS.md`](docs/API-LIMITATIONS.md).

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for the setup, the checks and the rules the code
keeps. Changes between versions are in [`CHANGELOG.md`](CHANGELOG.md).

## Security

See [`SECURITY.md`](SECURITY.md) for the project's security posture and how to
report a vulnerability.

## Acknowledgments

This project's design was informed by ideas from a few existing community
Worksection MCP servers, including
[novgorodskii/worksection-mcp-server](https://github.com/novgorodskii/worksection-mcp-server),
[PavloPopravkin/worksection-mcp](https://github.com/PavloPopravkin/worksection-mcp), and
[pbv7/worksection-mcp](https://github.com/pbv7/worksection-mcp). Thanks to their authors
for publishing their work. This codebase is an independent, from-scratch
implementation, not a fork of any of them.

## Licence

[MIT](LICENSE)
