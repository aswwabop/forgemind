"""Run a single offline task from a source checkout."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from forgemind.bootstrap import build_controller


def main() -> None:
    controller = build_controller()
    try:
        task = controller.run(controller.submit("implement a rate limiter").id)
        print(task.status.value, task.expert_id)
        print(task.summary)
    finally:
        controller.repo.close()


if __name__ == "__main__":
    main()
