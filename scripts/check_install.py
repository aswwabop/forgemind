"""Check an installed distribution with python -I scripts/check_install.py."""

import argparse
import json
import os
import subprocess
import sysconfig
import tempfile
from contextlib import closing
from importlib.metadata import distribution
from pathlib import Path

import forgemind
from forgemind.readmodel import ReadService
from forgemind.storage import SqliteTaskRepository


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", help="require this exact v-prefixed release tag")
    args = parser.parse_args()

    package = distribution("forgemind")
    if args.tag is not None and args.tag != f"v{package.version}":
        parser.error(f"expected tag v{package.version}")
    if package.version != forgemind.__version__ or package.requires:
        raise SystemExit("Inconsistent version or unexpected runtime dependency")
    if not any(p.name == "LICENSE" for p in package.files or ()):
        raise SystemExit("Missing license file")

    # Exercise the generated entry point, even when the checkout is on PYTHONPATH.
    name = "forgemind.exe" if os.name == "nt" else "forgemind"
    command = Path(sysconfig.get_path("scripts")) / name
    with tempfile.TemporaryDirectory() as directory:
        def run(*args: str) -> str:
            return subprocess.check_output(
                [command, *args], cwd=directory, text=True, timeout=15,
                env={**os.environ, "PYTHONPATH": "", "PYTHONNOUSERSITE": "1"},
            )

        if run("--version").strip() != f"forgemind {package.version}":
            raise SystemExit("CLI version differs from distribution metadata")
        run("--help")
        run("serve", "--help")
        task = json.loads(run("--db", ":memory:", "design a cache layer"))
        if (task["status"], task["expert"]) != ("completed", "architect"):
            raise SystemExit("Unexpected offline demo result")
        if any(Path(directory).iterdir()):
            raise SystemExit("In-memory demo wrote files")

        # Compose seeds a file with one process and reopens it for inspection.
        database = Path(directory) / "demo.db"
        saved = json.loads(run("--db", str(database), "design a cache layer"))
        with closing(SqliteTaskRepository(database, read_only=True)) as repo:
            reads = ReadService(repo)
            if reads.get_task(saved["id"]).status != "completed":
                raise SystemExit("Cannot read the completed demo")
            if not reads.get_events(saved["id"]).events:
                raise SystemExit("Missing demo history")
    print(f"Verified forgemind {package.version}, offline demo and saved history")


if __name__ == "__main__":
    main()
