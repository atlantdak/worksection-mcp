"""Console entry point: ``worksection-mcp`` or ``python -m worksection_mcp``.

Without arguments it serves MCP. ``worksection-mcp login`` opens the sign-in window of web mode.
"""

from __future__ import annotations

import sys

from worksection_mcp.config import load_settings
from worksection_mcp.errors import ConfigurationError
from worksection_mcp.server import serve
from worksection_mcp.web.login import run_login


def main() -> int:
    try:
        if sys.argv[1:] == ["login"]:
            return run_login(load_settings(auth_mode="web"))
        serve()
    except ConfigurationError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised only via `python -m`, not import
    sys.exit(main())
