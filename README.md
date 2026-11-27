# PerfForge

**Any recording, spec or requirement in. Working load-test scripts and stakeholder-ready reports out.**

PerfForge is a free performance-testing studio for any application: web, mobile, APIs, SAP Fiori and AI / LLM apps.
It builds correlated, parameterised scripts for **JMeter, k6, Locust and Gatling**. It sizes the workload from your NFR sheet or
production logs. After you run the test, it turns the results and your APM data into an **engineering report** and a
**plain-language summary for stakeholders**.

- 🌐 **Live demo:** `https://perfforge-studio.streamlit.app/` (demo data only)
- 💻 **For real projects:** run it on your own machine. Nothing leaves your computer ([Run it locally](#run-it-locally))

```mermaid
flowchart LR
  subgraph IN[What you have]
    A1[2 recordings<br/>HAR / mitmproxy]
    A2[OpenAPI / Postman]
    A3[Written requirements<br/>steps or plain English + AI]
    A4[Existing .jmx]
    A5[NFR Excel / access logs]
  end
  subgraph CORE[PerfForge]
    B1[Correlation &amp; parameters<br/>OAuth · CSRF · SAP x-csrf-token · OData $batch]
    B2[Tool-neutral scenario]
    B3[Workload model<br/>Little's Law]
    B4[JMX checkpoint + replay]
  end
  subgraph OUT[You get]
    C1[JMeter · k6 · Locust · Gatling]
    C2[AI metrics in the script<br/>TTFT · TPOT · tokens/s]
  end
  subgraph RUN[You run it]
    D1[JMeter / BlazeMeter / k6 / Locust<br/>on your load generators]
  end
  subgraph REP[Reports]
    E1[Results .jtl · k6 json · Locust csv]
    E2[APM: Datadog · Dynatrace · New Relic<br/>App Insights · Prometheus · CSV]
    E3[Engineer report + stakeholder summary]
  end
  A1 & A2 & A3 & A4 --> B1 --> B2
  A5 --> B3 --> B2
  B2 --> B4 --> C1
  B2 --> C2
  C1 --> D1 --> E1 --> E3
  E2 --> E3
```

## What it does

| Step | What happens |
|---|---|
| **1 · Source** | Two recordings of the same journey by different users (every changing value is then proven dynamic). Or an OpenAPI 3 / Swagger 2 spec, a Postman collection, written steps, plain-English requirements (AI mode), or an existing JMeter plan. |
| **2 · Review** | See every correlation, CSV parameter, assertion and AI call. Edit transactions, think time, SLAs, test data, hosts, and **must contain** checks (fail a 200 response that lacks the expected text). |
| **3 · Workload** | Upload the NFR sheet and/or access logs. Users, pacing and transaction mix are worked out step by step. Choose a closed model (pacing) or an open model (target throughput). Ramp-up and steady state are included. |
| **4 · Export** | Download a zip with scripts for each tool, the CSV and HOW_TO_RUN.md. Every JMeter plan passes a 10-point checkpoint so it opens in the JMeter GUI. |
| **AI app testing** | The script measures **TTFT, time per output token, tokens and tokens/s** itself, so no AI observability tool is needed. JMeter uses a streaming Groovy sampler and Locust reads the stream. k6 cannot read streams, so it reports time to first byte. |
| **Results & reports** | Upload JMeter / k6 / Locust results and give your APM's test window. You get SLA verdicts, a baseline comparison, server-metric correlation, bottleneck hints and two HTML reports. |

### Free rule-based vs AI-assisted

| | Free · rule-based | AI-assisted · your key |
|---|---|---|
| Cost | Free | Your provider's token price (estimated before sending) |
| Data sent anywhere | Nothing | Masked text only, to your provider, after you see it |
| Recordings, specs, Postman, JMX, NFR, logs | ✅ | ✅ (same engine) |
| Plain-English requirements → script | Short step format | ✅ |
| Report wording | Template | Written by the model |
| Measured first-time success | **7/7** on PerfForge's strict test apps | Shown only after `tests/benchmark.py --ai` runs with a key |

Providers: OpenAI, Azure OpenAI, Anthropic Claude, Google Gemini, Ollama (local) and any OpenAI-compatible endpoint.
Keys stay in the browser session and are never saved. Every AI answer is checked and replayed like any other script.

## What it covers, and what it doesn't

| | Covered | Not covered |
|---|---|---|
| Apps | Web, SPA, Android / iOS (HTTP), REST, GraphQL, SOAP, **SAP Fiori / UI5 / OData incl. `$batch`**, AI chatbots, LLM APIs, RAG | SAP GUI (DIAG/RFC), Citrix, thick clients, gRPC, WebSockets, MQTT |
| Tokens | OAuth, JWT, CSRF (HTML, header, SAP `x-csrf-token: Fetch`), cookies, ETag, nonces, idempotency keys | On-device HMAC signing, device attestation, real OTP, CAPTCHA (need test-environment bypasses) |
| Tools | JMeter (checked + replayed), k6 and Locust (run in CI), Gatling Java (generated) | LoadRunner, NeoLoad |
| APM | Datadog, Dynatrace, New Relic, Azure App Insights (Entra ID), Prometheus / Mimir, CSV from any tool | Others via CSV export |

## Run it locally

**Windows:** download the repository zip, unzip it, double-click **`install.bat`** once, then double-click **`run.bat`** each time you use it.
The installer finds or installs Python 3.12 (winget), creates a private `.venv`, installs everything (plus k6 if winget is available)
and opens PerfForge at http://localhost:8501. Behind a company proxy, run `set HTTPS_PROXY=http://proxy:port` first.

**macOS / Linux:** `./install.sh` then `./run.sh`.

Local mode hides the public-demo banner. Uploaded files are processed in memory on your machine.

## Command line and MCP

```bash
python -m mcp_server.cli generate rec_user1.har rec_user2.har --app MyApp --type web --out out
python -m mcp_server.cli export out/WEB_MyApp.jmx --csv out/WEB_MyApp_data.csv --tools k6,locust,gatling
python -m mcp_server.cli workload out/WEB_MyApp.jmx --nfr nfr.xlsx --logs access.log
python -m mcp_server.cli llm https://api.openai.com --style openai --model gpt-4.1-mini --prompts "Hi|Summarise our refund policy"
python -m mcp_server.cli report results.jtl --app MyApp --sla "WEB_MyApp_01_Login=2000" --baseline last_release.jtl
```

The same functions are MCP tools (21 in total, including emulator / simulator recording):
`claude mcp add perfforge -- python -m mcp_server.server`. See `skills/perfforge/SKILL.md`.

## Tests

Every release runs against strict local test apps that fail a naive replay: one-time tokens, CSRF, cookies, signatures,
SAP CSRF and `$batch`, and a streaming LLM chatbot with RAG.

```bash
python tests/test_platform.py     # 5 apps x JMeter/k6/Locust, SAP, AI metrics (incl. real Groovy), specs, workload,
                                  # AI mode (stand-in provider), results, 5 APM connectors, reports, bundle
python tests/benchmark.py         # success rate shown in the app
python tests/test_ui.py           # clicks through every page in Chromium (app running on :8502)
```

Honest limits: JMeter itself is replayed by PerfForge's interpreter and Groovy, not by a JMeter binary, in CI. The Gatling output
is generated, not executed. APM connectors are tested against stand-ins that use each vendor's documented API shape. AI-mode
quality depends on the model you choose.

## Deploy your own demo on Streamlit Community Cloud

1. Push this folder to a new GitHub repository (e.g. `perfforge`).
2. Go to share.streamlit.io → **Create app** → choose the repo, branch `main`, main file `streamlit_app.py`.
3. **Advanced settings** → Python 3.12 → Deploy. `requirements.txt` holds only what the web app needs.

## License

MIT. Built by Sagar Chaudhary.
