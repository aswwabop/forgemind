#!/bin/sh
# ForgeMind desktop launcher (macOS/Linux). Point a desktop shortcut here.
# Requires Python 3.10+ with ForgeMind installed, or run from a checkout.
set -eu
cd "$(dirname "$0")/.."
if [ -d src/forgemind ]; then
  PYTHONPATH="src${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m forgemind desktop "$@"
fi
exec python3 -m forgemind desktop "$@"
