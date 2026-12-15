import argparse
import json

from .bootstrap import build_controller
from .core.models import TaskStatus
from .gateway import OpenAICompatGateway


def main(argv: list[str] | None = None) -> int:
    """Run one task and emit its final snapshot as JSON."""
    parser = argparse.ArgumentParser(prog="forgemind")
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
