#!/usr/bin/env python3
"""Skill entry point: delegate to the installed forgemind package.

Kept tiny and dependency-free so the skill bundle stays self-describing;
the real CLI lives in the forgemind package (stdlib only, Python 3.10+).
"""

import sys


def main(argv: list[str] | None = None) -> int:
    try:
        from forgemind.cli import main as cli_main
    except ImportError:
        print(
            "forgemind is not installed. Install it first:\n"
            "  pip install forgemind  (from its source repository)",
            file=sys.stderr,
        )
        return 2
    return cli_main(list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
