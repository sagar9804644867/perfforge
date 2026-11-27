#!/usr/bin/env bash
# PerfForge - one-time setup on macOS / Linux:  ./install.sh
set -e
cd "$(dirname "$0")"
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)'; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10+ is needed. macOS: brew install python@3.12   Ubuntu/Debian: sudo apt install python3 python3-venv"; exit 1
fi
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/python -m pip install --upgrade pip -q
.venv/bin/python -m pip install -r requirements-local.txt -q
.venv/bin/python -m playwright install chromium >/dev/null 2>&1 && echo "Web recorder browser ready." || echo "(Web recorder browser skipped - HAR upload still works.)"
command -v k6 >/dev/null || { command -v brew >/dev/null && brew install k6 >/dev/null 2>&1 && echo "k6 installed."; } || true
echo "Done. Start PerfForge with ./run.sh"
