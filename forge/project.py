"""Glue for the app, CLI and MCP: build a Scenario from any input, check it, and package scripts for every tool."""
from __future__ import annotations

import io
import json
import os
import zipfile

from engine.jmx_lint import lint
from engine.model import load_any
from engine.pipeline import Options, generate
from forge.exporters import TOOLS, export
from forge.llm import mark_llm_requests
from forge.scenario import Scenario, read_jmx, slug, write_csv, write_jmx

APP_NAME = "PerfForge"
TAGLINE = "Any recording, spec or requirement in. Working load-test scripts and stakeholder-ready reports out."


def from_recordings(name1: str, data1: bytes, name2: str | None, data2: bytes | None, opts: Options):
    """HAR / mitmproxy recordings -> (Scenario, engine result). The engine does correlation + parameterisation."""
    r1 = load_any(name1, data1)
    r1.source = name1
    r2 = None
    if name2 and data2:
        r2 = load_any(name2, data2)
        r2.source = name2
    res = generate(r1, r2, opts)
    sc = read_jmx(res.jmx, res.csv, app=opts.app_name, csv_file=res.file_names()[1])
    sc.prefix = "WEB" if opts.kind == "web" else "MOB"
    n = mark_llm_requests(sc)
    if n:
        sc.notes.append(f"{n} AI / LLM call(s) found - the scripts measure TTFT, TPOT and tokens for them.")
    return sc, res


def from_jmx(jmx_text: str, csv_text: str = "", app: str = ""):
    sc = read_jmx(jmx_text, csv_text, app=app)
    mark_llm_requests(sc)
    sc.notes.append("Converted from an existing JMeter script. Hand-made plans are read best effort: Beanshell / JSR223 "
                    "logic, If/While conditions and non-HTTP samplers are not converted.")
    return sc


def check(sc: Scenario) -> dict:
    jmx = write_jmx(sc)
    return lint(jmx).as_dict()


def how_to_run(sc: Scenario, tools) -> str:
    base = f"{sc.prefix}_{slug(sc.app)}"
    host_flags = " ".join(f"-J{v}=<host>" for v in sc.hosts)
    L = [f"# {APP_NAME} - {sc.app}: how to run", "",
         "Keep each script next to its data file. Smoke-test first (1 user x 2 iterations, no waits), then load.", ""]
    work = (f"users={sc.users} rampup={sc.rampup_s}s " + (f"duration={sc.duration_s}s " if sc.duration_s else f"loops={sc.loops} ")
            + (f"pacing={sc.pacing_ms} ms " if sc.pacing_ms else "") + (f"target={sc.target_ipm:g} iterations/min" if sc.target_ipm else ""))
    L.append(f"Workload in the scripts: {work}")
    L.append("")
    if "jmeter" in tools:
        L += ["## JMeter", "```",
              f"jmeter -n -t {base}.jmx -l smoke.jtl -Jusers=1 -Jloops=2 -Jduration=0 -Jthink_ms=0 -Jpacing_ms=0",
              f"jmeter -n -t {base}.jmx -l results.jtl -e -o html_report" + (" -Jsample_variables=llm_tokens,llm_ttft_ms,llm_tpot_ms,llm_tokens_per_s" if any(r.llm for _, r in sc.requests()) else ""),
              "```", f"Point at another environment: {host_flags}", "Upload results.jtl to PerfForge > Results & reports.", ""]
    if "k6" in tools:
        L += ["## k6", "```", f"k6 run -e loops=2 -e think_ms=0 -e pacing_ms=0 {base}_k6.js",
              f"k6 run -e users={sc.users} -e duration={sc.duration_s or 600} -e rampup={sc.rampup_s} --out json=results.json {base}_k6.js", "```",
              "Upload results.json to PerfForge > Results & reports.", ""]
    if "locust" in tools:
        L += ["## Locust", "```", f"loops=2 think_ms=0 pacing_ms=0 locust -f {base}_locust.py --headless -u 1 -r 1 -t 2m --csv smoke",
              f"locust -f {base}_locust.py --headless -u {sc.users} -r {max(1, sc.users // max(1, sc.rampup_s or 1))} -t {sc.duration_s or 600}s --csv results --html report.html",
              "```", "(Windows: set loops=2 & set think_ms=0 before the command.) Upload results_stats.csv and results_stats_history.csv to PerfForge.", ""]
    if "gatling" in tools:
        L += ["## Gatling", "Copy the .java file to src/test/java and the CSV to src/test/resources of a Gatling project, then:",
              "```", "mvn gatling:test -Dusers=1 -Dloops=2 -Dthink_ms=0", "```",
              "Note: the Gatling export is generated but not executed by PerfForge's own tests.", ""]
    if sc.notes:
        L += ["## Notes"] + [f"- {n}" for n in sc.notes]
    return "\n".join(L) + "\n"


def bundle(sc: Scenario, tools, extra: dict | None = None) -> bytes:
    """Zip with a script per tool, the data file, the scenario as JSON, HOW_TO_RUN.md and the checkpoint result."""
    buf = io.BytesIO()
    folder = f"{sc.prefix}_{slug(sc.app)}"
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        written = set()
        for tool in tools:
            for name, text in export(sc, tool).items():
                if name not in written:
                    z.writestr(f"{folder}/{name}", text)
                    written.add(name)
        z.writestr(f"{folder}/HOW_TO_RUN.md", how_to_run(sc, tools))
        z.writestr(f"{folder}/scenario.perfforge.json", json.dumps(sc.to_dict(), indent=2))
        z.writestr(f"{folder}/jmx_checkpoint.json", json.dumps(check(sc), indent=2))
        for name, data in (extra or {}).items():
            z.writestr(f"{folder}/{name}", data)
    return buf.getvalue()


def is_local() -> bool:
    return os.environ.get("PERFFORGE_LOCAL") == "1"
