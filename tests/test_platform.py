"""PerfForge platform tests - every capability, end to end, against the strict test apps.

    python tests/test_platform.py            # everything that the machine has tools for
Needs: Python deps; optional k6 on PATH (or K6=/path/to/k6), Locust, Groovy (GROOVY_CP=/path/groovy/lib/*), Java.
Steps whose tool is missing are reported as SKIP, never as PASS.
"""
from __future__ import annotations

import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import apps  # noqa: E402
from apps import check  # noqa: E402
from engine.jmx_lint import lint  # noqa: E402
from engine.validator import PyReplay  # noqa: E402
from forge import ai as AI  # noqa: E402
from forge import apm as APM  # noqa: E402
from forge import dsl, reports  # noqa: E402
from forge.exporters import export  # noqa: E402
from forge.intake import from_openapi, from_postman  # noqa: E402
from forge.llm import llm_endpoint_scenario, mark_llm_requests  # noqa: E402
from forge.project import bundle, from_jmx  # noqa: E402
from forge.results import compare, load_results, sla_check  # noqa: E402
from forge.scenario import read_jmx, write_csv, write_jmx  # noqa: E402
from forge.workload import build_model, match_logs, match_nfr, read_logs, read_nfr  # noqa: E402

apps.APPS.update({"SAPFiori": ("mock_sap_fiori", ("sapfiori_s4user1.har", "sapfiori_s4user2.har"), "web"),
                  "AIChat": ("mock_ai_app", ("aichat_asha.har", "aichat_ravi.har"), "web")})
S = os.path.join(apps.ROOT, "samples")
K6 = os.environ.get("K6") or shutil.which("k6") or "/home/claude/tools/k6-v0.54.0-linux-amd64/k6"
K6 = K6 if os.path.exists(K6) else None
LOCUST = shutil.which("locust")
GROOVY_CP = os.environ.get("GROOVY_CP", "/home/claude/tools/groovy/lib/*")
HAS_GROOVY = shutil.which("java") and os.path.isdir(os.path.dirname(GROOVY_CP))


def skip(msg):
    print("  SKIP  " + msg, flush=True)


def replay(sc, port, loops=2):
    apps.point_to(sc, port)
    jmx = write_jmx(sc)
    r = PyReplay(jmx, write_csv(sc), {"think_ms": "0", "pacing_ms": "0"}).run(loops)
    return jmx, r


def run_k6(sc, d, port):
    files = export(sc, "k6")
    for n, t in files.items():
        open(os.path.join(d, n), "w").write(t)
    js = [n for n in files if n.endswith(".js")][0]
    env = ["-e", "loops=2", "-e", "think_ms=0", "-e", "pacing_ms=0"]
    p = subprocess.run([K6, "run", "--quiet", *env, "--out", "json=res.json", js], cwd=d, capture_output=True, text=True, timeout=300)
    fails = passes = 0
    for line in open(os.path.join(d, "res.json")):
        o = json.loads(line)
        if o.get("type") == "Point" and o.get("metric") == "checks":
            if o["data"]["value"]:
                passes += 1
            else:
                fails += 1
    return p.returncode, passes, fails, p.stdout + p.stderr


def run_locust(sc, d):
    files = export(sc, "locust")
    for n, t in files.items():
        open(os.path.join(d, n), "w").write(t)
    py = [n for n in files if n.endswith(".py")][0]
    env = dict(os.environ, loops="2", think_ms="0", pacing_ms="0")
    p = subprocess.run([LOCUST, "-f", py, "--headless", "-u", "1", "-r", "1", "-t", "90s", "--csv", "out", "--only-summary"],
                       cwd=d, capture_output=True, text=True, timeout=200, env=env)
    rows = list(csv.DictReader(open(os.path.join(d, "out_stats.csv"))))
    agg = [r for r in rows if r["Name"] == "Aggregated"][0]
    return int(agg["Request Count"]), int(agg["Failure Count"]), rows, p.stdout + p.stderr


def section(t):
    print(f"\n=== {t}", flush=True)


def main():
    work = tempfile.mkdtemp(prefix="perfforge_")
    # ------------------------------------------------------------------ 1. recordings -> every tool, run for real
    section("Recordings -> JMeter / k6 / Locust / Gatling (5 apps incl. SAP Fiori and an AI chatbot)")
    for app in ("MobiBank", "ShopKart", "ShopWeb", "SAPFiori", "AIChat"):
        srv, port = apps.start(app)
        try:
            _, sc = apps.scenario_for(app)
            mark_llm_requests(sc)
            jmx, r = replay(sc, port)
            check(lint(jmx).ok, f"{app}: JMX checkpoint")
            check(r["passed"], f"{app}: JMeter plan replays ({len(r['results'])} requests)"
                  + ("" if r["passed"] else f" -> {[x['error'] for x in r['results'] if not x['ok']][:2]}"))
            sc2 = read_jmx(jmx, write_csv(sc), app=app, csv_file=sc.csv_file)
            check(write_jmx(sc2) == jmx, f"{app}: JMX -> scenario -> JMX is identical")
            if K6:
                d = os.path.join(work, "k6_" + app)
                os.makedirs(d)
                rc, ok, bad, out = run_k6(sc, d, port)
                check(rc == 0 and ok > 0 and bad == 0, f"{app}: k6 export runs, {ok} checks passed, {bad} failed")
            else:
                skip(f"{app}: k6 not installed")
            if LOCUST:
                d = os.path.join(work, "loc_" + app)
                os.makedirs(d)
                n, f, rows, out = run_locust(sc, d)
                check(n > 0 and f == 0, f"{app}: Locust export runs, {n} requests, {f} failures")
                if app == "AIChat":
                    ttft = [x for x in rows if x["Name"].startswith("TTFT |")]
                    check(bool(ttft) and 100 <= float(ttft[0]["Average Response Time"]) <= 400,
                          f"AIChat: Locust measures TTFT from the stream ({ttft[0]['Average Response Time'] if ttft else '-'} ms, server sends first token at 150 ms)")
            else:
                skip(f"{app}: locust not installed")
            g = export(sc, "gatling")
            check(any(n.endswith(".java") and "setUp(" in t for n, t in g.items()), f"{app}: Gatling Java generated (not executed here)")
        finally:
            srv.shutdown()

    # ------------------------------------------------------------------ 2. SAP specifics
    section("SAP Fiori: CSRF fetch, OData key segments, $batch")
    srv, port = apps.start("SAPFiori")
    try:
        _, sc = apps.scenario_for("SAPFiori")
        names = {x.var for _, r in sc.requests() for x in r.extractors}
        heads = [x for _, r in sc.requests() for x in r.extractors if x.where == "headers"]
        check(any("csrf" in n.lower() for n in names) or any("csrf" in x.expr.lower() for x in heads), "x-csrf-token correlated from the response header")
        po = [r.path for _, r in sc.requests() if "PurchaseOrderSet(" in r.path]
        check(bool(po) and all("${" in p and "4500" not in p for p in po), f"PO number in the OData key path is correlated: {po[:1]}")
        import mock_sap_fiori
        mock_sap_fiori.S["seq"][0] = 4500009000
        _, r = replay(sc, port)
        check(r["passed"], "replay passes with PO numbers the recording never saw")
    finally:
        srv.shutdown()

    # ------------------------------------------------------------------ 3. AI app metrics
    section("AI applications: TTFT / TPOT / tokens without an APM")
    srv, port = apps.start("AIChat")
    try:
        _, sc = apps.scenario_for("AIChat")
        n = mark_llm_requests(sc)
        llm = [r for _, r in sc.requests() if r.llm]
        check(len(llm) == 1, f"exactly the streaming chat call is marked as an LLM call ({len(llm)}); RAG search is not")
        jmx, r = replay(sc, port)
        m = [x["llm"] for x in r["results"] if x.get("llm")]
        check(bool(m) and m[0]["tokens"] == 24 and 120 <= m[0]["ttft_ms"] <= 400 and 10 <= m[0]["tpot_ms"] <= 40,
              f"replay measures tokens={m[0]['tokens'] if m else '-'}, TTFT={m[0]['ttft_ms'] if m else '-'} ms, TPOT={m[0]['tpot_ms'] if m else '-'} ms")
        check("forge:llm-sampler" in jmx and "latencyEnd" in jmx, "JMeter plan uses the streaming Groovy sampler (latency = first token)")
        if HAS_GROOVY:
            p = os.path.join(work, "ai.jmx")
            open(p, "w").write(jmx)
            g = subprocess.run(["java", "-cp", GROOVY_CP, "groovy.ui.GroovyMain", os.path.join(HERE, "groovy", "llm_check.groovy"),
                                p, "127.0.0.1", str(port)], capture_output=True, text=True, timeout=180)
            check(g.returncode == 0 and "FAIL" not in g.stdout, "the JMX's Groovy LLM scripts run in real Groovy: " + g.stdout.strip().splitlines()[-1][:120])
        else:
            skip("Groovy not installed")
        ep = llm_endpoint_scenario(f"http://127.0.0.1:{port}", "openai", "gpt-4o-mini", ["Hi", "What is your refund policy?"],
                                   "Authorization: Bearer test", True)
        check(lint(write_jmx(ep)).ok and next(iter(ep.requests()))[1].llm is not None, "one-minute LLM endpoint test builds a valid plan")
    finally:
        srv.shutdown()

    # ------------------------------------------------------------------ 4. no recording: OpenAPI, Postman, DSL, JMX convert
    section("Without a recording: OpenAPI, Postman, written steps, existing JMX")
    srv, port = apps.start("AIChat")
    try:
        for label, sc in (("OpenAPI", from_openapi(open(os.path.join(S, "specs", "aichat_openapi.yaml")).read(), app="AIChat")),
                          ("Postman", from_postman(open(os.path.join(S, "specs", "aichat_postman.json")).read(), app="AIChat"))):
            mark_llm_requests(sc)
            jmx, r = replay(sc, port)
            check(lint(jmx).ok and r["passed"], f"{label} -> working script ({len(r['results'])} requests)"
                  + ("" if r["passed"] else f" {[x['error'] for x in r['results'] if not x['ok']][:2]}"))
        text = (f"BASE http://127.0.0.1:{port}\nSTEP Login\nPOST /api/login {{\"username\":\"${{user}}\",\"password\":\"${{pass}}\"}}\n"
                "HEADER Content-Type: application/json\nEXTRACT token $.access_token\nEXPECT 200\nCONTAINS access_token\n"
                "STEP New chat\nPOST /api/conversations {\"model\":\"gpt-4o-mini\"}\nHEADER Content-Type: application/json\n"
                "HEADER Authorization: Bearer ${token}\nEXTRACT conv $.id\nDATA user, pass\nDATA asha, Asha@123\nDATA ravi, Ravi@123\n")
        sc, errs = dsl.parse(text, "AIChat")
        jmx, r = replay(sc, port)
        check(not errs and r["passed"], f"written steps -> working script {errs or ''}")
        # must-contain check: passes when present, fails when not
        sc.transactions[0].requests[0].must_contain = ["NOT-IN-THE-ANSWER"]
        _, r2 = replay(sc, port, loops=1)
        check(not r2["passed"] and "missing" in (r2["results"][0].get("error") or ""), "'must contain' check fails a 200 response without the text")
        locust_src = "".join(export(sc, "locust").values())
        k6_src = "".join(export(sc, "k6").values())
        check("must=" in locust_src and "o.must" in k6_src and "exists()" in "".join(export(sc, "gatling").values()),
              "'must contain' is exported to Locust, k6 and Gatling")
        sc.transactions[0].requests[0].must_contain = []
        conv = from_jmx(write_jmx(sc), write_csv(sc), "AIChat")
        check(len(conv.transactions) == 2 and lint(write_jmx(conv)).ok, "existing .jmx converts (scenario for the other tools)")
    finally:
        srv.shutdown()

    # ------------------------------------------------------------------ 5. workload model
    section("Workload model from NFR Excel + production logs")
    _, sc = apps.scenario_for("AIChat")
    nfr = read_nfr(open(os.path.join(S, "nfr", "aichat_nfr.xlsx"), "rb").read(), "aichat_nfr.xlsx")
    prof = read_logs(open(os.path.join(S, "nfr", "aichat_access.log")).read())
    mn, ml = match_nfr(sc, nfr["rows"]), match_logs(sc, prof)
    check(len(mn) == 3 and len(ml) >= 2, f"NFR rows and log endpoints match the transactions ({len(mn)} / {len(ml)})")
    targets = {k: {"tps": v["tps"], "sla_ms": v.get("sla_ms")} for k, v in mn.items()}
    new, model = build_model(sc, targets, duration_s=3600, rampup_s=600, headroom_pct=10)
    check(model["ok"] and model["users"] >= 1 and model["pacing_s"] > 0, f"closed model: {model.get('users')} users, pacing {model.get('pacing_s')} s")
    ask = [t for t in new.transactions if t.name.endswith("AskQuestion")][0]
    check(ask.repeat == 3, f"transaction mix: Ask Question runs 3x per iteration (5400 vs 1800 TPH) -> {ask.repeat}")
    jmx = write_jmx(new)
    check(lint(jmx).ok and "LoopController" in jmx and "${__P(duration," in jmx, "model is applied in the JMX (loop controller, steady-state duration)")
    _, om = build_model(sc, targets, open_model=True)
    check(om["ok"] and "ConstantThroughputTimer" in write_jmx(_), "open model adds a target-throughput timer")

    # ------------------------------------------------------------------ 6. AI mode with a stand-in provider
    section("AI mode (stand-in provider: plumbing, masking, validation - not model quality)")
    import mock_llm_provider as prov
    pp = apps.free_port()
    psrv = prov.serve(pp)
    srv, port = apps.start("AIChat")
    prov.APP_PORT["port"] = port
    try:
        secret = "Login with asha / Asha@123, token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc123def456, key sk-ABCDEFGHIJKLMNOPQRSTUV"
        masked, n = AI.mask(secret)
        check(n >= 3 and "Asha@123" not in masked and "eyJhbGci" not in masked and "sk-ABCD" not in masked, f"mask() hides {n} secrets")
        for provider, base in (("openai", f"http://127.0.0.1:{pp}/v1"), ("azure", f"http://127.0.0.1:{pp}"),
                               ("anthropic", f"http://127.0.0.1:{pp}"), ("gemini", f"http://127.0.0.1:{pp}/v1beta"),
                               ("ollama", f"http://127.0.0.1:{pp}")):
            prov.RECEIVED.clear()
            sc, info = AI.requirements_to_scenario(secret, provider, "k", "m", base)
            mark_llm_requests(sc)
            jmx, r = replay(sc, port)
            sent = json.dumps(prov.RECEIVED)
            check(r["passed"] and "Asha@123" not in sent, f"{provider}: AI answer -> validated working script; secrets never sent")
        txt = AI.narrative({"x": 1}, "stakeholders", "openai", "k", "m", f"http://127.0.0.1:{pp}/v1")
        check("ready" in txt.lower(), "AI report wording works")
        e = AI.estimate(4000, "gpt-4.1-mini")
        check(e["input_tokens"] > 0, f"cost estimate shown before sending ({e})")
    finally:
        srv.shutdown()
        psrv.shutdown()

    # ------------------------------------------------------------------ 7. results + APM + reports
    section("Results (JMeter / k6 / Locust), APM connectors, reports")
    loc = {n: open(os.path.join(S, "results", f"aichat_locust_{n}.csv")).read() for n in ("stats", "stats_history", "failures")}
    res = load_results({"a_stats.csv": loc["stats"], "a_stats_history.csv": loc["stats_history"], "a_failures.csv": loc["failures"]})
    check(res["tool"] == "Locust" or res["tool"].lower() == "locust", f"Locust results parsed ({res['requests_total']} requests)")
    base = load_results({"b.jtl": open(os.path.join(S, "results", "aichat_baseline_jmeter.jtl")).read()})
    check(len(base["transactions"]) == 3 and base["llm"], "JMeter .jtl parsed incl. transactions and llm_* columns")
    if K6 and os.path.exists(os.path.join(work, "k6_AIChat", "res.json")):
        kr = load_results({"r.json": open(os.path.join(work, "k6_AIChat", "res.json")).read()})
        check(kr["requests_total"] > 0, f"k6 JSON parsed ({kr['requests_total']} requests)")
    sla = sla_check(res, {"WEB_AIChat_03_AskQuestion": {"sla_ms": 520}}, "p95")
    sla.sort(key=lambda r: r["sla_ms"] is None)
    check(sla[0]["verdict"] == "fail" and sla[0]["response_ms"] > 520, f"SLA check per transaction (Ask Question p95 {sla[0]['response_ms']} ms vs 520 ms -> {sla[0]['verdict']})")
    cmp = compare(base, res)
    check(len(cmp) >= 3, "baseline comparison")
    import mock_apm
    ap = apps.free_port()
    asrv = mock_apm.serve(ap)
    mock_apm.WINDOW.update(start=int(res["start"]), end=int(res["end"]))
    u = f"http://127.0.0.1:{ap}"
    try:
        got = {"Datadog": APM.datadog(u, "k", "a", "avg:system.cpu.user{*}", res["start"], res["end"]),
               "Dynatrace": APM.dynatrace(u, "t", "builtin:host.cpu.usage", res["start"], res["end"]),
               "New Relic": APM.newrelic("k", "1", "SELECT average(cpuPercent) FROM SystemSample TIMESERIES", res["start"], res["end"], base=u)
               if "base" in APM.newrelic.__code__.co_varnames else None,
               "App Insights": APM.appinsights("app", "tok", "performanceCounters", res["start"], res["end"], base=u),
               "Prometheus": APM.prometheus(u, "avg(rate(node_cpu_seconds_total[1m]))", res["start"], res["end"], step=10)}
        for k, v in got.items():
            if v is None:
                skip(f"{k}: connector has no test URL override")
            else:
                check(bool(v) and all(len(s) > 2 for s in v.values()), f"{k} connector returns a time series ({sum(len(s) for s in v.values())} points)")
        metrics = {f"{k}: {lab}": s for k, v in got.items() if v for lab, s in v.items()}
        corr = APM.correlate(res, metrics)
        hints = APM.bottleneck_hints(res, metrics, corr)
        check(bool(corr), f"server metrics correlated with response time ({len(corr)} pairs)")
    finally:
        asrv.shutdown()
    eng = reports.engineer_report("AIChat", res, sla, metrics, corr, hints, model, cmp, "")
    stk = reports.stakeholder_report("AIChat", res, sla, hints, cmp, "")
    check("<svg" in eng and "TTFT" in eng and len(eng) > 20000, f"engineer report ({len(eng) // 1024} KB, charts, AI metrics)")
    check("<svg" in stk and "p95" not in stk.lower(), "stakeholder report in plain language (no p95 jargon)")

    # ------------------------------------------------------------------ 8. bundle
    section("Download bundle")
    _, sc = apps.scenario_for("ShopWeb")
    z = zipfile.ZipFile(io.BytesIO(bundle(sc, ["jmeter", "k6", "locust", "gatling"])))
    names = z.namelist()
    check(any(n.endswith(".jmx") for n in names) and any(n.endswith("_k6.js") for n in names) and any(n.endswith("_locust.py") for n in names)
          and any(n.endswith(".java") for n in names) and "HOW_TO_RUN.md" in [os.path.basename(n) for n in names],
          f"zip has all scripts + HOW_TO_RUN ({len(names)} files)")
    shutil.rmtree(work, ignore_errors=True)
    print("\nRESULT:", "ALL PASSED" if not apps.failed else "FAILURES")
    return 1 if apps.failed else 0


if __name__ == "__main__":
    sys.exit(main())
