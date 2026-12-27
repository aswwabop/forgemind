"""Milestone 1 acceptance: SIGKILL a running graph, resume by graph_id.

A real child process runs A -> B -> C. B blocks mid-execution after A has
completed and persisted; the parent SIGKILLs the child, then a fresh child
resumes the same graph_id against the same SQLite file. The completed node
A must not re-run (append-only execution counts), B must finish on its
bounded retry, and C must run. This proves committed-completed nodes are
not re-run; it does not claim exactly-once external side effects.
"""

import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

CHILD = r"""
import os
import sys
import time

from forgemind.bootstrap import build_controller
from forgemind.gateway import MockGateway
from forgemind.scheduler import Scheduler

mode, db_path, count_path, ready_path = sys.argv[1:5]
PROMPTS = {"a": "node-alpha", "b": "node-beta", "c": "node-gamma"}


class CountingGateway(MockGateway):
    def generate(self, request):
        system = request.system.lower()
        if "reviewer expert" not in system and "summar" not in system:
            for name, prompt in PROMPTS.items():
                if request.prompt == prompt:
                    with open(count_path, "a", encoding="utf-8") as handle:
                        handle.write(name + "\n")
                        handle.flush()
                        os.fsync(handle.fileno())
                    if mode == "start" and name == "b":
                        with open(ready_path, "w", encoding="utf-8") as handle:
                            handle.write("ready")
                            handle.flush()
                            os.fsync(handle.fileno())
                        time.sleep(120)
        return super().generate(request)


muse = build_controller(db_path, CountingGateway(), max_attempts=3)
scheduler = Scheduler(muse, max_workers=1)
if mode == "start":
    scheduler.submit("resume-e2e", PROMPTS, {"b": ["a"], "c": ["b"]})
tasks = scheduler.run("resume-e2e")
print(",".join(f"{name}={tasks[name].status.value}" for name in sorted(tasks)))
muse.repo.close()
"""


@unittest.skipUnless(hasattr(signal, "SIGKILL"), "SIGKILL is not available")
class KillResumeEndToEndTests(unittest.TestCase):
    def test_sigkill_mid_graph_resumes_without_rerunning_completed(self):
        src = Path(__file__).resolve().parents[1] / "src"
        env = dict(os.environ, PYTHONPATH=str(src))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "graph.sqlite"
            count_path = root / "counts.txt"
            ready_path = root / "ready.txt"
            child_path = root / "child.py"
            child_path.write_text(CHILD, encoding="utf-8")
            args = [sys.executable, str(child_path)]

            starter = subprocess.Popen(
                [*args, "start", str(db_path), str(count_path), str(ready_path)],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                deadline = time.monotonic() + 60
                while not ready_path.exists():
                    if starter.poll() is not None:
                        out, err = starter.communicate()
                        self.fail(f"starter exited early rc={starter.returncode}\n{out}\n{err}")
                    if time.monotonic() > deadline:
                        self.fail("starter never reached the blocking node")
                    time.sleep(0.05)
                # A is committed-completed and B is running before the kill.
                with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
                    statuses = dict(conn.execute(
                        "SELECT graph_nodes.name, tasks.status FROM graph_nodes "
                        "JOIN tasks ON tasks.id = graph_nodes.task_id "
                        "WHERE graph_nodes.graph_id = 'resume-e2e'"
                    ))
                self.assertEqual(statuses["a"], "completed")
                self.assertEqual(statuses["b"], "running")
                starter.send_signal(signal.SIGKILL)
                starter.communicate(timeout=30)
            finally:
                if starter.poll() is None:
                    starter.kill()
                    starter.communicate(timeout=30)

            resumed = subprocess.run(
                [*args, "resume", str(db_path), str(count_path), str(ready_path)],
                env=env, capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
            self.assertIn("a=completed,b=completed,c=completed", resumed.stdout)
            counts = count_path.read_text(encoding="utf-8").split()
            # A ran exactly once across both processes; B entered once before
            # the kill and once on resume; C ran once, after resume.
            self.assertEqual(counts.count("a"), 1, counts)
            self.assertEqual(counts.count("b"), 2, counts)
            self.assertEqual(counts.count("c"), 1, counts)


if __name__ == "__main__":
    unittest.main()
