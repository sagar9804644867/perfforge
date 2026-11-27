#!/usr/bin/env bash
# PerfForge - start on this computer (data never leaves it). Ctrl+C to stop.
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || { echo "First run ./install.sh"; exit 1; }
export PERFFORGE_LOCAL=1
exec .venv/bin/python -m streamlit run streamlit_app.py --server.address 127.0.0.1 --server.port 8501 --browser.gatherUsageStats false
