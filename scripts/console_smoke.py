#!/usr/bin/env python3
"""Real-browser smoke for the local console (headless Chrome).

Starts the console server on a loopback port with a throwaway database,
loads it in headless Chrome, and checks the rendered DOM: title, lookup
form, token field, and that console.js executed without leaving the page
blank. Optionally saves a screenshot for eyeball verification.

Usage: python3 scripts/console_smoke.py [--chrome PATH] [--screenshot PATH]
Exit code 0 = pass, 1 = fail, 2 = Chrome not found.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def find_chrome(explicit: str | None) -> str | None:
    candidates = [explicit, os.environ.get("CHROME_BIN"),
                  "/opt/meta-chromium/chrome",
                  shutil.which("chromium"), shutil.which("chromium-browser"),
                  shutil.which("google-chrome"), shutil.which("chrome")]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", default=None)
    parser.add_argument("--screenshot", default=None)
    args = parser.parse_args()
    chrome = find_chrome(args.chrome)
    if not chrome:
        print("FAIL: no Chrome/Chromium binary found", file=sys.stderr)
        return 2

    os.environ.setdefault("FORGEMIND_OPERATOR_TOKEN", "smoke-token")
    from forgemind.readmodel import ReadService
    from forgemind.service import ConsoleServer
    from forgemind.storage import SqliteTaskRepository

    with tempfile.TemporaryDirectory() as tmp:
        db = str(Path(tmp) / "smoke.db")
        repo = SqliteTaskRepository(db)
        try:
            with ConsoleServer(ReadService(repo), port=0) as server:
                thread = threading.Thread(target=server.serve_forever,
                                          daemon=True)
                thread.start()
                url = server.origin + "/"
                cmd = [chrome, "--headless=new", "--no-sandbox",
                       "--disable-gpu", "--virtual-time-budget=5000",
                       "--dump-dom", url]
                proc = subprocess.run(cmd, capture_output=True, text=True,
                                      timeout=60)
                dom = proc.stdout
                if not dom.strip() and proc.stderr.strip():
                    print("chrome stderr: "
                          + proc.stderr.strip().splitlines()[-1],
                          file=sys.stderr)
                checks = {
                    "title": "ForgeMind" in dom and "Local console" in dom,
                    "lookup form": 'id="lookup"' in dom,
                    "token field": 'id="token"' in dom,
                    "js ran (message set)": "token stays in this tab" in dom,
                }
                if args.screenshot:
                    shot = [chrome, "--headless=new", "--no-sandbox",
                            "--disable-gpu", "--virtual-time-budget=5000",
                            "--window-size=1100,800",
                            f"--screenshot={args.screenshot}", url]
                    subprocess.run(shot, capture_output=True, text=True,
                                   timeout=60)
                    checks["screenshot written"] = (
                        Path(args.screenshot).exists()
                        and Path(args.screenshot).stat().st_size > 0)
        finally:
            repo.close()

    failed = [name for name, ok in checks.items() if not ok]
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
