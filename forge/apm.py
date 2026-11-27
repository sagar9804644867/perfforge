"""APM connectors: pull server-side metrics for the test window and line them up with the load test.

Read-only by design: every connector only runs queries. Keys are used for the call and never stored.
  Datadog      metrics query API (v1)            DD-API-KEY + DD-APPLICATION-KEY
  Dynatrace    metrics API v2                     Api-Token with metrics.read
  New Relic    NerdGraph NRQL                     User API key
  App Insights query API (KQL)                    Microsoft Entra ID bearer token or service principal
                                                   (API keys for querying were retired on 30 Sep 2026)
  Prometheus   query_range (also Grafana Mimir / Thanos / VictoriaMetrics)
  CSV          any APM export: timestamp + one column per metric, or timestamp,metric,value
"""
from __future__ import annotations

import csv
import io
import math
from datetime import datetime, timezone

PRESETS = {
    "datadog": {"CPU % (avg)": "avg:system.cpu.user{*}", "Memory used % ": "avg:system.mem.pct_usable{*}",
                "Requests/s": "sum:trace.http.request.hits{*}.as_rate()", "Errors/s": "sum:trace.http.request.errors{*}.as_rate()",
                "Latency p95 (s)": "p95:trace.http.request{*}", "GPU utilisation %": "avg:nvidia.gpu.utilization{*}"},
    "dynatrace": {"CPU %": "builtin:host.cpu.usage", "Memory %": "builtin:host.mem.usage",
                  "Service response time (us)": "builtin:service.response.time:percentile(95)",
                  "Failure rate %": "builtin:service.errors.total.rate", "Requests": "builtin:service.requestCount.total"},
    "newrelic": {"CPU %": "SELECT average(cpuPercent) FROM SystemSample",
                 "Memory %": "SELECT average(memoryUsedPercent) FROM SystemSample",
                 "Response time p95 (s)": "SELECT percentile(duration, 95) FROM Transaction",
                 "Throughput": "SELECT rate(count(*), 1 minute) FROM Transaction",
                 "Error rate %": "SELECT percentage(count(*), WHERE error IS true) FROM Transaction"},
    "appinsights": {"Request duration p95 (ms)": "requests | summarize value=percentile(duration,95) by bin(timestamp, 1m)",
                    "Requests/min": "requests | summarize value=count() by bin(timestamp, 1m)",
                    "Failed requests/min": "requests | where success == false | summarize value=count() by bin(timestamp, 1m)",
                    "Dependency p95 (ms)": "dependencies | summarize value=percentile(duration,95) by bin(timestamp, 1m)",
                    "CPU %": "performanceCounters | where name == '% Processor Time' | summarize value=avg(value) by bin(timestamp, 1m)"},
    "prometheus": {"CPU %": "100 * (1 - avg(rate(node_cpu_seconds_total{mode=\"idle\"}[1m])))",
                   "Memory %": "100 * (1 - avg(node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes))",
                   "HTTP p95 (s)": "histogram_quantile(0.95, sum(rate(http_server_requests_seconds_bucket[1m])) by (le))",
                   "GPU utilisation %": "avg(DCGM_FI_DEV_GPU_UTIL)", "GPU memory used (MiB)": "avg(DCGM_FI_DEV_FB_USED)",
                   "vLLM queue (waiting requests)": "sum(vllm:num_requests_waiting)",
                   "vLLM time to first token p95 (s)": "histogram_quantile(0.95, sum(rate(vllm:time_to_first_token_seconds_bucket[1m])) by (le))"},
}


class APMError(Exception):
    pass


def _req(method, url, **kw):
    import requests
    try:
        r = requests.request(method, url, timeout=60, **kw)
    except requests.RequestException as ex:
        raise APMError(f"could not reach {url.split('?')[0]}: {ex}")
    if r.status_code >= 400:
        raise APMError(f"HTTP {r.status_code} from {url.split('?')[0]}: {r.text[:300]}")
    try:
        return r.json()
    except ValueError:
        raise APMError("the APM did not return JSON")


def datadog(site: str, api_key: str, app_key: str, query: str, start: float, end: float):
    base = site if site.startswith("http") else f"https://api.{site or 'datadoghq.com'}"
    j = _req("GET", f"{base.rstrip('/')}/api/v1/query", params={"from": int(start), "to": int(end), "query": query},
             headers={"DD-API-KEY": api_key, "DD-APPLICATION-KEY": app_key})
    out = {}
    for s in j.get("series", []):
        name = s.get("scope") or s.get("metric") or query
        out[name] = [(p[0] / 1000.0, p[1]) for p in s.get("pointlist", []) if p[1] is not None]
    return out


def dynatrace(env_url: str, token: str, selector: str, start: float, end: float):
    j = _req("GET", f"{env_url.rstrip('/')}/api/v2/metrics/query",
             params={"metricSelector": selector, "from": int(start * 1000), "to": int(end * 1000), "resolution": "1m"},
             headers={"Authorization": f"Api-Token {token}"})
    out = {}
    for res in j.get("result", []):
        for d in res.get("data", []):
            name = res.get("metricId", selector) + (" " + ",".join(d.get("dimensions", [])) if d.get("dimensions") else "")
            out[name] = [(t / 1000.0, v) for t, v in zip(d.get("timestamps", []), d.get("values", [])) if v is not None]
    return out


def newrelic(api_key: str, account_id: str, nrql: str, start: float, end: float, region: str = "US", base: str = ""):
    url = (base.rstrip("/") + "/graphql") if base else \
        ("https://api.eu.newrelic.com/graphql" if region.upper() == "EU" else "https://api.newrelic.com/graphql")
    q = nrql.strip()
    if "TIMESERIES" not in q.upper():
        q += " TIMESERIES 1 minute"
    q += f" SINCE {int(start)} UNTIL {int(end)}"
    gql = {"query": "query($id: Int!, $q: Nrql!) { actor { account(id: $id) { nrql(query: $q) { results } } } }",
           "variables": {"id": int(account_id), "q": q}}
    j = _req("POST", url, json=gql, headers={"API-Key": api_key, "Content-Type": "application/json"})
    if j.get("errors"):
        raise APMError(str(j["errors"])[:300])
    rows = j["data"]["actor"]["account"]["nrql"]["results"]
    out = {}
    for r in rows:
        t = r.get("beginTimeSeconds")
        for k, v in r.items():
            if k in ("beginTimeSeconds", "endTimeSeconds", "facet") or not isinstance(v, (int, float)):
                if isinstance(v, dict):  # percentile(...) returns {"95": value}
                    for kk, vv in v.items():
                        out.setdefault(f"{k} {kk}", []).append((t, vv))
                continue
            out.setdefault(k, []).append((t, v))
    return out


def entra_token(tenant: str, client_id: str, client_secret: str, resource: str = "https://api.applicationinsights.io") -> str:
    j = _req("POST", f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
             data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret,
                   "scope": resource.rstrip("/") + "/.default"})
    return j["access_token"]


def appinsights(app_id: str, bearer: str, kql: str, start: float, end: float, base: str = "https://api.applicationinsights.io"):
    ts = f"{datetime.fromtimestamp(start, timezone.utc):%Y-%m-%dT%H:%M:%SZ}/{datetime.fromtimestamp(end, timezone.utc):%Y-%m-%dT%H:%M:%SZ}"
    j = _req("POST", f"{base.rstrip('/')}/v1/apps/{app_id}/query", json={"query": kql, "timespan": ts},
             headers={"Authorization": f"Bearer {bearer}", "Content-Type": "application/json"})
    out = {}
    for tbl in j.get("tables", []):
        cols = [c["name"] for c in tbl.get("columns", [])]
        ti = next((i for i, c in enumerate(cols) if c in ("timestamp", "TimeGenerated")), None)
        vi = [i for i, c in enumerate(cols) if c not in ("timestamp", "TimeGenerated")]
        for row in tbl.get("rows", []):
            t = datetime.fromisoformat(str(row[ti]).replace("Z", "+00:00")).timestamp() if ti is not None else start
            for i in vi:
                if isinstance(row[i], (int, float)):
                    out.setdefault(cols[i], []).append((t, row[i]))
    return out


def prometheus(base: str, query: str, start: float, end: float, token: str = "", step: int = 60):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    j = _req("GET", f"{base.rstrip('/')}/api/v1/query_range",
             params={"query": query, "start": int(start), "end": int(end), "step": step}, headers=headers)
    out = {}
    for s in j.get("data", {}).get("result", []):
        lab = ",".join(f"{k}={v}" for k, v in s.get("metric", {}).items() if k != "__name__") or query
        out[lab] = [(float(t), float(v)) for t, v in s.get("values", []) if v not in ("NaN", "+Inf", "-Inf")]
    return out


def from_csv(text: str):
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return {}
    h = [c.strip().lower() for c in rows[0]]
    from forge.workload import _parse_ts
    out = {}
    if h[:3] == ["timestamp", "metric", "value"]:
        for r in rows[1:]:
            t = _parse_ts(r[0])
            try:
                out.setdefault(r[1], []).append((t, float(r[2])))
            except ValueError:
                continue
        return out
    for r in rows[1:]:
        t = _parse_ts(r[0])
        if t is None:
            continue
        for name, v in zip(rows[0][1:], r[1:]):
            try:
                out.setdefault(name, []).append((t, float(v)))
            except ValueError:
                continue
    return out


# ------------------------------------------------------------------ analysis
def _at(series, t, tol):
    best = None
    for ts, v in series:
        d = abs(ts - t)
        if d <= tol and (best is None or d < best[0]):
            best = (d, v)
    return None if best is None else best[1]


def correlate(results: dict, metrics: dict) -> list:
    """Pearson correlation of each APM metric with the test's p95 response time over the same minutes."""
    rt = [(p["t"], p["p95"]) for p in results.get("series", []) if p.get("p95") is not None]
    out = []
    if len(rt) < 3:
        return out
    tol = max(30, (rt[1][0] - rt[0][0]) if len(rt) > 1 else 60)
    for name, s in metrics.items():
        pairs = [(v, _at(s, t, tol)) for t, v in rt]
        pairs = [(a, b) for a, b in pairs if b is not None]
        if len(pairs) < 3:
            continue
        xs, ys = [a for a, _ in pairs], [b for _, b in pairs]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
        sy = math.sqrt(sum((y - my) ** 2 for y in ys))
        r = None if not sx or not sy else sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)
        vals = [v for _, v in s]
        out.append({"metric": name, "r": None if r is None else round(r, 2), "max": round(max(vals), 2) if vals else None,
                    "avg": round(sum(vals) / len(vals), 2) if vals else None, "points": len(pairs)})
    out.sort(key=lambda x: -(abs(x["r"]) if x["r"] is not None else 0))
    return out


def bottleneck_hints(results: dict, metrics: dict, corr: list) -> list:
    hints = []
    for c in corr:
        n = c["metric"].lower()
        if c["r"] is not None and c["r"] >= 0.7:
            what = "CPU" if "cpu" in n else "memory" if "mem" in n else "GPU" if "gpu" in n else "queue" if "queue" in n or "waiting" in n else c["metric"]
            hints.append(f"Response time rises with {what} (correlation {c['r']}, peak {c['max']}). "
                         f"{'Likely saturation - check capacity / scaling.' if ('cpu' in n or 'gpu' in n or 'mem' in n) else 'Look at this component first.'}")
        if ("cpu" in n or "gpu" in n) and c["max"] is not None and c["max"] >= 85:
            hints.append(f"{c['metric']} reached {c['max']}% - above the usual 80-85% comfort limit.")
    s = [p for p in results.get("series", []) if p.get("p95") is not None]
    if len(s) >= 6:
        third = len(s) // 3
        a = sum(p["p95"] for p in s[:third]) / third
        b = sum(p["p95"] for p in s[-third:]) / third
        if a and b > 1.5 * a:
            hints.append(f"p95 response time grew from {a:.0f} ms (first third of the test) to {b:.0f} ms (last third) - "
                         "degradation under sustained load (memory leak, queue build-up or connection pool exhaustion).")
    if results.get("error_pct", 0) > 1:
        top = results["top_errors"][0] if results.get("top_errors") else None
        hints.append(f"Error rate {results['error_pct']}% is above 1%." + (f" Most common: {top['label']} - {top['message']} ({top['count']}x)." if top else ""))
    for k, v in (results.get("llm") or {}).items():
        if v.get("ttft_p95") and v.get("ttft_p50") and v["ttft_p95"] > 3 * v["ttft_p50"]:
            hints.append(f"{k}: TTFT p95 ({v['ttft_p95']:.0f} ms) is over 3x the median - requests are queueing for the model.")
    return hints
