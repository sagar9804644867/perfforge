"""Two self-contained HTML reports from one test: engineers (full technical detail) and stakeholders (verdict + comparison).

Charts are inline SVG (one measure per chart, no dual axes), recessive grid, hover tooltips, light and dark themes.
Colours: categorical slots 1-3 of the PerfForge chart palette; status colours only for pass / risk / fail, always with
an icon and a word.
"""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone

E = html.escape

CSS = """
:root{color-scheme:light;--surface:#ffffff;--page:#f6f7f9;--ink:#191919;--ink2:#666666;--grid:#e7e7e7;--line:#dfe3ea;
--s1:#257de0;--s2:#f47230;--s3:#00b894;--good:#0aac23;--warn:#fbb315;--bad:#dc3c3d;--chip:#eef3fb}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])){color-scheme:dark;--surface:#191919;--page:#111214;
--ink:#efefef;--ink2:#9c9c9c;--grid:#303030;--line:#2c2f36;--s1:#338ced;--s2:#e76624;--s3:#00a888;--chip:#1f2735}}
:root[data-theme="dark"]{color-scheme:dark;--surface:#191919;--page:#111214;--ink:#efefef;--ink2:#9c9c9c;--grid:#303030;
--line:#2c2f36;--s1:#338ced;--s2:#e76624;--s3:#00a888;--chip:#1f2735}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);font:15px/1.55 Inter,"Segoe UI",system-ui,sans-serif}
.wrap{max-width:1120px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:28px;margin:0 0 4px;letter-spacing:-.3px}h2{font-size:19px;margin:34px 0 10px}h3{font-size:15px;margin:0 0 8px}
.sub{color:var(--ink2)}.card{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin:12px 0}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}.kpi{background:var(--surface);border:1px solid var(--line);
border-radius:14px;padding:14px 16px}.kpi b{display:block;font-size:26px;letter-spacing:-.5px}.kpi span{color:var(--ink2);font-size:13px}
table{width:100%;border-collapse:collapse;font-size:13.5px}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--ink2);font-weight:600;font-size:12.5px;text-transform:uppercase;letter-spacing:.3px}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
.st{display:inline-flex;align-items:center;gap:6px;font-weight:600}.st i{font-style:normal;display:inline-grid;place-items:center;width:18px;height:18px;
border-radius:50%;color:#fff;font-size:11px}.st.good i{background:var(--good)}.st.warn i{background:var(--warn);color:#191919}.st.bad i{background:var(--bad)}
.verdict{display:flex;gap:16px;align-items:center;border-radius:16px;padding:20px 22px;background:var(--surface);border:2px solid var(--line)}
.verdict .big{font-size:24px;font-weight:700}.verdict.good{border-color:var(--good)}.verdict.warn{border-color:var(--warn)}.verdict.bad{border-color:var(--bad)}
.verdict .dot{width:46px;height:46px;border-radius:50%;display:grid;place-items:center;color:#fff;font-size:24px;font-weight:700;flex:none}
.verdict.good .dot{background:var(--good)}.verdict.warn .dot{background:var(--warn);color:#191919}.verdict.bad .dot{background:var(--bad)}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(480px,1fr));gap:12px}
.chart{position:relative}.chart svg{width:100%;height:auto;display:block}.tip{position:absolute;pointer-events:none;background:var(--surface);
border:1px solid var(--line);border-radius:8px;padding:6px 9px;font-size:12.5px;box-shadow:0 4px 16px rgba(0,0,0,.12);display:none;white-space:nowrap}
.chip{display:inline-block;background:var(--chip);border-radius:999px;padding:2px 10px;font-size:12.5px;margin:2px 4px 2px 0}
ul.hints li{margin:6px 0}.muted{color:var(--ink2);font-size:13px}.prose p{margin:8px 0}
@media print{body{background:#fff}.card,.kpi{break-inside:avoid}}
"""

TIP_JS = """
document.querySelectorAll('.chart').forEach(function(c){var svg=c.querySelector('svg'),tip=c.querySelector('.tip');
if(!svg||!tip)return;var d=JSON.parse(c.getAttribute('data-pts')||'[]'),u=c.getAttribute('data-unit')||'';
var cross=svg.querySelector('.cross'),dot=svg.querySelector('.hdot');
svg.addEventListener('mousemove',function(e){if(!d.length)return;var r=svg.getBoundingClientRect(),vb=svg.viewBox.baseVal;
var x=(e.clientX-r.left)*vb.width/r.width,best=d[0];d.forEach(function(p){if(Math.abs(p[0]-x)<Math.abs(best[0]-x))best=p});
if(cross){cross.setAttribute('x1',best[0]);cross.setAttribute('x2',best[0]);cross.style.display='block'}
if(dot){dot.setAttribute('cx',best[0]);dot.setAttribute('cy',best[1]);dot.style.display='block'}
tip.textContent=best[2]+'  ·  '+best[3]+(u?' '+u:'');tip.style.display='block';
tip.style.left=Math.min(r.width-150,(best[0]*r.width/vb.width)+10)+'px';tip.style.top=(best[1]*r.height/vb.height-34)+'px'});
svg.addEventListener('mouseleave',function(){tip.style.display='none';if(cross)cross.style.display='none';if(dot)dot.style.display='none'})});
"""


def _fmt(v, nd=0):
    if v is None:
        return "-"
    if isinstance(v, float) and nd == 0:
        return f"{v:,.0f}"
    return f"{v:,.{nd}f}" if isinstance(v, (int, float)) else E(str(v))


def _nice_max(v):
    if v <= 0:
        return 1
    import math
    e = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * e:
            return m * e
    return 10 * e


def line_chart(points, title, unit, color="--s1", t0=None, w=720, h=230, ref=None, ref_label=""):
    """points: [(epoch_s, value)]. One series, one axis. ref: optional horizontal threshold (SLA)."""
    pts = [(t, v) for t, v in points if v is not None]
    if len(pts) < 2:
        return f'<div class="card"><h3>{E(title)}</h3><p class="muted">Not enough data points.</p></div>'
    L, R_, T, B = 52, 14, 14, 30
    t0 = t0 if t0 is not None else pts[0][0]
    xs = [t - t0 for t, _ in pts]
    xmax = max(xs) or 1
    ymax = _nice_max(max([v for _, v in pts] + ([ref] if ref else [])) * 1.08)
    X = lambda x: L + (w - L - R_) * x / xmax
    Y = lambda y: T + (h - T - B) * (1 - y / ymax)
    g = []
    for i in range(5):
        yv = ymax * i / 4
        g.append(f'<line x1="{L}" x2="{w - R_}" y1="{Y(yv):.1f}" y2="{Y(yv):.1f}" stroke="var(--grid)" stroke-width="1"/>'
                 f'<text x="{L - 8}" y="{Y(yv) + 4:.1f}" text-anchor="end" font-size="11" fill="var(--ink2)">{yv:g}</text>')
    for i in range(5):
        xv = xmax * i / 4
        g.append(f'<text x="{X(xv):.1f}" y="{h - 9}" text-anchor="middle" font-size="11" fill="var(--ink2)">{int(xv // 60)}:{int(xv % 60):02d}</text>')
    path = " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(v):.1f}" for i, (x, (_, v)) in enumerate(zip(xs, pts)))
    refl = ""
    if ref:
        refl = (f'<line x1="{L}" x2="{w - R_}" y1="{Y(ref):.1f}" y2="{Y(ref):.1f}" stroke="var(--ink2)" stroke-width="1.5" stroke-dasharray="5 4"/>'
                f'<text x="{w - R_}" y="{Y(ref) - 5:.1f}" text-anchor="end" font-size="11" fill="var(--ink2)">{E(ref_label)}</text>')
    data = [[round(X(x), 1), round(Y(v), 1), f"{int(x // 60)}:{int(x % 60):02d}", round(v, 1)] for x, (_, v) in zip(xs, pts)]
    svg = (f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{E(title)}">{"".join(g)}{refl}'
           f'<line class="cross" x1="0" x2="0" y1="{T}" y2="{h - B}" stroke="var(--ink2)" stroke-width="1" style="display:none"/>'
           f'<path d="{path}" fill="none" stroke="var({color})" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>'
           f'<circle class="hdot" r="5" fill="var({color})" stroke="var(--surface)" stroke-width="2" style="display:none"/></svg>')
    return (f'<div class="card"><h3>{E(title)}</h3><div class="chart" data-unit="{E(unit)}" data-pts=\'{json.dumps(data)}\'>'
            f'{svg}<div class="tip"></div></div><div class="muted">x: minutes:seconds from test start' + (f' · y: {E(unit)}' if unit else '') + '</div></div>')


def bar_chart(rows, title, unit, w=720):
    """rows: [(label, value, target or None)]. Horizontal bars, 4px rounded ends, target as a tick."""
    rows = [r for r in rows if r[1] is not None]
    if not rows:
        return ""
    bh, gap, L, R_ = 22, 10, 260, 60
    h = len(rows) * (bh + gap) + 34
    vmax = _nice_max(max([r[1] for r in rows] + [r[2] or 0 for r in rows]) * 1.05)
    X = lambda v: L + (w - L - R_) * v / vmax
    parts = []
    for i in range(5):
        xv = vmax * i / 4
        parts.append(f'<line x1="{X(xv):.1f}" x2="{X(xv):.1f}" y1="4" y2="{h - 24}" stroke="var(--grid)"/>'
                     f'<text x="{X(xv):.1f}" y="{h - 8}" text-anchor="middle" font-size="11" fill="var(--ink2)">{xv:g}</text>')
    for i, (lab, v, tgt) in enumerate(rows):
        y = 6 + i * (bh + gap)
        short = lab if len(lab) <= 34 else lab[:16] + "…" + lab[-16:]
        over = tgt is not None and v > tgt
        parts.append(f'<text x="{L - 10}" y="{y + bh / 2 + 4}" text-anchor="end" font-size="12" fill="var(--ink)">{E(short)}</text>'
                     f'<rect x="{L}" y="{y}" width="{max(2, X(v) - L):.1f}" height="{bh}" rx="4" fill="var(--s1)"><title>{E(lab)}: {v:g} {E(unit)}</title></rect>'
                     f'<text x="{X(v) + 6:.1f}" y="{y + bh / 2 + 4}" font-size="12" fill="var(--ink)">{v:g}{" ⚠" if over else ""}</text>')
        if tgt:
            parts.append(f'<line x1="{X(tgt):.1f}" x2="{X(tgt):.1f}" y1="{y - 3}" y2="{y + bh + 3}" stroke="var(--ink)" stroke-width="2.5"><title>target {tgt:g}</title></line>')
    return (f'<div class="card"><h3>{E(title)}</h3><svg viewBox="0 0 {w} {h}" role="img" aria-label="{E(title)}">{"".join(parts)}</svg>'
            f'<div class="muted">bars: measured ({E(unit)}) · black tick: target / SLA</div></div>')


def _st(ok, good="Pass", bad="Fail", warn=None):
    if ok is None:
        return '<span class="muted">no target</span>'
    if warn:
        return f'<span class="st warn"><i>!</i>{E(warn)}</span>'
    return f'<span class="st good"><i>✓</i>{good}</span>' if ok else f'<span class="st bad"><i>✕</i>{bad}</span>'


def _page(title, body):
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{E(title)}</title><style>{CSS}</style></head><body><div class="wrap">{body}'
            f'<p class="muted" style="margin-top:40px">Generated by PerfForge · {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC</p></div>'
            f'<script>{TIP_JS}</script></body></html>')


def verdict(sla_rows, hints):
    if any(r["verdict"] == "fail" for r in sla_rows):
        return "bad", "Not ready", "One or more business transactions missed their target."
    near = [r for r in sla_rows if r["sla_ms"] and r["response_ms"] and r["response_ms"] > 0.9 * r["sla_ms"]]
    if near or hints:
        return "warn", "Ready with risks", "All targets met, but some are close to the limit or a risk was found."
    return "good", "Ready", "All business transactions met their targets."


def _when(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts and ts > 1e9 else "-"


def engineer_report(app, res, sla_rows, apm_metrics=None, corr=None, hints=None, workload=None, baseline_rows=None, narrative=""):
    apm_metrics, corr, hints = apm_metrics or {}, corr or [], hints or []
    t0 = res["start"]
    b = [f'<h1>{E(app)} · performance test - engineering report</h1>'
         f'<div class="sub">{E(res["tool"])} results · {_when(res["start"])} · {res["duration_s"]:.0f} s · peak users {_fmt(res.get("peak_users"))}</div>']
    b.append('<div class="kpis" style="margin-top:16px">' + "".join(
        f'<div class="kpi"><b>{v}</b><span>{k}</span></div>' for k, v in (
            ("requests", _fmt(res["requests_total"])), ("throughput (req/s)", _fmt(res["throughput_rps"], 2)),
            ("error rate", f'{res["error_pct"]:.2f}%'), ("transactions passing SLA", f'{sum(1 for r in sla_rows if r["verdict"] == "pass")}/{len(sla_rows)}'))) + "</div>")
    if narrative:
        b.append(f'<div class="card prose"><h3>Analysis</h3>{"".join("<p>" + E(p) + "</p>" for p in narrative.split(chr(10)) if p.strip())}</div>')
    if hints:
        b.append('<div class="card"><h3>Findings and bottleneck hints</h3><ul class="hints">' + "".join(f"<li>{E(h)}</li>" for h in hints) + "</ul></div>")
    b.append("<h2>Response time and throughput</h2><div class='grid2'>")
    b.append(line_chart([(p["t"], p.get("p95")) for p in res["series"]], "p95 response time (all requests)", "ms", "--s1", t0))
    b.append(line_chart([(p["t"], p.get("rps")) for p in res["series"]], "Throughput", "requests/s", "--s2", t0))
    if any(p.get("errors") for p in res["series"]):
        b.append(line_chart([(p["t"], p.get("errors")) for p in res["series"]], "Errors per interval", "errors", "--s3", t0))
    b.append("</div>")
    b.append("<h2>Transactions</h2>")
    b.append(bar_chart([(r["transaction"], r["response_ms"], r["sla_ms"]) for r in sla_rows], f"{sla_rows[0]['percentile'] if sla_rows else 'p95'} response time vs SLA", "ms"))
    t = ["<div class='card'><table><tr><th>Transaction</th><th class=n>Count</th><th class=n>Avg</th><th class=n>p50</th><th class=n>p90</th>"
         "<th class=n>p95</th><th class=n>p99</th><th class=n>Max</th><th class=n>TPS</th><th class=n>Errors</th><th>SLA</th><th>Errors ok</th><th>TPS ok</th></tr>"]
    for r in sla_rows:
        s = res["transactions"][r["transaction"]]
        t.append(f"<tr><td>{E(r['transaction'])}</td><td class=n>{_fmt(s['count'])}</td><td class=n>{_fmt(s['avg'])}</td><td class=n>{_fmt(s['p50'])}</td>"
                 f"<td class=n>{_fmt(s['p90'])}</td><td class=n>{_fmt(s['p95'])}</td><td class=n>{_fmt(s['p99'])}</td><td class=n>{_fmt(s['max'])}</td>"
                 f"<td class=n>{_fmt(s['tps'], 3)}</td><td class=n>{s['error_pct']:.2f}%</td><td>{_st(r['rt_ok'])}" + (f" <span class=muted>{_fmt(r['sla_ms'])} ms</span>" if r["sla_ms"] else "") +
                 f"</td><td>{_st(r['err_ok'])}</td><td>{_st(r['tps_ok'])}</td></tr>")
    t.append("</table><p class='muted'>Times in ms. SLA is checked on " + E(sla_rows[0]["percentile"] if sla_rows else "p95") +
             "; throughput passes at 90% of target or more.</p></div>")
    b.append("".join(t))
    reqs = {k: v for k, v in res["labels"].items() if v["kind"] == "request"}
    if reqs:
        b.append("<h2>Requests</h2><div class='card'><table><tr><th>Request</th><th class=n>Count</th><th class=n>Avg</th><th class=n>p95</th><th class=n>Max</th><th class=n>Errors</th></tr>" +
                 "".join(f"<tr><td>{E(k)}</td><td class=n>{_fmt(v['count'])}</td><td class=n>{_fmt(v['avg'])}</td><td class=n>{_fmt(v['p95'])}</td>"
                         f"<td class=n>{_fmt(v['max'])}</td><td class=n>{v['error_pct']:.2f}%</td></tr>" for k, v in sorted(reqs.items())) + "</table></div>")
    if res.get("llm"):
        b.append("<h2>AI / LLM metrics</h2><div class='card'><table><tr><th>LLM call</th><th class=n>TTFT p50 (ms)</th><th class=n>TTFT p95 (ms)</th>"
                 "<th class=n>TPOT avg (ms/token)</th><th class=n>Output tokens avg</th><th class=n>Tokens/s</th></tr>" +
                 "".join(f"<tr><td>{E(k)}</td><td class=n>{_fmt(v['ttft_p50'])}</td><td class=n>{_fmt(v['ttft_p95'])}</td><td class=n>{_fmt(v['tpot_avg'], 1)}</td>"
                         f"<td class=n>{_fmt(v['tokens_avg'], 1)}</td><td class=n>{_fmt(v['tokens_per_s'], 1)}</td></tr>" for k, v in res["llm"].items()) +
                 "</table><p class='muted'>TTFT = time to first token, TPOT = time per output token after the first. Measured by the script itself - no APM needed. "
                 + E(" ".join(res.get("notes", []))) + "</p></div>")
    if apm_metrics:
        b.append("<h2>Server side (APM)</h2><div class='grid2'>")
        for i, (name, series) in enumerate(list(apm_metrics.items())[:8]):
            b.append(line_chart(series, name, "", ("--s1", "--s2", "--s3")[i % 3], t0))
        b.append("</div>")
        if corr:
            b.append("<div class='card'><h3>How server metrics move with response time</h3><table><tr><th>Metric</th><th class=n>Correlation with p95</th>"
                     "<th class=n>Average</th><th class=n>Peak</th></tr>" + "".join(
                         f"<tr><td>{E(c['metric'])}</td><td class=n>{_fmt(c['r'], 2)}</td><td class=n>{_fmt(c['avg'], 1)}</td><td class=n>{_fmt(c['max'], 1)}</td></tr>" for c in corr) +
                     "</table><p class='muted'>Correlation from -1 to 1 over the same minutes; 0.7 or more means the metric rises with response time.</p></div>")
    if res.get("top_errors"):
        b.append("<h2>Errors</h2><div class='card'><table><tr><th>Where</th><th>Code</th><th>Message</th><th class=n>Count</th></tr>" + "".join(
            f"<tr><td>{E(e['label'])}</td><td>{E(str(e['code']))}</td><td>{E(e['message'])}</td><td class=n>{e['count']}</td></tr>" for e in res["top_errors"]) + "</table></div>")
    if baseline_rows:
        b.append(_compare_table(baseline_rows))
    if workload and workload.get("ok"):
        b.append("<h2>Workload model used</h2><div class='card'><ul>" + "".join(f"<li>{E(s)}</li>" for s in workload["steps"]) + "</ul></div>")
    return _page(f"{app} - engineering report", "".join(b))


def _compare_table(rows, plain=False):
    def tr(r):
        st = {"better": '<span class="st good"><i>↓</i>Faster</span>', "worse": '<span class="st bad"><i>↑</i>Slower</span>',
              "same": '<span class="muted">About the same</span>'}.get(r["trend"], "-")
        ch = "-" if r["change_pct"] is None else f"{r['change_pct']:+.1f}%"
        return (f"<tr><td>{E(_plain(r['transaction']) if plain else r['transaction'])}</td><td class=n>{_fmt(r['baseline'])}</td><td class=n>{_fmt(r['current'])}</td>"
                f"<td class=n>{ch}</td><td>{st}</td></tr>")
    return ("<h2>Compared with the previous run</h2><div class='card'><table><tr><th>Transaction</th><th class=n>Before (ms)</th><th class=n>Now (ms)</th>"
            "<th class=n>Change</th><th></th></tr>" + "".join(tr(r) for r in rows) + "</table></div>")


def stakeholder_report(app, res, sla_rows, hints=None, baseline_rows=None, narrative="", targets_note=""):
    hints = hints or []
    cls, word, line = verdict(sla_rows, hints)
    icon = {"good": "✓", "warn": "!", "bad": "✕"}[cls]
    met = sum(1 for r in sla_rows if r["verdict"] == "pass")
    b = [f'<h1>{E(app)} · performance test summary</h1><div class="sub">Tested {_when(res["start"])} for {_dur(res["duration_s"])}'
         f'{" with up to " + str(res["peak_users"]) + " simultaneous users" if res.get("peak_users") else ""}.</div>',
         f'<div class="verdict {cls}" style="margin-top:18px"><div class="dot">{icon}</div><div><div class="big">{word}</div><div>{E(line)}</div></div></div>',
         '<div class="kpis" style="margin-top:14px">'
         f'<div class="kpi"><b>{met} of {len(sla_rows)}</b><span>business transactions met their speed target</span></div>'
         f'<div class="kpi"><b>{100 - res["error_pct"]:.2f}%</b><span>of requests succeeded</span></div>'
         f'<div class="kpi"><b>{res["throughput_rps"] * 60:,.0f}</b><span>requests handled per minute</span></div>']
    if res.get("llm"):
        v = next(iter(res["llm"].values()))
        if v.get("ttft_p95"):
            b.append(f'<div class="kpi"><b>{_secs(v["ttft_p95"])}</b><span>for the AI assistant to start answering (95% of users)</span></div>')
    b.append("</div>")
    b.append("<h2>What this means</h2><div class='card prose'>")
    if narrative:
        b.append("".join("<p>" + E(p) + "</p>" for p in narrative.split("\n") if p.strip()))
    else:
        fails = [r for r in sla_rows if r["verdict"] == "fail"]
        b.append(f"<p>{E(line)}</p>")
        for r in fails:
            why = []
            if r["rt_ok"] is False:
                why.append(f"took {_secs(r['response_ms'])} for 95% of users against a {_secs(r['sla_ms'])} target")
            if not r["err_ok"]:
                why.append(f"failed for {r['error_pct']:.1f}% of users (limit {r['error_limit']:g}%)")
            if r["tps_ok"] is False:
                why.append("could not handle the expected volume")
            b.append(f"<p><b>{E(_plain(r['transaction']))}</b> {E(' and '.join(why))}.</p>")
        for h in hints[:3]:
            b.append(f"<p class='muted'>Risk: {E(h)}</p>")
    b.append("</div>")
    b.append("<h2>Business transactions</h2><div class='card'><table><tr><th>Transaction</th><th class=n>Time for 95% of users</th><th class=n>Target</th><th>Result</th></tr>")
    for r in sla_rows:
        ok = r["verdict"] == "pass"
        took = _secs(r["response_ms"])
        target = _secs(r["sla_ms"]) if r["sla_ms"] else "-"
        b.append(f"<tr><td>{E(_plain(r['transaction']))}</td><td class=n>{took}</td>"
                 f"<td class=n>{target}</td><td>{_st(ok, 'Met', 'Missed')}</td></tr>")
    b.append("</table></div>")
    b.append(bar_chart([(_plain(r["transaction"]), r["response_ms"], r["sla_ms"]) for r in sla_rows],
                       "Time for 95% of users, with the target marked", "ms"))
    if baseline_rows:
        b.append(_compare_table(baseline_rows, plain=True))
    b.append("<h2>Recommended next step</h2><div class='card'><p>" + E(
        "Fix the transactions marked Missed and re-test before go-live." if cls == "bad" else
        "Go ahead, and keep an eye on the risks above in production monitoring." if cls == "warn" else
        "No performance blockers found for the tested load.") + "</p>" + (f"<p class='muted'>{E(targets_note)}</p>" if targets_note else "") + "</div>")
    return _page(f"{app} - performance summary", "".join(b))


def _dur(s):
    return f"{s:.0f} seconds" if s < 90 else f"{s / 60:.0f} minutes" if s < 5400 else f"{s / 3600:.1f} hours"


def _secs(ms):
    if ms is None:
        return "-"
    return f"{ms:.0f} ms" if ms < 1000 else f"{ms / 1000.0:.1f} s"


def _plain(name):
    import re
    n = re.sub(r"^(MOB|WEB|API)_[^_]+_\d+_", "", name)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", n).replace("_", " ").strip() or name
