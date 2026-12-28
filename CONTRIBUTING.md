# Contributing

Bug reports and pull requests are welcome. For anything larger than a fix, open an issue
first so we can agree on the approach.

## Never share

Do not put any of this into an issue, a pull request or a test: API keys, OAuth tokens,
`session.json`, the `login-profile` folder, cookies, `mda` signatures, or real names, tasks
and addresses from a Worksection account. Report vulnerabilities privately, see
[SECURITY.md](SECURITY.md).

## Setup and checks

```bash
git clone https://github.com/atlantdak/worksection-mcp.git
cd worksection-mcp
uv sync
```

CI runs these, and all must pass:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run python scripts/import_sweep.py
uv run pytest --cov --cov-fail-under=85
```

Tests never contact Worksection. API tests replay scripted responses, and web-mode tests use
the stand-in site in `tests/web/fake.py`.

## Where things are

| Path | What |
|---|---|
| `src/worksection_mcp/tools/` | Tool definitions. `web_tools.py` holds those of web mode |
| `src/worksection_mcp/http/`, `auth/` | API client and its credentials |
| `src/worksection_mcp/web/` | Web mode: sign-in, session, reading the site, operations |
| `docs/API-LIMITATIONS.md` | What is known about the API, and how it was verified |

## Rules the code keeps

- A tool that deletes or detaches something is registered with `destructive=True` and requires
  `confirm=true`. `tests/test_security_invariants.py` enforces this.
- No tool takes a filesystem path. Files go through `FILE_WORKSPACE_DIR`.
- In web mode, every change is read back before it is reported, a request without a valid
  signature is never sent, and a failed change is never retried automatically.
- When the site answers with something unexpected, raise `ProtocolChanged`. Do not guess.

## Especially useful

The API modes have not been tested on a live account by the maintainer. If you have API
access, confirming or correcting an entry in `docs/API-LIMITATIONS.md` helps a lot.
