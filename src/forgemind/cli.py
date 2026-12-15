import argparse
import json
import sys

from . import __version__
from .bootstrap import build_controller
from .core.models import TaskStatus
from .gateway import OpenAICompatGateway


def _serve(argv: list[str]) -> int:
    import sqlite3
    from contextlib import closing

    from .readmodel import ReadService
    from .service import DEFAULT_PORT, TOKEN_ENV, ConsoleServer
    from .storage import SqliteTaskRepository

    parser = argparse.ArgumentParser(prog="forgemind serve", allow_abbrev=False,
                                     description="Open a read-only console on 127.0.0.1.")
    parser.add_argument("--db", default="forgemind.db", help="existing ForgeMind v1 database")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="local port (0 selects a free port)")
    parser.add_argument("--token-env", default=TOKEN_ENV,
                        help="operator token environment variable name (default: %(default)s)")
    args = parser.parse_args(argv)
    try:
        with closing(SqliteTaskRepository(args.db, read_only=True)) as repo:
            with ConsoleServer(ReadService(repo), port=args.port, token_env=args.token_env) as server:
                print(f"ForgeMind console at {server.origin}/", flush=True)
                server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, sqlite3.Error, ValueError):
        parser.error("cannot serve, check the v1 database, operator token environment and port")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Serve the local console or run one task and print its snapshot."""
    if argv is None:
        argv = sys.argv[1:]
    if argv[:1] == ["serve"]:
        return _serve(argv[1:])
    parser = argparse.ArgumentParser(prog="forgemind", epilog="Local console: forgemind serve --help")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("prompt", nargs="+")
    parser.add_argument("--db", default="forgemind.db")
    parser.add_argument(
        "--live", action="store_true", help="use OpenAI-compatible gateway from env"
    )
    args = parser.parse_args(argv)
    controller = build_controller(
        args.db, gateway=OpenAICompatGateway() if args.live else None
    )
    try:
        try:
            submitted = controller.submit(" ".join(args.prompt))
        except ValueError:
            parser.error("provide a nonblank UTF-8 prompt of at most 262144 bytes")
        task = controller.run(submitted.id)
    finally:
        controller.repo.close()
    print(
        json.dumps(
            {
                "id": task.id,
                "status": task.status.value,
                "expert": task.expert_id,
                "result": task.result,
                "summary": task.summary,
                "tokens": task.usage.total,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if task.status is TaskStatus.COMPLETED else 1


if __name__ == "__main__":
    raise SystemExit(main())
