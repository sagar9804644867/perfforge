"""Test results from any tool -> one model: per-transaction statistics, a time series, LLM metrics and errors.

  JMeter  .jtl / .csv  (CSV format with header; transaction-controller rows, sample_variables columns for LLM metrics)
  k6      --out json=results.json  (NDJSON points)
  Locust  --csv prefix  ->  prefix_stats.csv (+ prefix_stats_history.csv, prefix_failures.csv)
"""
from __future__ import annotations

import csv
import io
import json
import math
from collections import Counter, defaultdict


def pct(values, p):
    if not values:
        return None
    v = sorted(values)
    k = max(0, min(len(v) - 1, int(math.ceil(p / 100.0 * len(v))) - 1))
    return v[k]


def _stats(rts, errors, span_s, kind):
    rts = [x for x in rts if x is not None]
    return {"kind": kind, "count": len(rts), "errors": errors, "error_pct": round(100.0 * errors / len(rts), 2) if rts else 0.0,
            "avg": round(sum(rts) / len(rts), 1) if rts else None, "min": min(rts) if rts else None,
            "p50": pct(rts, 50), "p90": pct(rts, 90), "p95": pct(rts, 95), "p99": pct(rts, 99), "max": max(rts) if rts else None,
            "tps": round(len(rts) / span_s, 4) if span_s else None}


def _series(points, start, end, bucket):
    """points: [(epoch_s, rt_ms, ok)] -> [{t, rps, avg, p95, errors}] per bucket."""
    if not points:
        return []
    b = defaultdict(list)
    for t, rt, ok in points:
        b[int((t - start) // bucket)].append((rt, ok))
    out = []
    for i in range(int((end - start) // bucket) + 1):
        xs = b.get(i, [])
        rts = [x[0] for x in xs if x[0] is not None]
        out.append({"t": start + i * bucket, "rps": round(len(xs) / bucket, 3), "avg": round(sum(rts) / len(rts), 1) if rts else None,
                    "p95": pct(rts, 95), "errors": sum(1 for x in xs if not x[1])})
    return out


def _bucket(span):
    return 1 if span <= 120 else 10 if span <= 1800 else 60


def from_jtl(text: str) -> dict:
    rd = csv.DictReader(io.StringIO(text))
    rows = list(rd)
    if not rows or "elapsed" not in rows[0]:
        raise ValueError("Not a JMeter CSV results file (expected a header with timeStamp, elapsed, label, ...). "
                         "Save results as CSV: jmeter -n -t plan.jmx -l results.jtl")
    tx_labels, req = set(), defaultdict(list)
    for r in rows:
        if (r.get("responseMessage") or "").startswith("Number of samples in transaction"):
            tx_labels.add(r["label"])
    start = min(int(r["timeStamp"]) for r in rows) / 1000.0
    end = max((int(r["timeStamp"]) + int(r["elapsed"])) for r in rows) / 1000.0
    span = max(1.0, end - start)
    labels = defaultdict(lambda: {"rt": [], "err": 0, "pts": []})
    llm = defaultdict(lambda: {"ttft": [], "tpot": [], "tokens": [], "tps": []})
    errs = Counter()
    users = []
    pts = []
    for r in rows:
        ok = (r.get("success") or "true").lower() == "true"
        rt = int(r["elapsed"])
        ts = int(r["timeStamp"]) / 1000.0
        d = labels[r["label"]]
        d["rt"].append(rt)
        d["err"] += 0 if ok else 1
        if r["label"] not in tx_labels:
            pts.append((ts, rt, ok))
        if not ok:
            errs[(r["label"], r.get("responseCode", ""), (r.get("failureMessage") or r.get("responseMessage") or "")[:160])] += 1
        if r.get("allThreads", "").isdigit():
            users.append((ts, int(r["allThreads"])))
        if r.get("llm_tokens") not in (None, ""):
            try:
                llm[r["label"]]["ttft"].append(float(r.get("llm_ttft_ms") or r.get("Latency") or 0))
                llm[r["label"]]["tpot"].append(float(r.get("llm_tpot_ms") or 0))
                llm[r["label"]]["tokens"].append(float(r["llm_tokens"]))
                llm[r["label"]]["tps"].append(float(r.get("llm_tokens_per_s") or 0))
            except ValueError:
                pass
    per = {k: _stats(v["rt"], v["err"], span, "transaction" if k in tx_labels else "request") for k, v in labels.items()}
    return _finish("JMeter", start, end, per, _series(pts, start, end, _bucket(span)), llm, errs, users)


def from_k6(text: str) -> dict:
    groups = defaultdict(lambda: {"rt": [], "err": 0})
    reqs = defaultdict(lambda: {"rt": [], "err": 0})
    llm = defaultdict(lambda: {"ttft": [], "tpot": [], "tokens": [], "tps": []})
    pts, errs, users = [], Counter(), []
    failed_at = {}
    tmin, tmax = None, None
    from datetime import datetime
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if j.get("type") != "Point":
            continue
        m, d = j.get("metric"), j.get("data", {})
        tags = d.get("tags") or {}
        try:
            ts = datetime.fromisoformat(d["time"].replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            continue
        tmin = ts if tmin is None else min(tmin, ts)
        tmax = ts if tmax is None else max(tmax, ts)
        v = d.get("value")
        if m == "http_req_duration":
            name = tags.get("name") or tags.get("url", "?")
            reqs[name]["rt"].append(round(v))
            ok = str(tags.get("expected_response", "true")) == "true"
            reqs[name]["err"] += 0 if ok else 1
            pts.append((ts, round(v), ok))
            if not ok:
                errs[(name, tags.get("status", ""), "unexpected HTTP status")] += 1
        elif m == "group_duration":
            g = (tags.get("group") or "").split("::")[-1]
            if g:
                groups[g]["rt"].append(round(v))
        elif m == "checks" and v == 0:
            name = (tags.get("check") or "").rsplit(" ok", 1)[0]
            g = (tags.get("group") or "").split("::")[-1]
            if g:
                groups[g]["err"] += 1
            if name in reqs:
                failed_at[name] = failed_at.get(name, 0) + 1
            errs[(name or g, "", "check failed (correlation / status / body)")] += 1
        elif m == "vus":
            users.append((ts, int(v)))
        elif m in ("llm_ttfb", "llm_ttft"):
            llm[tags.get("name", "?")]["ttft"].append(v)
        elif m == "llm_tpot":
            llm[tags.get("name", "?")]["tpot"].append(v)
        elif m == "llm_tokens":
            llm[tags.get("name", "?")]["tokens"].append(v)
        elif m == "llm_tokens_per_s":
            llm[tags.get("name", "?")]["tps"].append(v)
    if tmin is None:
        raise ValueError("No k6 data points found. Run k6 with --out json=results.json and upload that file.")
    span = max(1.0, tmax - tmin)
    per = {k: _stats(v["rt"], v["err"], span, "transaction") for k, v in groups.items()}
    for k, v in reqs.items():
        per[k] = _stats(v["rt"], max(v["err"], failed_at.get(k, 0)), span, "request")
    res = _finish("k6", tmin, tmax, per, _series(pts, tmin, tmax, _bucket(span)), llm, errs, users)
    if llm:
        res["notes"].append("k6 cannot read a stream: its LLM 'TTFT' column is time to first BYTE, not first token.")
    return res


def from_locust(stats_csv: str, history_csv: str = "", failures_csv: str = "") -> dict:
    rows = list(csv.DictReader(io.StringIO(stats_csv)))
    if not rows or "Request Count" not in rows[0]:
        raise ValueError("Not a Locust stats file. Run locust with --csv <prefix> and upload <prefix>_stats.csv")
    hist = list(csv.DictReader(io.StringIO(history_csv))) if history_csv.strip() else []
    if hist:
        ts = [int(h["Timestamp"]) for h in hist if h.get("Timestamp", "").isdigit()]
        start, end = (min(ts), max(ts)) if ts else (0, 1)
    else:
        start, end = 0, 1
    span = max(1.0, end - start)
    per, llm = {}, defaultdict(lambda: {"ttft": [], "tpot": [], "tokens": [], "tps": []})
    for r in rows:
        if r["Name"] == "Aggregated":
            continue
        n = int(r["Request Count"] or 0)
        f = int(r["Failure Count"] or 0)
        g = lambda k: float(r[k]) if r.get(k) not in (None, "", "N/A") else None
        if r["Type"] == "LLM":
            kind, label = r["Name"].split(" | ", 1) if " | " in r["Name"] else ("TTFT", r["Name"])
            key = "ttft" if kind == "TTFT" else "tpot"
            llm[label][key] = [g("50%"), g("95%"), g("Average Response Time")]
            if kind == "TTFT" and g("Average Content Size"):
                llm[label]["tokens"] = [g("Average Content Size")]
            continue
        per[r["Name"]] = {"kind": "transaction" if r["Type"] == "TRANSACTION" else "request", "count": n, "errors": f,
                          "error_pct": round(100.0 * f / n, 2) if n else 0.0, "avg": g("Average Response Time"),
                          "min": g("Min Response Time"), "p50": g("50%"), "p90": g("90%"), "p95": g("95%"), "p99": g("99%"),
                          "max": g("Max Response Time"), "tps": round(n / span, 4) if hist else g("Requests/s")}
    series = []
    users = []
    for h in hist:
        if h.get("Name") != "Aggregated" or not h.get("Timestamp", "").isdigit():
            continue
        series.append({"t": int(h["Timestamp"]), "rps": float(h.get("Requests/s") or 0),
                       "avg": float(h["Total Average Response Time"]) if h.get("Total Average Response Time") not in (None, "", "N/A") else None,
                       "p95": float(h["95%"]) if h.get("95%") not in (None, "", "N/A") else None,
                       "errors": float(h.get("Failures/s") or 0)})
        users.append((int(h["Timestamp"]), int(float(h.get("User Count") or 0))))
    errs = Counter()
    for f in csv.DictReader(io.StringIO(failures_csv)) if failures_csv.strip() else []:
        errs[(f.get("Name", ""), "", (f.get("Error") or "")[:160])] += int(f.get("Occurrences") or 1)
    res = _finish("Locust", start, end, per, series, {}, errs, users)
    res["llm"] = {k: {"ttft_p50": (v["ttft"] or [None])[0], "ttft_p95": (v["ttft"] or [None, None])[1],
                      "tpot_avg": (v["tpot"] or [None, None, None])[2], "tokens_avg": (v["tokens"] or [None])[0], "tokens_per_s": None}
                  for k, v in llm.items()}
    return res


def _finish(tool, start, end, per, series, llm, errs, users):
    llm_out = {}
    for k, v in llm.items():
        if not v["ttft"] and not v["tokens"]:
            continue
        llm_out[k] = {"ttft_p50": pct(v["ttft"], 50), "ttft_p95": pct(v["ttft"], 95),
                      "tpot_avg": round(sum(v["tpot"]) / len(v["tpot"]), 1) if v["tpot"] else None,
                      "tokens_avg": round(sum(v["tokens"]) / len(v["tokens"]), 1) if v["tokens"] else None,
                      "tokens_per_s": round(sum(v["tps"]) / len(v["tps"]), 1) if v["tps"] else None}
    tx = {k: s for k, s in per.items() if s["kind"] == "transaction"}
    allreq = [s for s in per.values() if s["kind"] == "request"]
    total = sum(s["count"] for s in allreq)
    errors = sum(s["errors"] for s in allreq)
    return {"tool": tool, "start": start, "end": end, "duration_s": round(end - start, 1), "labels": per, "transactions": tx,
            "requests_total": total, "errors_total": errors, "error_pct": round(100.0 * errors / total, 2) if total else 0.0,
            "throughput_rps": round(total / max(1.0, end - start), 3), "series": series,
            "peak_users": max((u for _, u in users), default=None), "llm": llm_out,
            "top_errors": [{"label": k[0], "code": k[1], "message": k[2], "count": n} for k, n in errs.most_common(10)],
            "notes": []}


def load_results(files: dict) -> dict:
    """files: {filename: text}. Detects the tool from the file names / content."""
    names = list(files)
    stats = next((n for n in names if n.endswith("_stats.csv")), None)
    if stats:
        hist = next((files[n] for n in names if n.endswith("_stats_history.csv")), "")
        fail = next((files[n] for n in names if n.endswith("_failures.csv")), "")
        return from_locust(files[stats], hist, fail)
    for n in names:
        t = files[n]
        head = t[:400]
        if head.lstrip().startswith("{") and '"type"' in head:
            return from_k6(t)
        if "timeStamp" in head and "elapsed" in head:
            return from_jtl(t)
    raise ValueError("Could not recognise the results. Upload a JMeter .jtl (CSV), a k6 --out json file, or Locust *_stats.csv.")


def sla_check(res: dict, targets: dict, percentile: str = "p95", max_error_pct: float = 1.0) -> list:
    """targets: {transaction: {"sla_ms", "tps", "error_pct"}} -> rows with pass/fail per check."""
    rows = []
    for name, s in res["transactions"].items():
        t = targets.get(name, {})
        sla = t.get("sla_ms")
        rt = s.get(percentile)
        rt_ok = None if not sla or rt is None else rt <= sla
        err_lim = t.get("error_pct") if t.get("error_pct") is not None else max_error_pct
        err_ok = s["error_pct"] <= err_lim
        tps_t = t.get("tps")
        tps_ok = None if not tps_t or s.get("tps") is None else s["tps"] >= 0.9 * tps_t
        verdict = "fail" if (rt_ok is False or not err_ok or tps_ok is False) else ("pass" if rt_ok or (rt_ok is None and err_ok) else "pass")
        rows.append({"transaction": name, "percentile": percentile, "response_ms": rt, "sla_ms": sla, "rt_ok": rt_ok,
                     "error_pct": s["error_pct"], "error_limit": err_lim, "err_ok": err_ok, "tps": s.get("tps"),
                     "target_tps": tps_t, "tps_ok": tps_ok, "verdict": verdict, "count": s["count"]})
    return rows


def compare(base: dict, cur: dict, percentile: str = "p95", min_ms: float = 20.0) -> list:
    """Trend per transaction. A change counts only when it is >= 10% slower / 5% faster AND at least min_ms in absolute
    terms - so 2 ms -> 3 ms is 'same', not '+50% slower'."""
    out = []
    for name, s in cur["transactions"].items():
        b = base["transactions"].get(name)
        if not b:
            continue
        x, y = b.get(percentile), s.get(percentile)
        delta = None if not x or y is None else round(100.0 * (y - x) / x, 1)
        out.append({"transaction": name, "baseline": x, "current": y, "change_pct": delta,
                    "trend": None if delta is None else ("same" if abs(y - x) < min_ms else
                                                         "better" if delta <= -5 else "worse" if delta >= 10 else "same"),
                    "baseline_err": b["error_pct"], "current_err": s["error_pct"]})
    return out
