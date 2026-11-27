"""Success-rate benchmark: does the generated script work first time, with no hand edits?

For every case: build the scenario -> JMX checkpoint -> replay 1 user x 2 iterations against the strict test app.
Rule-based mode always runs. AI mode runs only when you pass a key (it costs tokens):

    python tests/benchmark.py                                   # rule-based only
    python tests/benchmark.py --ai openai --model gpt-4.1-mini  # also AI mode (reads key from PERFFORGE_AI_KEY)

Writes samples/benchmark_results.json, which the app shows next to the AI toggle.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import apps  # noqa: E402
from engine.jmx_lint import lint  # noqa: E402
from engine.validator import PyReplay  # noqa: E402
from forge.intake import from_openapi, from_postman  # noqa: E402
from forge.llm import mark_llm_requests  # noqa: E402
from forge.scenario import write_csv, write_jmx  # noqa: E402

apps.APPS.update({"SAPFiori": ("mock_sap_fiori", ("sapfiori_s4user1.har", "sapfiori_s4user2.har"), "web"),
                  "AIChat": ("mock_ai_app", ("aichat_asha.har", "aichat_ravi.har"), "web")})
SPECS = os.path.join(apps.ROOT, "samples", "specs")

CASES = [
    ("MobiBank", "HAR x2 (mobile banking: OAuth, CSRF, nonces, OTP)", "har"),
    ("ShopKart", "HAR x2, no step markers (GraphQL, JWT, ETag, XML)", "har"),
    ("ShopWeb", "HAR x2 (web: one-time CSRF in HTML, cookie session)", "har"),
    ("SAPFiori", "HAR x2 (SAP Fiori: x-csrf-token fetch, OData $batch)", "har"),
    ("AIChat", "HAR x2 (AI chatbot: streaming LLM, RAG)", "har"),
    ("AIChat", "OpenAPI 3 spec (no recording)", "openapi"),
    ("AIChat", "Postman collection (no recording)", "postman"),
]

REQUIREMENTS = {
    "AIChat": "Support chatbot at {base}. POST /api/login with JSON username/password (users asha/Asha@123, ravi/Ravi@123) "
              "returns access_token. POST /api/conversations with Bearer token and {{\"model\":\"gpt-4o-mini\"}} returns id. "
              "POST /v1/chat/completions OpenAI style, streaming, body has conversation_id and messages.",
}


def run_case(app, kind, ai=None):
    srv, port = apps.start(app)
    t0 = time.time()
    try:
        if kind == "har":
            _, sc = apps.scenario_for(app)
        elif kind == "openapi":
            sc = from_openapi(open(os.path.join(SPECS, "aichat_openapi.yaml")).read(), app=app)
        elif kind == "postman":
            sc = from_postman(open(os.path.join(SPECS, "aichat_postman.json")).read(), app=app)
        else:  # ai
            from forge.ai import requirements_to_scenario
            sc, _ = requirements_to_scenario(REQUIREMENTS[app].format(base=f"http://127.0.0.1:{port}"), ai["provider"],
                                             ai["key"], ai["model"], ai.get("base_url", ""))
        mark_llm_requests(sc)
        apps.point_to(sc, port)
        jmx = write_jmx(sc)
        lr = lint(jmx)
        rr = PyReplay(jmx, write_csv(sc), {"think_ms": "0", "pacing_ms": "0"}).run(2)
        bad = [f"{x['sampler']}: {x['error']}" for x in rr["results"] if not x["ok"]]
        return {"ok": lr.ok and rr["passed"], "checkpoint": lr.ok, "replay": rr["passed"], "samples": len(rr["results"]),
                "failures": bad[:3], "seconds": round(time.time() - t0, 1)}
    except Exception as ex:  # a crash is a failed case, not a crashed benchmark
        return {"ok": False, "error": f"{type(ex).__name__}: {ex}"[:300], "seconds": round(time.time() - t0, 1)}
    finally:
        srv.shutdown()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ai", default="")
    ap.add_argument("--model", default="")
    ap.add_argument("--base-url", default="")
    a = ap.parse_args(argv)
    out = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "rule_based": [], "ai": []}
    for app, label, kind in CASES:
        r = run_case(app, kind)
        out["rule_based"].append(dict(app=app, case=label, **r))
        print(("PASS " if r["ok"] else "FAIL ") + f"rule-based  {app:9s} {label}", r.get("failures") or r.get("error") or "", flush=True)
    key = os.environ.get("PERFFORGE_AI_KEY", "")
    if a.ai and key:
        for app in REQUIREMENTS:
            r = run_case(app, "ai", {"provider": a.ai, "key": key, "model": a.model, "base_url": a.base_url})
            out["ai"].append(dict(app=app, case=f"Requirements text ({a.ai} {a.model})", **r))
            print(("PASS " if r["ok"] else "FAIL ") + f"AI          {app}", r.get("failures") or r.get("error") or "")
    rb = out["rule_based"]
    out["rule_based_rate"] = f"{sum(r['ok'] for r in rb)}/{len(rb)}"
    out["ai_rate"] = f"{sum(r['ok'] for r in out['ai'])}/{len(out['ai'])}" if out["ai"] else None
    with open(os.path.join(apps.ROOT, "samples", "benchmark_results.json"), "w") as fh:
        json.dump(out, fh, indent=2)
    print("\nRule-based:", out["rule_based_rate"], " AI:", out["ai_rate"] or "not run (no key)")
    return 0 if all(r["ok"] for r in rb) else 1


if __name__ == "__main__":
    sys.exit(main())
