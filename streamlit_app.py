"""PerfForge - performance test scripts and reports for any application (Streamlit UI)."""
from __future__ import annotations

import base64
import io
import json
import os
import time
from datetime import datetime, timezone

import pandas as pd
import streamlit as st

from engine.jmx_lint import lint
from engine.pipeline import Options
from engine.rules import assertion_rules
from forge import ai as AI
from forge import apm as APM
from forge import dsl, reports
from forge.exporters import TOOLS, export
from forge.intake import from_openapi, from_postman
from forge.llm import STYLES, llm_endpoint_scenario, mark_llm_requests, parameterise_prompt
from forge.project import APP_NAME, TAGLINE, bundle, check, from_jmx, from_recordings, how_to_run, is_local
from forge.results import compare, load_results, sla_check
from forge.scenario import write_csv, write_jmx
from forge.workload import build_model, match_logs, match_nfr, read_logs, read_nfr

ROOT = os.path.dirname(os.path.abspath(__file__))
SAMPLES = os.path.join(ROOT, "samples")
st.set_page_config(page_title=f"{APP_NAME} · performance testing studio", page_icon=os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon.svg"), layout="wide")

# ============================================================================ look & feel
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;600;700&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap');
html, body, [class*="css"], .stMarkdown, .stText, input, textarea, button {font-family:'Inter',system-ui,sans-serif}
h1,h2,h3,h4 {font-family:'Space Grotesk','Inter','Segoe UI',system-ui,sans-serif !important; letter-spacing:-.4px}
code, pre, .stCode {font-family:'JetBrains Mono',monospace !important}
.block-container {padding-top:1.4rem; max-width:1280px}
[data-testid="stSidebar"] {background:linear-gradient(180deg,#0a1430 0%,#0d1d47 100%)}
[data-testid="stSidebar"] * {color:#dbe6ff}
[data-testid="stSidebar"] input, [data-testid="stSidebar"] textarea {color:#0b1b3a !important}
[data-testid="stSidebar"] [data-baseweb="select"] * {color:#0b1b3a}
.brand {font-family:'Space Grotesk','Segoe UI',sans-serif; font-size:24px; font-weight:700; color:#fff; letter-spacing:-.5px}
.brand span {background:linear-gradient(90deg,#5eb3ff,#38e1c6); -webkit-background-clip:text; color:transparent}
.hero {position:relative; overflow:hidden; border-radius:22px; padding:34px 36px; color:#fff; margin-bottom:18px;
  background:linear-gradient(120deg,#07122b,#0f2a6b,#1463ff,#0e9f8a,#07122b); background-size:320% 320%; animation:drift 16s ease infinite}
.hero:after {content:""; position:absolute; inset:0; background-image:linear-gradient(rgba(255,255,255,.05) 1px,transparent 1px),
  linear-gradient(90deg,rgba(255,255,255,.05) 1px,transparent 1px); background-size:34px 34px; pointer-events:none}
.hero h1 {color:#fff; font-size:42px; margin:0 0 6px; line-height:1.05}
.hero p {color:#d6e4ff; font-size:17px; max-width:760px; margin:0}
.pill {display:inline-block; padding:4px 12px; border-radius:999px; background:rgba(255,255,255,.13); border:1px solid rgba(255,255,255,.25);
  font-size:12.5px; margin:14px 6px 0 0; animation:fadeup .7s ease both}
@keyframes drift {0%{background-position:0% 50%} 50%{background-position:100% 50%} 100%{background-position:0% 50%}}
@keyframes fadeup {from{opacity:0; transform:translateY(10px)} to{opacity:1; transform:none}}
@keyframes pulse {0%{box-shadow:0 0 0 0 rgba(56,225,198,.55)} 70%{box-shadow:0 0 0 10px rgba(56,225,198,0)} 100%{box-shadow:0 0 0 0 rgba(56,225,198,0)}}
.live {display:inline-block; width:9px; height:9px; border-radius:50%; background:#38e1c6; margin-right:8px; animation:pulse 2s infinite}
.card {background:#fff; border:1px solid #e3e9f5; border-radius:16px; padding:18px 18px 14px; height:100%;
  animation:fadeup .6s ease both; transition:transform .2s ease, box-shadow .2s ease}
.card:hover {transform:translateY(-3px); box-shadow:0 12px 30px rgba(20,60,160,.10)}
.card h4 {margin:2px 0 6px; font-size:17px} .card p {margin:0; color:#4a5878; font-size:14px}
.card .ic {font-size:24px}
.step {display:flex; gap:10px; align-items:center; font-weight:600; color:#0b1b3a}
.step b {display:inline-grid; place-items:center; width:26px; height:26px; border-radius:50%; background:#1463ff; color:#fff; font-size:13px}
.ok {background:#e8f8ee; border:1px solid #9fdcb5; color:#0a6b35; border-radius:12px; padding:10px 14px}
.bad {background:#fdecec; border:1px solid #f1a8a8; color:#9b1c1c; border-radius:12px; padding:10px 14px}
.demo {background:#fff7e6; border:1px solid #fbd38d; color:#7a4b00; border-radius:12px; padding:9px 14px; font-size:13.5px; margin-bottom:12px}
div[data-testid="stMetricValue"] {font-family:'Space Grotesk','Inter','Segoe UI',system-ui,sans-serif; color:#1463ff}
.stButton>button[kind="primary"], .stDownloadButton>button[kind="primary"] {background:linear-gradient(90deg,#1463ff,#0e9f8a); border:0}
.small {font-size:13px; color:#5b6886}
</style>""", unsafe_allow_html=True)


def ss(key, default=None):
    if key not in st.session_state:
        st.session_state[key] = default
    return st.session_state[key]


ss("sc")
ss("engine")
ss("targets", {})
ss("model")
ss("ai", {"on": False})


def sample_bytes(*parts):
    with open(os.path.join(SAMPLES, *parts), "rb") as fh:
        return fh.read()


def show_html(html_text, height=900):
    if hasattr(st, "iframe"):
        st.iframe("data:text/html;base64," + base64.b64encode(html_text.encode("utf-8")).decode(), height=height)
    else:
        import streamlit.components.v1 as components
        components.html(html_text, height=height, scrolling=True)


def benchmark():
    try:
        with open(os.path.join(SAMPLES, "benchmark_results.json")) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def demo_banner():
    if not is_local():
        st.markdown("<div class='demo'>🔒 <b>Public demo.</b> Use the bundled samples or test-environment data only - never upload "
                    "company or production data here. For real projects run PerfForge on your own machine "
                    "(<i>About → Run it locally</i>): nothing leaves your computer.</div>", unsafe_allow_html=True)


# ============================================================================ sidebar: AI toggle
def sidebar():
    st.logo(os.path.join(ROOT, "assets", "logo.svg"), size="large", icon_image=os.path.join(ROOT, "assets", "icon.svg"))
    with st.sidebar:
        st.caption("performance testing studio")
        mode = st.radio("Script engine", ["Free · rule-based", "AI-assisted · your key"], key="ai_mode",
                        help="Rule-based needs nothing and sends nothing anywhere. AI-assisted uses your own provider key for "
                             "requirements → script and for report wording.")
        a = {"on": mode.startswith("AI")}
        if a["on"]:
            prov = st.selectbox("Provider", list(AI.PROVIDERS), format_func=lambda k: AI.PROVIDERS[k]["label"], key="ai_provider")
            a["provider"] = prov
            a["model"] = st.text_input("Model", AI.PROVIDERS[prov]["models"][0], key="ai_model",
                                       help="For Azure: your deployment name.")
            if prov in ("azure", "compatible", "ollama"):
                a["base_url"] = st.text_input("Endpoint URL", AI.PROVIDERS[prov]["base"], key="ai_base")
            else:
                a["base_url"] = ""
            a["key"] = st.text_input("API key", type="password", key="ai_key", help="Kept in this browser session only - never saved or logged.") \
                if prov != "ollama" else "ollama"
            b = benchmark()
            st.caption("🔐 Secrets are masked before sending; you see the exact text first. "
                       + (f"Measured first-time success - rule-based {b['rule_based_rate']}"
                          + (f", AI {b['ai_rate']}" if b.get("ai_rate") else ", AI: run tests/benchmark.py with your key") + " on PerfForge's test apps." if b else ""))
        st.session_state.ai = a
        st.markdown("---")
        sc = st.session_state.sc
        if sc:
            st.markdown(f"<span class='live'></span><b>Current project:</b> {sc.app}<br><span class='small' style='color:#9fb6e6'>"
                        f"{len(sc.transactions)} transactions · {sum(len(t.requests) for t in sc.transactions)} requests</span>",
                        unsafe_allow_html=True)
        st.caption("Local mode ✓ data stays on this machine" if is_local() else "Demo mode · public cloud")


# ============================================================================ home
def page_home():
    st.markdown(f"""<div class="hero"><h1>{APP_NAME}</h1><p>{TAGLINE}</p>
    <span class="pill">📱 Mobile</span><span class="pill">🌐 Web &amp; API</span><span class="pill">🤖 AI / LLM apps</span>
    <span class="pill">🏢 SAP Fiori · OData</span><span class="pill">JMeter · k6 · Locust · Gatling</span><span class="pill">📊 APM-aware reports</span></div>""",
                unsafe_allow_html=True)
    demo_banner()
    cards = [("⚡", "Build a script", "From 2 recordings, an OpenAPI or Postman file, written requirements or an existing .jmx - "
                                      "correlated, parameterised, named and checked."),
             ("📐", "Workload model", "Upload the NFR sheet or production logs. Users, pacing and transaction mix come from Little's Law, shown step by step."),
             ("🤖", "AI app testing", "TTFT, time per token, tokens/s measured by the script itself - no AI observability tool needed."),
             ("📊", "Results & reports", "Upload JMeter, k6 or Locust results, connect Datadog, Dynatrace, New Relic, App Insights or Prometheus, "
                                         "get an engineer report and a stakeholder summary.")]
    cols = st.columns(4)
    for c, (ic, t, d) in zip(cols, cards):
        c.markdown(f"<div class='card'><div class='ic'>{ic}</div><h4>{t}</h4><p>{d}</p></div>", unsafe_allow_html=True)
    st.markdown("### How it works")
    s = st.columns(4)
    for c, (n, t, d) in zip(s, [(1, "Give what you have", "Recordings, specs, NFRs, logs - or nothing but a description."),
                                (2, "Review", "See every correlation, parameter, assertion and AI call. Edit anything."),
                                (3, "Download & run", "Scripts for your tool. Run them in JMeter, BlazeMeter, k6, Locust or Gatling."),
                                (4, "Report", "Upload results + your APM's time window. Two reports, one click.")]):
        c.markdown(f"<div class='step'><b>{n}</b>{t}</div><div class='small'>{d}</div>", unsafe_allow_html=True)
    b = benchmark()
    if b:
        st.markdown("### Tested before every release")
        df = pd.DataFrame([{"Case": r["case"], "App": r["app"], "Works first time": "✅" if r["ok"] else "❌",
                            "Requests replayed": r.get("samples", "-")} for r in b["rule_based"]])
        st.dataframe(df, hide_index=True, width="stretch")
        st.caption(f"Rule-based engine: {b['rule_based_rate']} on PerfForge's own strict test apps (generated {b['generated'][:10]}). "
                   "Real applications vary - always review the script and run the 1 user × 2 iteration smoke test first.")


# ============================================================================ build
def build_settings(kind):
    with st.expander("Settings", expanded=False):
        c1, c2 = st.columns(2)
        with c1:
            extra = st.text_area("Extra domains to exclude (one per line)", key=f"{kind}_ex", placeholder="analytics.mycompany.com")
            include = st.text_area("Only keep these hosts (optional)", key=f"{kind}_inc", placeholder="api.myapp.com")
            gap = st.slider("Without step markers: a quiet gap of N s starts a new transaction", 0.5, 10.0, 2.0, 0.5, key=f"{kind}_gap")
        with c2:
            think_dev = st.slider("Think time random variation ± %", 0, 100, 20, 5, key=f"{kind}_dev")
            data_mode = st.radio("Test data", ["Shared - reuse rows", "Unique - each row once"], key=f"{kind}_data")
            body_on = st.checkbox("Body checks: fail when the response contains error text", True, key=f"{kind}_body")
            pats = st.text_area("Fail if response contains (one per line)", "\n".join(assertion_rules().get("fail_patterns", [])),
                                height=110, key=f"{kind}_pats", disabled=not body_on)
    lines = lambda t: [x.strip() for x in (t or "").splitlines() if x.strip()]
    return dict(extra_exclude=lines(extra), include_hosts=lines(include), step_gap_s=gap, think_dev_pct=think_dev,
                data_mode="unique" if data_mode.startswith("Unique") else "shared", fail_patterns=lines(pats) if body_on else [])


def set_project(sc, engine=None, msg=""):
    st.session_state.sc = sc
    st.session_state.engine = engine
    st.session_state.model = None
    st.session_state.targets = {t.name: {"sla_ms": t.sla_ms} for t in sc.transactions if t.sla_ms}
    st.success((msg or f"Built **{sc.app}**: {len(sc.transactions)} transactions, {sum(len(t.requests) for t in sc.transactions)} requests.")
               + "  Next → **2 · Review**")


def source_tab():
    src = st.segmented_control("What do you have?", ["📱 Mobile recording", "🌐 Web / API recording", "📄 OpenAPI / Swagger",
                                                     "📮 Postman collection", "✍️ Requirements", "🔁 Existing JMeter script"],
                               default="🌐 Web / API recording", key="src")
    if not src:
        return
    if "recording" in src:
        kind = "mobile" if src.startswith("📱") else "web"
        samples = {"mobile": {"MobiBank - mobile banking": ("mobibank_alice.har", "mobibank_bob.har"),
                              "ShopKart - GraphQL shop (no step markers)": ("shopkart_riya_nomarkers.har", "shopkart_aman_nomarkers.har")},
                   "web": {"ShopWeb - web shop (CSRF in HTML)": ("shopweb_alice.har", "shopweb_bob.har"),
                           "SAP Fiori - purchase order (OData $batch)": ("sapfiori_s4user1.har", "sapfiori_s4user2.har"),
                           "AI Chat - chatbot with streaming LLM": ("aichat_asha.har", "aichat_ravi.har")}}[kind]
        st.caption("Record the same journey twice with two different test users - every value that changes is then proven dynamic. "
                   + ("Recording a mobile app? See **Record**." if kind == "mobile" else
                      "Browser: F12 → Network → Preserve log → right-click → Save all as HAR with content. "
                      "Works for SAP Fiori/UI5, Salesforce, ServiceNow and any app that talks HTTP."))
        c1, c2 = st.columns(2)
        up1 = c1.file_uploader("Recording 1 (user A)", type=["har", "json", "flow", "mitm"], key=f"{kind}_u1")
        up2 = c2.file_uploader("Recording 2 - same journey, other user (recommended)", type=["har", "json", "flow", "mitm"], key=f"{kind}_u2")
        smp = st.selectbox("…or try a bundled sample", ["(none)"] + list(samples), key=f"{kind}_smp")
        names = {"MobiBank": "MobiBank", "ShopKart": "ShopKart", "ShopWeb": "ShopWeb", "SAP Fiori": "SAPFiori", "AI Chat": "AIChat"}
        default_app = next((v for k, v in names.items() if smp.startswith(k)), "MyApp")
        app = st.text_input("App name (goes into every transaction name)", default_app, key=f"{kind}_app_{default_app}")
        opts = build_settings(kind)
        if st.button("⚡ Build the script", type="primary", key=f"{kind}_go"):
            try:
                if up1:
                    n1, d1 = up1.name, up1.getvalue()
                    n2, d2 = (up2.name, up2.getvalue()) if up2 else (None, None)
                elif smp != "(none)":
                    f1, f2 = samples[smp]
                    n1, d1, n2, d2 = f1, sample_bytes(f1), f2, sample_bytes(f2)
                else:
                    st.warning("Upload a recording or pick a sample.")
                    return
                with st.spinner("Correlating, parameterising, naming…"):
                    sc, res = from_recordings(n1, d1, n2, d2, Options(app_name=app, kind=kind, **opts))
                set_project(sc, res)
            except Exception as ex:
                st.error(f"Could not read the recording: {ex}")
    elif src.startswith("📄"):
        up = st.file_uploader("OpenAPI 3 or Swagger 2 (YAML or JSON)", type=["yaml", "yml", "json"], key="oa")
        use = st.checkbox("Use the bundled sample spec (AI Chat Support API)", value=up is None, key="oa_s")
        app = st.text_input("App name", "AIChat" if use and not up else "MyAPI", key="oa_app")
        if st.button("⚡ Build from spec", type="primary", key="oa_go"):
            try:
                text = up.getvalue().decode() if up else sample_bytes("specs", "aichat_openapi.yaml").decode()
                sc = from_openapi(text, app=app)
                mark_llm_requests(sc)
                set_project(sc)
                st.info("Check the server URL and the CSV values (the spec's examples) in **2 · Review**.")
            except Exception as ex:
                st.error(f"Could not read the spec: {ex}")
    elif src.startswith("📮"):
        c1, c2 = st.columns(2)
        up = c1.file_uploader("Postman collection v2.x (.json)", type=["json"], key="pm")
        env = c2.file_uploader("Environment (optional)", type=["json"], key="pm_env")
        use = st.checkbox("Use the bundled sample collection", value=up is None, key="pm_s")
        app = st.text_input("App name", "AIChat" if use and not up else "MyAPI", key="pm_app")
        if st.button("⚡ Build from collection", type="primary", key="pm_go"):
            try:
                text = up.getvalue().decode() if up else sample_bytes("specs", "aichat_postman.json").decode()
                sc = from_postman(text, app=app, environment=env.getvalue().decode() if env else "")
                mark_llm_requests(sc)
                set_project(sc)
            except Exception as ex:
                st.error(f"Could not read the collection: {ex}")
    elif src.startswith("✍️"):
        a = st.session_state.ai
        if a.get("on"):
            st.markdown("**AI-assisted:** describe the journey in your own words - endpoints, what each returns, test users.")
            text = st.text_area("Requirements", height=200, key="req_ai", placeholder=(
                "Our order API is at https://api.shop.test. Users log in with POST /auth/login (email, password) which returns a "
                "token. They search products with GET /products?q=..., add to cart with POST /cart (productId, qty) and check out "
                "with POST /orders which returns orderId. Test users: user1@shop.test / Pass@123 ..."))
            app = st.text_input("App name", "MyApp", key="req_app")
            if text.strip():
                masked, n = AI.mask(text)
                est = AI.estimate(len(AI.SPEC_SYSTEM) + len(masked), a.get("model", ""))
                cost = f"≈ ${est['usd']:.4f}" if est["usd"] is not None else "cost unknown for this model"
                st.caption(f"Will send ~{est['input_tokens']:,} tokens ({cost}, {est['note']}). {n} sensitive value(s) masked.")
                with st.expander("See exactly what will be sent"):
                    st.code(masked, language="text")
            if st.button("🤖 Build with AI", type="primary", key="req_go", disabled=not text.strip()):
                if not a.get("key"):
                    st.error("Add your API key in the sidebar.")
                    return
                try:
                    with st.spinner("Asking the model, then validating its answer…"):
                        sc, info = AI.requirements_to_scenario(text, a["provider"], a["key"], a["model"], a.get("base_url", ""))
                        sc.app = app or sc.app
                        mark_llm_requests(sc)
                    set_project(sc, msg=f"AI built **{len(sc.transactions)} transactions** "
                                        f"({info['usage'].get('input_tokens') or '?'} in / {info['usage'].get('output_tokens') or '?'} out tokens).")
                except Exception as ex:
                    st.error(f"AI step failed: {ex}")
        else:
            st.markdown("**Free mode:** write the steps in this short format (or switch the sidebar to AI-assisted to write in plain English).")
            text = st.text_area("Steps", dsl.EXAMPLE, height=300, key="req_dsl")
            app = st.text_input("App name", "MyApp", key="dsl_app")
            if st.button("⚡ Build from steps", type="primary", key="dsl_go"):
                sc, errs = dsl.parse(text, app)
                for e in errs:
                    st.warning(e)
                if sc.transactions:
                    mark_llm_requests(sc)
                    set_project(sc)
    else:
        c1, c2 = st.columns(2)
        up = c1.file_uploader("JMeter script (.jmx)", type=["jmx", "xml"], key="cj")
        upc = c2.file_uploader("Its CSV data file (optional)", type=["csv"], key="cj_csv")
        app = st.text_input("App name", "MyApp", key="cj_app")
        st.caption("Converts an existing plan to k6, Locust or Gatling, adds body checks and a workload model, and re-checks it. "
                   "Best effort for hand-made plans: Beanshell/JSR223 logic and non-HTTP samplers are not converted.")
        if st.button("🔁 Convert", type="primary", key="cj_go", disabled=up is None):
            try:
                sc = from_jmx(up.getvalue().decode("utf-8", "replace"), upc.getvalue().decode() if upc else "", app)
                set_project(sc)
            except Exception as ex:
                st.error(f"Could not read the plan: {ex}")


def review_tab():
    sc = st.session_state.sc
    if not sc:
        st.info("Build a script in **1 · Source** first.")
        return
    res = st.session_state.engine
    chk = check(sc)
    reqs = [r for _, r in sc.requests()]
    m = st.columns(6)
    m[0].metric("Transactions", len(sc.transactions))
    m[1].metric("Requests", len(reqs))
    m[2].metric("Correlations", sum(len(r.extractors) for r in reqs))
    m[3].metric("CSV columns", len(sc.csv_columns))
    m[4].metric("AI / LLM calls", sum(1 for r in reqs if r.llm))
    m[5].metric("Dynamic resolved", f"{res.summary['coverage_pct']:.0f}%" if res and res.summary.get("coverage_pct") is not None else "-")
    st.markdown("<div class='ok'>✅ <b>JMX checkpoint passed</b> - structurally valid, opens in the JMeter GUI.</div>" if chk["ok"] else
                "<div class='bad'>❌ <b>JMX checkpoint failed</b>: " + "; ".join(chk["errors"][:3]) + "</div>", unsafe_allow_html=True)
    if res:
        for f in res.analysis.flags:
            (st.error if f.severity == "blocker" else st.warning)((f"Request #{f.pos + 1}: " if f.pos is not None else "") + f.message)
    for n in sc.notes:
        st.caption("ℹ️ " + n)
    t1, t2, t3, t4, t5 = st.tabs(["Transactions", "Requests & correlations", "Test data", "Hosts", "AI prompts"])
    with t1:
        df = pd.DataFrame([{"Transaction": t.name, "Requests": len(t.requests), "Think (ms)": t.think_ms, "Think ±%": t.think_dev_pct,
                            "SLA (ms)": t.sla_ms, "Runs/iteration": t.repeat if t.percent >= 100 else t.percent / 100} for t in sc.transactions])
        ed = st.data_editor(df, hide_index=True, width="stretch", disabled=["Requests", "Runs/iteration"], key="tx_ed")
        if st.button("Apply changes", key="tx_apply"):
            for t, (_, row) in zip(sc.transactions, ed.iterrows()):
                t.name = str(row["Transaction"])
                t.think_ms = int(row["Think (ms)"] or 0)
                t.think_dev_pct = int(row["Think ±%"] or 0)
                t.sla_ms = int(row["SLA (ms)"]) if pd.notna(row["SLA (ms)"]) and row["SLA (ms)"] else None
                if t.sla_ms:
                    st.session_state.targets.setdefault(t.name, {})["sla_ms"] = t.sla_ms
            st.rerun()
    with t2:
        rows = []
        for t, r in sc.requests():
            rows.append({"Transaction": t.name, "Request": r.name, "Method": r.method, "Path": r.path[:120],
                         "Extracts": ", ".join(f"{x.var} ← {x.expr}" for x in r.extractors), "Status check": r.assert_status,
                         "Must contain (; between)": "; ".join(r.must_contain),
                         "Error-text checks": len(r.fail_patterns), "AI call": "🤖 stream" if r.llm and r.llm.get("stream") else ("🤖" if r.llm else "")})
        st.caption("Type text that a correct response always has (e.g. orderId or Welcome) in **Must contain** - "
                   "the request then fails when it is missing, even with HTTP 200.")
        red = st.data_editor(pd.DataFrame(rows), hide_index=True, width="stretch", key="req_ed",
                             disabled=[c for c in rows[0] if c != "Must contain (; between)"] if rows else True)
        if st.button("Apply checks", key="req_apply"):
            for (_, r), (_, row) in zip(sc.requests(), red.iterrows()):
                r.must_contain = [x.strip() for x in str(row["Must contain (; between)"] or "").split(";") if x.strip()]
            st.success("Checks updated in every tool's script.")
        with st.expander("Request bodies and headers"):
            for t, r in sc.requests():
                st.markdown(f"**{r.name}** `{r.method} {r.path}`")
                if r.headers:
                    st.code("\n".join(f"{k}: {v}" for k, v in r.headers), language="http")
                if r.body:
                    st.code(r.body[:3000], language="json" if r.body.strip()[:1] in "{[" else "text")
    with t3:
        if sc.csv_columns:
            st.caption(f"One row per virtual user. Mode: **{sc.data_mode}**. Add real test accounts here; the download includes this data.")
            df = pd.DataFrame(sc.csv_rows or [[""] * len(sc.csv_columns)], columns=sc.csv_columns)
            ed = st.data_editor(df, num_rows="dynamic", width="stretch", key="csv_ed")
            mode = st.radio("Data mode", ["shared", "unique"], index=0 if sc.data_mode == "shared" else 1, horizontal=True, key="csv_mode")
            if st.button("Apply data", key="csv_apply"):
                sc.csv_rows = ed.fillna("").astype(str).values.tolist()
                sc.data_mode = mode
                st.success(f"{len(sc.csv_rows)} rows saved.")
        else:
            st.write("No test data columns.")
    with t4:
        df = pd.DataFrame([{"Variable": k, "Protocol": v.get("protocol"), "Host": v.get("host"), "Port": v.get("port")} for k, v in sc.hosts.items()])
        ed = st.data_editor(df, hide_index=True, disabled=["Variable"], width="stretch", key="host_ed")
        if st.button("Apply hosts", key="host_apply"):
            for _, row in ed.iterrows():
                sc.hosts[row["Variable"]] = {"protocol": row["Protocol"], "host": row["Host"], "port": "" if pd.isna(row["Port"]) else str(row["Port"])}
            st.success("Hosts updated. They can also be changed at run time (-J<variable>=host).")
    with t5:
        llm_reqs = [r for r in reqs if r.llm]
        if not llm_reqs:
            st.write("No AI / LLM calls in this scenario. (Testing an LLM endpoint directly? Use **AI app testing**.)")
        else:
            st.caption("Different prompts per user give realistic token counts and cache behaviour. One prompt per line.")
            prompts = st.text_area("Prompts", "What is your refund policy?\nWhere is my order?\nHow do I change my address?\n"
                                              "Explain the warranty for electronics in detail.", height=140, key="prompts")
            if st.button("Use these prompts", key="prompts_go"):
                n = parameterise_prompt(sc)
                lines = [p for p in prompts.splitlines() if p.strip()]
                if "prompt" in sc.csv_columns:
                    i = sc.csv_columns.index("prompt")
                    base = sc.csv_rows or [[""] * len(sc.csv_columns)]
                    sc.csv_rows = [list(base[k % len(base)][:i]) + [lines[k % len(lines)]] + list(base[k % len(base)][i + 1:])
                                   for k in range(max(len(base), len(lines)))]
                st.success(f"{n} LLM request(s) now read ${{prompt}} from the CSV ({len(lines)} prompts).")


def workload_tab():
    sc = st.session_state.sc
    if not sc:
        st.info("Build a script first.")
        return
    st.markdown("Give the targets in any of three ways. The model then works out **users, pacing and mix** with Little's Law.")
    c1, c2 = st.columns(2)
    nfr_up = c1.file_uploader("NFR sheet (Excel or CSV)", type=["xlsx", "xls", "csv"], key="nfr")
    log_up = c2.file_uploader("Production access logs (Apache / Nginx / IIS / CSV / JSON lines)", type=["log", "txt", "csv", "json", "jsonl"], key="logs")
    if sc.app.lower().startswith("aichat"):
        use_s = st.checkbox("Use the bundled AI Chat NFR sheet and access log", key="wl_s")
    else:
        use_s = False
    nfr, prof = None, None
    if nfr_up or use_s:
        nfr = read_nfr(nfr_up.getvalue() if nfr_up else sample_bytes("nfr", "aichat_nfr.xlsx"), nfr_up.name if nfr_up else "aichat_nfr.xlsx")
        for n in nfr["notes"]:
            st.caption("📄 " + n)
    if log_up or use_s:
        prof = read_logs((log_up.getvalue() if log_up else sample_bytes("nfr", "aichat_access.log")).decode("utf-8", "replace"))
        for n in prof["notes"]:
            st.caption("📈 " + n)
    match_n = match_nfr(sc, nfr["rows"]) if nfr else {}
    match_l = match_logs(sc, prof) if prof else {}
    rows = []
    for t in sc.transactions:
        n, l = match_n.get(t.name, {}), match_l.get(t.name, {})
        prev = st.session_state.targets.get(t.name, {})
        rows.append({"Transaction": t.name, "Target TPS": n.get("tps") or l.get("peak_tps") or prev.get("tps"),
                     "SLA ms": n.get("sla_ms") or prev.get("sla_ms") or t.sla_ms, "Max error %": n.get("error_pct"),
                     "From": "NFR" if n else ("logs" if l else "manual"), "Log p95 ms": l.get("p95_ms")})
    ed = st.data_editor(pd.DataFrame(rows), hide_index=True, width="stretch", disabled=["Transaction", "From", "Log p95 ms"], key="wl_ed")
    g = (nfr or {}).get("globals", {})
    c = st.columns(5)
    users = c[0].number_input("Users (0 = calculate)", 0, 100000, int(g.get("users", 0)), key="wl_users")
    dur = c[1].number_input("Steady state (min)", 1, 1440, max(1, int(g.get("duration_s", 3600)) // 60), key="wl_dur")
    ramp = c[2].number_input("Ramp-up (min)", 0, 240, int(g.get("rampup_s", 600)) // 60, key="wl_ramp")
    head = c[3].number_input("Headroom %", 0, 200, 10, key="wl_head")
    growth = c[4].number_input("Growth %", 0, 500, int(g.get("growth_pct", 0)), key="wl_growth")
    open_m = st.toggle("Open model (fixed arrival rate) instead of pacing", key="wl_open",
                       help="Closed: each user paces itself. Open: the whole test runs a target number of iterations per minute.")
    if st.button("📐 Build workload model", type="primary", key="wl_go"):
        targets = {}
        resp = {}
        for _, r in ed.iterrows():
            tps = float(r["Target TPS"]) if pd.notna(r["Target TPS"]) and r["Target TPS"] else None
            sla = int(r["SLA ms"]) if pd.notna(r["SLA ms"]) and r["SLA ms"] else None
            err = float(r["Max error %"]) if pd.notna(r["Max error %"]) and r["Max error %"] not in ("", None) else None
            targets[r["Transaction"]] = {"tps": tps, "sla_ms": sla, "error_pct": err}
            if pd.notna(r["Log p95 ms"]) and r["Log p95 ms"]:
                resp[r["Transaction"]] = float(r["Log p95 ms"])
        new, model = build_model(sc, targets, users=users or None, duration_s=dur * 60, rampup_s=ramp * 60,
                                 headroom_pct=head, growth_pct=growth, resp_ms=resp, open_model=open_m)
        st.session_state.targets = targets
        if not model.get("ok"):
            st.error(model["error"])
        else:
            st.session_state.sc = new
            st.session_state.model = model
    model = st.session_state.model
    if model and model.get("ok"):
        k = st.columns(4)
        k[0].metric("Users", model["users"])
        k[1].metric("Pacing", f"{model['pacing_s']} s")
        k[2].metric("Iterations / hour", f"{model['lambda'] * 3600:,.0f}")
        k[3].metric("Requests / s (expected)", model["expected_requests_per_s"])
        for w in model["warnings"]:
            st.warning(w)
        st.markdown("**How it was worked out**")
        for s in model["steps"]:
            st.markdown(f"- {s}")
        st.dataframe(pd.DataFrame(model["rows"]), hide_index=True, width="stretch")
        st.caption("Applied to the scripts: users, ramp-up, steady-state duration, pacing (or target throughput) and the transaction mix "
                   "(Loop / Throughput controllers in JMeter, the same logic in k6, Locust and Gatling). Override any of it at run time.")


def export_tab():
    sc = st.session_state.sc
    if not sc:
        st.info("Build a script first.")
        return
    tools = st.pills("Tools", list(TOOLS), default=["jmeter", "k6", "locust"], selection_mode="multi",
                     format_func=lambda t: TOOLS[t]["label"], key="tools") or ["jmeter"]
    for t in tools:
        st.caption(f"**{TOOLS[t]['label']}** - {TOOLS[t]['tested']}")
    chk = check(sc)
    with st.expander("JMX checkpoint (10 checks)", expanded=not chk["ok"]):
        st.dataframe(pd.DataFrame([{"Code": c["code"], "Check": c["check"], "Result": "PASS" if c["passed"] else "FAIL"} for c in chk["checks"]]),
                     hide_index=True, width="stretch")
    data = bundle(sc, tools)
    st.download_button("⬇️ Download scripts (.zip)", data, f"{sc.prefix}_{sc.app}_perfforge.zip", "application/zip", type="primary")
    tabs = st.tabs([TOOLS[t]["label"] for t in tools] + ["HOW_TO_RUN"])
    for tab, t in zip(tabs, tools):
        with tab:
            for name, text in export(sc, t).items():
                st.markdown(f"`{name}`")
                st.code(text[:40000], language={"jmeter": "xml", "k6": "javascript", "locust": "python", "gatling": "java"}[t] if not name.endswith(".csv") else "text")
    with tabs[-1]:
        st.markdown(how_to_run(sc, tools))


def page_build():
    st.markdown("## ⚡ Build a script")
    demo_banner()
    t = st.tabs(["1 · Source", "2 · Review", "3 · Workload", "4 · Export"])
    with t[0]:
        source_tab()
    with t[1]:
        review_tab()
    with t[2]:
        workload_tab()
    with t[3]:
        export_tab()


# ============================================================================ AI app testing
def page_ai():
    st.markdown("## 🤖 AI application performance testing")
    demo_banner()
    st.markdown("""No AI observability tool? The scripts measure the AI metrics themselves:

| Metric | Meaning | Good to know |
|---|---|---|
| **TTFT** time to first token | how long until the answer starts appearing | what users feel most; grows when requests queue for the model |
| **TPOT** time per output token | speed of the answer after it starts | GPU / batching saturation shows here |
| **Output tokens** and **tokens/s** | answer length and generation speed | long answers cost money and time |

JMeter (streaming Groovy sampler) and Locust read the stream and time the **first token**. k6 cannot read a stream, so it reports
**time to first byte** - use JMeter or Locust for TTFT. RAG steps (search, embeddings) are timed as their own requests.""")
    st.markdown("### Test an LLM endpoint in one minute")
    c1, c2 = st.columns(2)
    style = c1.selectbox("API style", list(STYLES), format_func=lambda k: STYLES[k]["label"], key="ai_style")
    base = c2.text_input("Base URL", "https://api.openai.com" if style == "openai" else "http://localhost:8000", key="ai_url")
    c3, c4 = st.columns(2)
    model = c3.text_input("Model / deployment", "gpt-4.1-mini", key="ai_m")
    auth = c4.text_input("Auth header (name: value)", "Authorization: Bearer ${__P(LLM_KEY,)}" if style != "anthropic" else "x-api-key: ${__P(LLM_KEY,)}",
                         key="ai_auth", help="Keep ${__P(LLM_KEY,)} and pass the key at run time (-JLLM_KEY=... / -e LLM_KEY=... / env var) so it is never in the file.")
    custom_path = custom_body = ""
    if style == "custom":
        custom_path = st.text_input("Path", "/api/chat", key="ai_cp")
        custom_body = st.text_area("JSON body - put ${prompt} where the question goes", '{"question": "${prompt}", "stream": true}', key="ai_cb")
    c5, c6, c7 = st.columns(3)
    stream = c5.toggle("Streaming", True, key="ai_stream")
    max_tokens = c6.number_input("Max output tokens", 16, 32000, 256, key="ai_mt")
    system = c7.text_input("System prompt (optional)", "", key="ai_sys")
    prompts = st.text_area("Prompts (one per line - each user takes the next)", "Summarise our refund policy in 3 bullet points.\n"
                           "Write a 200-word product description for noise-cancelling headphones.\nWhat is 17 x 23? Answer briefly.", height=110, key="ai_p")
    if st.button("🤖 Build the AI test", type="primary", key="ai_go"):
        try:
            sc = llm_endpoint_scenario(base, style, model, prompts.splitlines(), auth, stream, system, int(max_tokens), custom_path, custom_body,
                                       app=model.replace(".", "").replace("-", "")[:20] or "LLM")
            set_project(sc, msg="AI endpoint test ready. Review it in **Build → 2 · Review**, set the load in **3 · Workload**, download in **4 · Export**.")
        except ValueError as ex:
            st.error(str(ex))


# ============================================================================ results & reports
def page_results():
    st.markdown("## 📊 Results & reports")
    demo_banner()
    st.markdown("<div class='step'><b>1</b>Upload the results of your run</div>", unsafe_allow_html=True)
    ups = st.file_uploader("JMeter .jtl (CSV) · k6 --out json · Locust *_stats.csv + *_stats_history.csv", accept_multiple_files=True, key="res_up")
    use_s = st.checkbox("Use the bundled sample run (AI Chat, Locust, 4 users)", value=not ups, key="res_s")
    files = {u.name: u.getvalue().decode("utf-8", "replace") for u in ups or []}
    if not files and use_s:
        files = {n: sample_bytes("results", n).decode() for n in ("aichat_locust_stats.csv", "aichat_locust_stats_history.csv", "aichat_locust_failures.csv")}
    if not files:
        return
    try:
        res = load_results({k.replace("aichat_locust", "x"): v for k, v in files.items()})
    except Exception as ex:
        st.error(str(ex))
        return
    st.caption(f"✓ {res['tool']} results: {res['requests_total']:,} requests in {res['duration_s']:.0f} s, "
               f"{len(res['transactions'])} transactions" + (f", {len(res['llm'])} LLM call(s)" if res["llm"] else ""))
    st.markdown("<div class='step'><b>2</b>Targets</div>", unsafe_allow_html=True)
    tg = st.session_state.targets or {}
    if use_s and not ups and not tg:
        tg = {"WEB_AIChat_01_Login": {"sla_ms": 500, "tps": 0.5}, "WEB_AIChat_02_NewChat": {"sla_ms": 300}, "WEB_AIChat_03_AskQuestion": {"sla_ms": 520}}
    df = pd.DataFrame([{"Transaction": n, "SLA ms": (tg.get(n) or {}).get("sla_ms"), "Target TPS": (tg.get(n) or {}).get("tps"),
                        "Max error %": (tg.get(n) or {}).get("error_pct")} for n in res["transactions"]])
    ed = st.data_editor(df, hide_index=True, width="stretch", disabled=["Transaction"], key="res_tg")
    c = st.columns(3)
    perc = c[0].selectbox("SLA percentile", ["p95", "p90", "p99", "avg"], key="res_p")
    err_lim = c[1].number_input("Default max error %", 0.0, 100.0, 1.0, key="res_err")
    base_up = c[2].file_uploader("Baseline run (optional, for comparison)", accept_multiple_files=True, key="res_base")
    targets = {}
    for _, r in ed.iterrows():
        targets[r["Transaction"]] = {"sla_ms": float(r["SLA ms"]) if pd.notna(r["SLA ms"]) and r["SLA ms"] else None,
                                     "tps": float(r["Target TPS"]) if pd.notna(r["Target TPS"]) and r["Target TPS"] else None,
                                     "error_pct": float(r["Max error %"]) if pd.notna(r["Max error %"]) and r["Max error %"] not in ("", None) else None}
    sla = sla_check(res, targets, perc, err_lim)
    base_rows = None
    if base_up:
        try:
            base_rows = compare(load_results({u.name: u.getvalue().decode("utf-8", "replace") for u in base_up}), res, perc)
        except Exception as ex:
            st.warning(f"Baseline not read: {ex}")
    elif use_s and not ups:
        base_rows = compare(load_results({"b.jtl": sample_bytes("results", "aichat_baseline_jmeter.jtl").decode()}), res, perc)

    st.markdown("<div class='step'><b>3</b>Server side - connect your APM (optional)</div>", unsafe_allow_html=True)
    metrics = {}
    vendor = st.selectbox("APM", ["None", "Datadog", "Dynatrace", "New Relic", "Azure App Insights", "Prometheus / Grafana Mimir", "CSV export"], key="apm_v")
    if vendor != "None":
        st.caption(f"Test window from the results: {datetime.fromtimestamp(res['start'], timezone.utc):%Y-%m-%d %H:%M:%S} → "
                   f"{datetime.fromtimestamp(res['end'], timezone.utc):%H:%M:%S} UTC. Adjust if your APM clock differs.")
        w = st.columns(2)
        pad = w[0].number_input("Extra minutes before / after", 0, 120, 2, key="apm_pad")
        shift = w[1].number_input("Clock offset (minutes, APM minus results)", -720, 720, 0, key="apm_shift")
        s0, s1 = res["start"] - pad * 60 + shift * 60, res["end"] + pad * 60 + shift * 60
        key_of = {"Datadog": "datadog", "Dynatrace": "dynatrace", "New Relic": "newrelic", "Azure App Insights": "appinsights",
                  "Prometheus / Grafana Mimir": "prometheus"}.get(vendor)
        try:
            if vendor == "CSV export":
                f = st.file_uploader("CSV: timestamp + one column per metric", type=["csv"], key="apm_csv")
                if f:
                    metrics = APM.from_csv(f.getvalue().decode())
            else:
                pre = st.multiselect("Metrics", list(APM.PRESETS[key_of]), default=list(APM.PRESETS[key_of])[:2], key="apm_m")
                custom = st.text_input("Custom query (optional)", key="apm_q")
                c = st.columns(3)
                if vendor == "Datadog":
                    site = c[0].text_input("Site", "datadoghq.com", key="dd_site")
                    k1 = c[1].text_input("API key", type="password", key="dd_k")
                    k2 = c[2].text_input("Application key", type="password", key="dd_a")
                    fetch = lambda q: APM.datadog(site, k1, k2, q, s0, s1)
                elif vendor == "Dynatrace":
                    env = c[0].text_input("Environment URL", "https://<env>.live.dynatrace.com", key="dt_env")
                    tok = c[1].text_input("API token (metrics.read)", type="password", key="dt_t")
                    fetch = lambda q: APM.dynatrace(env, tok, q, s0, s1)
                elif vendor == "New Relic":
                    acct = c[0].text_input("Account id", key="nr_a")
                    k1 = c[1].text_input("User API key", type="password", key="nr_k")
                    reg = c[2].selectbox("Region", ["US", "EU"], key="nr_r")
                    fetch = lambda q: APM.newrelic(k1, acct, q, s0, s1, reg)
                elif vendor == "Azure App Insights":
                    appid = c[0].text_input("Application ID", key="ai_app")
                    tok = c[1].text_input("Entra ID bearer token", type="password", key="ai_tok",
                                          help="az account get-access-token --resource https://api.applicationinsights.io --query accessToken -o tsv")
                    c[2].caption("API keys for queries were retired on 30 Sep 2026 - use an Entra ID token.")
                    fetch = lambda q: APM.appinsights(appid, tok, q, s0, s1)
                else:
                    url = c[0].text_input("Prometheus URL", "http://localhost:9090", key="pr_u")
                    tok = c[1].text_input("Bearer token (optional)", type="password", key="pr_t")
                    fetch = lambda q: APM.prometheus(url, q, s0, s1, tok)
                if st.button("Fetch metrics", key="apm_go"):
                    got = {}
                    for name in pre + ([custom] if custom else []):
                        q = APM.PRESETS[key_of].get(name, name)
                        for lab, series in fetch(q).items():
                            got[f"{name} ({lab})" if lab != q else name] = series
                    st.session_state.apm = got
                metrics = st.session_state.get("apm") or {}
            if metrics:
                st.caption(f"✓ {len(metrics)} series: " + ", ".join(list(metrics)[:6]))
        except APM.APMError as ex:
            st.error(str(ex))
    corr = APM.correlate(res, metrics) if metrics else []
    hints = APM.bottleneck_hints(res, metrics, corr)

    st.markdown("<div class='step'><b>4</b>Reports</div>", unsafe_allow_html=True)
    app = st.text_input("Application name for the reports", "AIChat" if (use_s and not ups) or not st.session_state.sc else st.session_state.sc.app, key="rep_app")
    a = st.session_state.ai
    narr_s = narr_e = ""
    if a.get("on") and st.checkbox("Write the summaries with AI (masked results are sent to your provider)", key="rep_ai"):
        if st.button("🤖 Write summaries", key="rep_ai_go"):
            payload = {"transactions": sla, "llm": res["llm"], "errors": res["top_errors"][:5], "hints": hints, "apm": corr[:5], "baseline": base_rows}
            try:
                with st.spinner("Writing…"):
                    st.session_state.narr = (AI.narrative(payload, "stakeholders", a["provider"], a["key"], a["model"], a.get("base_url", "")),
                                             AI.narrative(payload, "engineers", a["provider"], a["key"], a["model"], a.get("base_url", "")))
            except Exception as ex:
                st.error(f"AI step failed: {ex}")
        narr_s, narr_e = st.session_state.get("narr") or ("", "")
    stk = reports.stakeholder_report(app, res, sla, hints, base_rows, narr_s)
    eng = reports.engineer_report(app, res, sla, metrics, corr, hints, st.session_state.model, base_rows, narr_e)
    d = st.columns(2)
    d[0].download_button("⬇️ Stakeholder summary (.html)", stk, f"{app}_summary.html", "text/html", type="primary", width="stretch")
    d[1].download_button("⬇️ Engineering report (.html)", eng, f"{app}_engineering_report.html", "text/html", width="stretch")
    st.caption("Open either file in a browser and print to PDF to attach it to an email.")
    t1, t2 = st.tabs(["Stakeholder summary", "Engineering report"])
    with t1:
        show_html(stk, 900)
    with t2:
        show_html(eng, 1200)


# ============================================================================ record / checkpoint / about
def page_record():
    st.markdown("## 🎥 Record")
    t1, t2 = st.tabs(["📱 Mobile app (emulator + MCP)", "🌐 Web app (browser / Playwright)"])
    with t1:
        st.markdown("""Recording runs on **your machine**: a free Android Emulator (Windows, macOS, Linux) or the Xcode iOS Simulator (macOS),
with traffic captured by mitmproxy. Claude - or any MCP client - drives it through PerfForge's MCP server: proxy, certificate,
app launch and **step names** are done for you.""")
        st.code("pip install -r requirements-local.txt\nclaude mcp add perfforge -- python -m mcp_server.server\n"
                "claude mcp add mobile-mcp -- npx -y @mobilenext/mobile-mcp@latest", language="bash")
        st.code("Record the MobiBank app (com.mobibank) on my Pixel_7 AVD: Launch, Login, View Statement, Fund Transfer.\n"
                "Record it twice with users alice and bob, then generate scripts for JMeter and k6.", language="text")
        st.caption("Apps with SSL pinning need a test build with pinning off. SAP GUI, Citrix and other non-HTTP desktop clients cannot be recorded by HTTP tools.")
    with t2:
        st.markdown("""**Browser (nothing to install):** F12 → Network → tick *Preserve log* → do the journey → right-click → *Save all as HAR with content*.
Repeat as a second user. Works for SAP Fiori / UI5, Salesforce, ServiceNow, Oracle web apps, SPAs and chatbots.

**Repeatable, with named steps (Playwright):**""")
        st.code('[{"step": "Login"}, {"goto": "https://shop.example.com/login"},\n {"fill": ["input[name=user]", "alice"]}, '
                '{"fill": ["input[name=pass]", "Alice@123"]},\n {"click": "button[type=submit]"}, {"step": "Search"}, '
                '{"fill": ["input[name=q]", "shoes"]}, {"press": "Enter"}]', language="json")
        st.code("python -m playwright install chromium\npython -m engine.web_recorder scenario_alice.json alice.har\n"
                "python -m engine.web_recorder scenario_bob.json bob.har", language="bash")


def page_check():
    st.markdown("## 🩺 JMX checkpoint")
    st.write("Will it open in the JMeter GUI? Upload any .jmx - generated here or hand-made.")
    up = st.file_uploader("JMeter script", type=["jmx", "xml"], key="chk")
    if up:
        r = lint(up.getvalue().decode("utf-8", errors="replace")).as_dict()
        st.markdown("<div class='ok'>✅ <b>Ready for the JMeter GUI</b></div>" if r["ok"] else "<div class='bad'>❌ <b>JMeter would not load this file</b></div>",
                    unsafe_allow_html=True)
        for e in r["errors"]:
            st.error(e)
        st.dataframe(pd.DataFrame([{"Code": c["code"], "Check": c["check"], "Result": "PASS" if c["passed"] else "FAIL"} for c in r["checks"]]),
                     hide_index=True, width="stretch")


def page_about():
    st.markdown(f"## ℹ️ About {APP_NAME}")
    st.markdown("""
### What it covers
| | Covered | Not covered (said plainly, never faked) |
|---|---|---|
| **Applications** | Web, SPA, mobile (Android / iOS), REST, GraphQL, SOAP, SAP Fiori / UI5 / OData incl. `$batch`, AI chatbots & LLM APIs, RAG | SAP GUI (DIAG/RFC), Citrix, thick clients, gRPC/protobuf, WebSockets, MQTT |
| **Security tokens** | OAuth, JWT, CSRF (HTML, header, SAP `x-csrf-token: Fetch`), cookies, ETag, nonces, idempotency keys | On-device HMAC signing, device attestation, real OTP, CAPTCHA (need test-environment bypasses) |
| **Inputs** | 2 recordings (HAR / mitmproxy), OpenAPI 3 / Swagger 2, Postman v2, written steps, plain-English requirements (AI), existing .jmx, NFR Excel, access logs | Proprietary recorder formats other than HAR |
| **Outputs** | JMeter (checked + replayed), k6 and Locust (run against test apps), Gatling Java (generated only) | LoadRunner / NeoLoad scripts |
| **APM** | Datadog, Dynatrace, New Relic, Azure App Insights (Entra ID), Prometheus / Mimir, CSV from any tool | AppDynamics and others via CSV export |

### Privacy
- Rule-based mode sends nothing anywhere. AI mode sends only masked text to **your** provider with **your** key, after showing it to you.
- Keys live in the browser session only. APM access is read-only queries.
- For real projects, run it locally (below) - files never leave your machine.

### Run it locally (Windows)
Download the repository zip, unzip, double-click **install.bat** once, then **run.bat** every time. It installs Python if needed,
creates a private environment and opens PerfForge in your browser at http://localhost:8501. macOS / Linux: `./install.sh` then `./run.sh`.
""")
    b = benchmark()
    if b:
        st.markdown("### Measured success rate")
        st.dataframe(pd.DataFrame([{"Mode": "Rule-based", "Case": r["case"], "Works first time": "✅" if r["ok"] else "❌"} for r in b["rule_based"]] +
                                  [{"Mode": "AI", "Case": r["case"], "Works first time": "✅" if r["ok"] else "❌"} for r in b["ai"]]),
                     hide_index=True, width="stretch")
        st.caption("AI mode is measured only when someone runs `python tests/benchmark.py --ai <provider> --model <model>` with a key: "
                   "results depend on the model, so no AI number is shown until it has been measured.")


# ============================================================================ navigation
sidebar()
pages = [st.Page(page_home, title="Home", icon="🏠", default=True, url_path="home"),
         st.Page(page_build, title="Build script", icon="⚡", url_path="build"),
         st.Page(page_ai, title="AI app testing", icon="🤖", url_path="ai"),
         st.Page(page_results, title="Results & reports", icon="📊", url_path="results"),
         st.Page(page_record, title="Record", icon="🎥", url_path="record"),
         st.Page(page_check, title="JMX checkpoint", icon="🩺", url_path="check"),
         st.Page(page_about, title="About & limits", icon="ℹ️", url_path="about")]
st.navigation(pages).run()
