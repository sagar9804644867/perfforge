"""Scenario -> script for each load tool."""
from __future__ import annotations

import re

from forge.scenario import Scenario, slug, write_csv, write_jmx

TOOLS = {
    "jmeter": {"label": "Apache JMeter (.jmx)", "ext": ".jmx", "tested": "replayed by the built-in validator + 10-point JMX checkpoint"},
    "k6": {"label": "Grafana k6 (.js)", "ext": ".js", "tested": "run with real k6 against the test apps"},
    "locust": {"label": "Locust (.py)", "ext": ".py", "tested": "run with real Locust against the test apps"},
    "gatling": {"label": "Gatling (Java DSL)", "ext": ".java", "tested": "generated only - not executed in our tests (needs a Gatling project)"},
}


def ident(s, n=48):
    x = re.sub(r"[^A-Za-z0-9_]", "_", str(s))
    x = re.sub(r"_+", "_", x).strip("_") or "x"
    return ("t_" + x if x[0].isdigit() else x)[:n]


def export(sc: Scenario, tool: str) -> dict:
    """Returns {filename: text} for one tool (script + data file)."""
    base = f"{sc.prefix}_{slug(sc.app)}"
    files = {}
    if tool == "jmeter":
        files[base + ".jmx"] = write_jmx(sc)
    elif tool == "k6":
        from .k6 import to_k6
        files[base + "_k6.js"] = to_k6(sc)
    elif tool == "locust":
        from .locust import to_locust
        files[base + "_locust.py"] = to_locust(sc)
    elif tool == "gatling":
        from .gatling import to_gatling
        name, text = to_gatling(sc)
        files[name + ".java"] = text
    else:
        raise ValueError(f"unknown tool {tool}")
    csv_text = write_csv(sc)
    if csv_text:
        files[sc.csv_file] = csv_text
    return files
