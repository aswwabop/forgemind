"""Desktop launcher: local login + PWA console in one double-click.

Starts the read-only console on a fixed loopback port, creates the local
database on first run, and opens the browser only after this process has
bound the port (a port conflict exits without opening someone else's
service). The operator token is the local login: taken from the
environment when set, otherwise generated for this session and printed
once in this terminal for the operator to paste into the panel. It is
never put in a URL, file, or browser storage.

Provider API keys stay in the environment (or an OS keychain helper that
injects them); see forgemind.agents and docs/app-design.md.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import webbrowser
from contextlib import closing
from pathlib import Path


def default_db() -> Path:
    return Path.home() / ".forgemind" / "forgemind.db"


def main(argv: list[str] | None = None, *, opener=webbrowser.open) -> int:
    from .readmodel import ReadService
    from .service import DEFAULT_PORT, TOKEN_ENV, ConsoleServer
    from .storage import SqliteTaskRepository

    parser = argparse.ArgumentParser(
        prog="forgemind desktop", allow_abbrev=False,
        description="Launch the ForgeMind desktop app (local PWA console).")
    parser.add_argument("--db", default=str(default_db()),
                        help="local database (created on first run)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help="fixed loopback port; keeps the PWA origin stable")
    parser.add_argument("--token-env", default=TOKEN_ENV,
                        help="operator token environment variable name")
    parser.add_argument("--no-browser", action="store_true",
                        help="do not open a browser window")
    args = parser.parse_args(argv)

    generated = False
    if not os.environ.get(args.token_env):
        os.environ[args.token_env] = secrets.token_urlsafe(24)
        generated = True

    db = Path(args.db)
    try:
        db.parent.mkdir(parents=True, exist_ok=True)
        if not db.exists() or db.stat().st_size == 0:
            with closing(SqliteTaskRepository(str(db))):
                pass  # first run: create + migrate the local database
        with closing(SqliteTaskRepository(str(db), read_only=True)) as repo:
            with ConsoleServer(ReadService(repo), port=args.port,
                               token_env=args.token_env,
                               db_path=str(db)) as server:
                print(f"ForgeMind desktop at {server.origin}/", flush=True)
                print(f"Local database: {db}", flush=True)
                if generated:
                    print("Local login token for this session "
                          f"(paste into the panel): {os.environ[args.token_env]}",
                          flush=True)
                print("Install as an app from the browser menu if offered; "
                      "Ctrl+C stops the service.", flush=True)
                if not args.no_browser:
                    opener(server.origin + "/")
                server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError) as exc:
        print(f"cannot start ForgeMind desktop: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
