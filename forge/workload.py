"""Workload model: NFRs (Excel / CSV) and production logs -> users, pacing, throughput and transaction mix.

The maths, shown to the user step by step:
  journey rate     lambda = target TPS of the first transaction (every iteration starts there), else the highest target
  mix              each transaction runs target_t / lambda times per iteration (>= 1: repeat, < 1: % of iterations)
  iteration time   R = sum over transactions of runs_t x (response time_t + think time_t)
  users (Little)   N = lambda x R x (1 + headroom)              unless the NFR fixes the users
  pacing           every user starts an iteration every N / lambda seconds  -> total rate = lambda
"""
from __future__ import annotations

import copy
import csv
import io
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from difflib import SequenceMatcher

# ------------------------------------------------------------------ NFR sheet
NAME_H = re.compile(r"(transaction|business|scenario|step|process|api|endpoint|name|use ?case|flow)", re.I)
TPS_H = re.compile(r"(tps|per ?sec|/ ?s(ec)?\b|throughput.*s(ec)?)", re.I)
TPH_H = re.compile(r"(tph|per ?h(ou)?r|/ ?h(ou)?r|hourly|peak.?hour)", re.I)
TPM_H = re.compile(r"(tpm|per ?min|/ ?min)", re.I)
SLA_H = re.compile(r"(sla|response|resp|\brt\b|p9\d|9\dth|percentile|latency)", re.I)
ERR_H = re.compile(r"(error|fail)", re.I)
GLOBALS = {"users": re.compile(r"concurrent|users|vusers|virtual", re.I), "duration_s": re.compile(r"duration|steady", re.I),
           "rampup_s": re.compile(r"ramp", re.I), "growth_pct": re.compile(r"growth|headroom|future", re.I)}


def _to_ms(v, header=""):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    s = str(v).strip().lower()
    m = re.match(r"^([\d.]+)\s*(ms|msec|s|sec|secs|seconds|m|min)?$", s)
    if not m:
        return None
    x = float(m.group(1))
    unit = m.group(2) or ("s" if re.search(r"\((s|sec|secs|seconds)\)|\bsec(onds)?\b|in s\b", header, re.I) else "ms")
    return int(x * (1000 if unit in ("s", "sec", "secs", "seconds") else 60000 if unit in ("m", "min") else 1))


def _num(v):
    try:
        f = float(str(v).replace(",", "").strip().rstrip("%"))
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def read_nfr(data: bytes, filename: str) -> dict:
    """Parse an NFR sheet. Returns {"rows": [{name, tps, sla_ms, error_pct}], "globals": {...}, "notes": [...]}"""
    import pandas as pd
    if filename.lower().endswith((".xlsx", ".xlsm", ".xls")):
        sheets = pd.read_excel(io.BytesIO(data), sheet_name=None, header=None, dtype=object)
    else:
        sheets = {"csv": pd.read_csv(io.BytesIO(data), header=None, dtype=object, sep=None, engine="python")}
    rows, glob, notes = [], {}, []
    for sname, df in sheets.items():
        df = df.dropna(how="all").dropna(axis=1, how="all").reset_index(drop=True)
        if df.empty:
            continue
        # header row: the first row with a name-like cell and a rate/SLA-like cell
        hdr_i = None
        for i in range(min(len(df), 15)):
            cells = [str(c) for c in df.iloc[i].tolist() if c is not None and str(c) != "nan"]
            if any(NAME_H.search(c) for c in cells) and any(TPS_H.search(c) or TPH_H.search(c) or TPM_H.search(c) or SLA_H.search(c) for c in cells):
                hdr_i = i
                break
        # key / value globals anywhere ("Concurrent users | 200")
        for i in range(len(df)):
            vals = [c for c in df.iloc[i].tolist() if c is not None and str(c) != "nan"]
            if len(vals) >= 2 and isinstance(vals[0], str):
                for k, rx in GLOBALS.items():
                    if rx.search(vals[0]) and not NAME_H.search(vals[0]) and k not in glob:
                        v = _to_ms(vals[1], vals[0]) if k in ("duration_s", "rampup_s") else _num(vals[1])
                        if v is not None:
                            if k in ("duration_s", "rampup_s"):
                                v = v // 1000 if re.search(r"\bs\b|sec", str(vals[1]) + vals[0], re.I) or v >= 1000 else v * 60
                            glob[k] = int(v)
        if hdr_i is None:
            continue
        headers = [str(c) if c is not None else "" for c in df.iloc[hdr_i].tolist()]
        col = {"name": None, "tps": None, "tph": None, "tpm": None, "sla": None, "err": None}
        for j, h in enumerate(headers):
            if col["name"] is None and NAME_H.search(h) and not (TPS_H.search(h) or SLA_H.search(h)):
                col["name"] = j
            elif col["tph"] is None and TPH_H.search(h):
                col["tph"] = j
            elif col["tpm"] is None and TPM_H.search(h):
                col["tpm"] = j
            elif col["tps"] is None and TPS_H.search(h):
                col["tps"] = j
            elif col["sla"] is None and SLA_H.search(h):
                col["sla"] = j
            elif col["err"] is None and ERR_H.search(h):
                col["err"] = j
        if col["name"] is None:
            continue
        for i in range(hdr_i + 1, len(df)):
            r = df.iloc[i].tolist()
            name = r[col["name"]]
            if name is None or str(name).strip() in ("", "nan"):
                continue
            tps = None
            if col["tps"] is not None and _num(r[col["tps"]]) is not None:
                tps = _num(r[col["tps"]])
            elif col["tph"] is not None and _num(r[col["tph"]]) is not None:
                tps = _num(r[col["tph"]]) / 3600.0
            elif col["tpm"] is not None and _num(r[col["tpm"]]) is not None:
                tps = _num(r[col["tpm"]]) / 60.0
            sla = _to_ms(r[col["sla"]], headers[col["sla"]]) if col["sla"] is not None else None
            err = _num(r[col["err"]]) if col["err"] is not None else None
            rows.append({"name": str(name).strip(), "tps": tps, "sla_ms": sla, "error_pct": err})
        notes.append(f"Sheet '{sname}': {len(rows)} transactions read (columns: " +
                     ", ".join(f"{k}={headers[v]!r}" for k, v in col.items() if v is not None) + ")")
    return {"rows": rows, "globals": glob, "notes": notes}


# ------------------------------------------------------------------ production logs
CLF = re.compile(r'^(?P<ip>\S+) \S+ \S+ \[(?P<ts>[^\]]+)\] "(?P<method>[A-Z]+) (?P<url>\S+)[^"]*" (?P<status>\d{3}) (?P<bytes>\S+)'
                 r'(?: "[^"]*" "[^"]*")?(?: (?P<rt>[\d.]+))?')
ID_SEG = re.compile(r"^(\d+|[0-9a-fA-F-]{16,}|[A-Za-z0-9_-]{24,}|[0-9A-Z]{8,}|.*\d.*\d.*\d.*)$")


def norm_path(path: str) -> str:
    path = (path or "/").split("?")[0].split("#")[0]
    out = []
    for seg in path.split("/"):
        if re.fullmatch(r"([A-Za-z_][\w.]*)\(.+\)", seg):
            seg = re.sub(r"\(.+\)", "({key})", seg)
        elif "${" in seg or (seg and ID_SEG.match(seg)):
            seg = "{id}"
        out.append(seg)
    return "/".join(out) or "/"


def _parse_ts(s):
    s = s.strip()
    for fmt in ("%d/%b/%Y:%H:%M:%S %z", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            d = datetime.strptime(s.replace("Z", "+0000"), fmt)
            return d.replace(tzinfo=d.tzinfo or timezone.utc).timestamp()
        except ValueError:
            continue
    if re.fullmatch(r"\d{10}(\.\d+)?|\d{13}", s):
        x = float(s)
        return x / 1000 if x > 1e12 else x
    return None


def read_logs(text: str) -> dict:
    """Access logs (Apache/Nginx combined + optional response time, IIS W3C, CSV or JSON lines) -> traffic profile."""
    recs = []
    lines = text.splitlines()
    w3c_fields = None
    header = None
    first = next((l for l in lines if l.strip()), "")
    if first.lstrip().startswith("{"):
        for l in lines:
            try:
                j = json.loads(l)
            except ValueError:
                continue
            g = lambda *ks: next((j[k] for k in ks if k in j), None)
            ts = _parse_ts(str(g("timestamp", "@timestamp", "time", "ts", "date") or ""))
            url = g("path", "url", "uri", "request_uri", "request")
            if ts and url:
                if isinstance(url, str) and " " in url:
                    parts = url.split()
                    url = parts[1] if len(parts) > 1 else parts[0]
                rt = g("duration_ms", "response_time_ms", "elapsed_ms", "duration", "response_time", "request_time", "latency")
                recs.append((ts, str(g("method", "verb") or "GET").upper(), url, int(g("status", "status_code") or 0), _rt_ms(rt)))
    elif "," in first and not CLF.match(first) and not first.startswith("#"):
        rd = csv.DictReader(io.StringIO(text))
        for row in rd:
            low = {k.lower().strip(): v for k, v in row.items() if k}
            g = lambda *ks: next((low[k] for k in ks if k in low and low[k] not in (None, "")), None)
            ts = _parse_ts(g("timestamp", "time", "@timestamp", "date", "datetime") or "")
            url = g("path", "url", "uri", "request_uri", "endpoint")
            if ts and url:
                rt = g("duration_ms", "response_time_ms", "elapsed_ms", "duration", "response_time", "elapsed", "time_taken")
                recs.append((ts, (g("method", "verb") or "GET").upper(), url, int(float(g("status", "status_code") or 0)), _rt_ms(rt)))
    else:
        for l in lines:
            if l.startswith("#Fields:"):
                w3c_fields = l[8:].split()
                continue
            if l.startswith("#") or not l.strip():
                continue
            if w3c_fields:
                p = l.split()
                if len(p) != len(w3c_fields):
                    continue
                d = dict(zip(w3c_fields, p))
                ts = _parse_ts(f"{d.get('date', '')} {d.get('time', '')}")
                if ts:
                    recs.append((ts, d.get("cs-method", "GET"), d.get("cs-uri-stem", "/"), int(d.get("sc-status", 0) or 0),
                                 float(d["time-taken"]) if d.get("time-taken", "").replace(".", "").isdigit() else None))
                continue
            m = CLF.match(l)
            if m:
                ts = _parse_ts(m.group("ts"))
                rt = m.group("rt")
                ms = None
                if rt:
                    ms = float(rt) * 1000 if "." in rt else (float(rt) / 1000 if float(rt) > 100000 else float(rt))
                if ts:
                    recs.append((ts, m.group("method"), m.group("url"), int(m.group("status")), ms))
    return profile(recs)


def _rt_ms(v):
    x = _num(v) if v is not None else None
    return x


def profile(recs) -> dict:
    if not recs:
        return {"requests": 0, "endpoints": [], "notes": ["No log lines recognised. Supported: Apache/Nginx combined (+ response time), IIS W3C, CSV or JSON lines with timestamp, method, path, status, duration_ms."]}
    recs.sort()
    t0, t1 = recs[0][0], recs[-1][0]
    per_min = Counter(int(r[0] // 60) for r in recs)
    mins = sorted(per_min)
    best, best_start = 0, mins[0]
    window = 60 if (t1 - t0) >= 3600 else max(1, int((t1 - t0) // 60) + 1)
    for m0 in mins:
        c = sum(per_min.get(m0 + k, 0) for k in range(window))
        if c > best:
            best, best_start = c, m0
    win_s = window * 60
    in_peak = [r for r in recs if best_start * 60 <= r[0] < best_start * 60 + win_s]
    by_ep = defaultdict(list)
    for r in in_peak:
        by_ep[(r[1], norm_path(r[2]))].append(r)
    all_by_ep = Counter((r[1], norm_path(r[2])) for r in recs)
    eps = []
    for (method, path), rs in sorted(by_ep.items(), key=lambda kv: -len(kv[1])):
        rts = sorted(x[4] for x in rs if x[4] is not None)
        p95 = rts[min(len(rts) - 1, int(math.ceil(0.95 * len(rts))) - 1)] if rts else None
        eps.append({"method": method, "path": path, "peak_count": len(rs), "peak_tps": round(len(rs) / win_s, 4),
                    "total": all_by_ep[(method, path)], "p95_ms": round(p95) if p95 is not None else None,
                    "error_pct": round(100.0 * sum(1 for x in rs if x[3] >= 500) / len(rs), 2)})
    return {"requests": len(recs), "from": datetime.fromtimestamp(t0, timezone.utc).isoformat(),
            "to": datetime.fromtimestamp(t1, timezone.utc).isoformat(),
            "peak_window_start": datetime.fromtimestamp(best_start * 60, timezone.utc).isoformat(),
            "peak_window_s": win_s, "peak_tps": round(best / win_s, 3), "endpoints": eps,
            "notes": [f"{len(recs)} requests; busiest {window}-minute window starts {datetime.fromtimestamp(best_start * 60, timezone.utc):%Y-%m-%d %H:%M} UTC "
                      f"with {best} requests ({best / win_s:.2f}/s)."]}


# ------------------------------------------------------------------ matching
def _norm_name(s):
    s = re.sub(r"^(MOB|WEB|API|TX)_[^_]+_\d+_", "", s or "")
    return re.sub(r"[^a-z0-9]", "", s.lower())


def match_nfr(sc, rows):
    """{transaction name: nfr row} by fuzzy name match."""
    out = {}
    for t in sc.transactions:
        tn = _norm_name(t.name)
        best, score = None, 0.0
        for r in rows:
            rn = _norm_name(r["name"])
            s = 1.0 if rn and (rn in tn or tn in rn) else SequenceMatcher(None, tn, rn).ratio()
            if s > score:
                best, score = r, s
        if best and score >= 0.6:
            out[t.name] = dict(best, match=round(score, 2))
    return out


def match_logs(sc, prof):
    """{transaction name: endpoint stats} - the busiest log endpoint among the transaction's requests."""
    eps = {(e["method"], e["path"]): e for e in prof.get("endpoints", [])}
    out = {}
    for t in sc.transactions:
        cands = []
        for r in t.requests:
            key = (r.method, norm_path(r.path))
            if key in eps:
                cands.append(eps[key])
            else:  # tolerate a base path prefix difference
                for (m, p), e in eps.items():
                    if m == r.method and (p.endswith(key[1]) or key[1].endswith(p)) and len(p) > 1:
                        cands.append(e)
        if cands:
            out[t.name] = max(cands, key=lambda e: e["peak_tps"])
    return out


# ------------------------------------------------------------------ model
def build_model(sc, targets: dict, users: int | None = None, duration_s: int = 3600, rampup_s: int | None = None,
                headroom_pct: float = 10.0, growth_pct: float = 0.0, default_resp_ms: int = 500,
                resp_ms: dict | None = None, open_model: bool = False):
    """targets: {transaction name: {"tps": float|None, "sla_ms": int|None}}. Returns (new Scenario, model dict)."""
    sc = copy.deepcopy(sc)
    resp_ms = resp_ms or {}
    g = 1 + growth_pct / 100.0
    tps = {t.name: (targets.get(t.name, {}).get("tps") or 0) * g for t in sc.transactions}
    steps, warnings = [], []
    first = sc.transactions[0].name if sc.transactions else None
    lam = tps.get(first) or max(tps.values() or [0])
    if lam <= 0:
        return sc, {"ok": False, "error": "No target throughput: add TPS / TPH from the NFR sheet or production logs."}
    steps.append(f"Journey rate λ = {lam:.4f} iterations/s ({lam * 3600:.0f}/hour)"
                 + (f" incl. {growth_pct:g}% growth" if growth_pct else "")
                 + (f" - set by the first transaction '{first}'" if tps.get(first) else " - the highest transaction target"))
    rows, R = [], 0.0
    for i, t in enumerate(sc.transactions):
        want = tps[t.name]
        ratio = (want / lam) if want > 0 else 1.0
        if i == 0 and tps.get(first):
            ratio = 1.0
        if ratio >= 1:
            t.repeat, t.percent = max(1, int(round(ratio))), 100.0
            runs = float(t.repeat)
        else:
            t.repeat, t.percent = 1, round(max(0.1, ratio * 100), 2)
            runs = t.percent / 100.0
        sla = targets.get(t.name, {}).get("sla_ms")
        if sla:
            t.sla_ms = int(sla)
        rt = resp_ms.get(t.name) or (sla * 0.6 if sla else default_resp_ms * max(1, len(t.requests)))
        cost = runs * (rt + t.think_ms) / 1000.0
        R += cost
        rows.append({"transaction": t.name, "target_tps": round(want, 4) if want else None, "runs_per_iteration": round(runs, 3),
                     "mix": f"x{t.repeat}" if t.repeat > 1 else (f"{t.percent:g}%" if t.percent < 100 else "every iteration"),
                     "expected_tps": round(lam * runs, 4), "response_ms_used": int(rt), "think_ms": t.think_ms,
                     "sla_ms": t.sla_ms, "seconds_per_iteration": round(cost, 2)})
    steps.append(f"Iteration time R = Σ runs × (response + think) = {R:.2f} s")
    need = lam * R
    if users:
        N = int(users)
        if N < need:
            warnings.append(f"{N} users cannot reach {lam:.3f} iterations/s: each iteration takes ~{R:.1f} s, so at least "
                            f"{math.ceil(need)} users are needed (Little's Law). Increase users or reduce think time.")
        steps.append(f"Users N = {N} (from the NFR). Little's Law minimum would be λ × R = {need:.1f}")
    else:
        N = max(1, int(math.ceil(need * (1 + headroom_pct / 100.0))))
        steps.append(f"Users N = λ × R × (1 + {headroom_pct:g}% headroom) = {lam:.4f} × {R:.2f} × {1 + headroom_pct / 100:.2f} = {N}")
    interval = N / lam
    steps.append(f"Pacing = N / λ = {N} / {lam:.4f} = {interval:.1f} s per iteration per user"
                 + ("" if interval >= R else f"  (shorter than R = {R:.1f} s: users cannot keep up)"))
    sc.users = N
    sc.duration_s = int(duration_s)
    sc.rampup_s = int(rampup_s if rampup_s is not None else min(900, max(60, duration_s // 10)))
    sc.loops = -1
    if open_model:
        sc.target_ipm = round(lam * 60, 3)
        sc.pacing_ms = 0
        steps.append(f"Open model: target throughput {sc.target_ipm:g} iterations/min for the whole test (arrival rate), "
                     f"{N} users available")
    else:
        sc.pacing_ms = int(round(interval * 1000))
        sc.target_ipm = 0
    total_tps = sum(r["expected_tps"] * max(1, len(t.requests)) for r, t in zip(rows, sc.transactions))
    model = {"ok": True, "lambda": lam, "iteration_s": round(R, 2), "users": N, "pacing_s": round(interval, 2),
             "duration_s": sc.duration_s, "rampup_s": sc.rampup_s, "open_model": open_model, "rows": rows, "steps": steps,
             "warnings": warnings, "expected_requests_per_s": round(total_tps, 3)}
    return sc, model
