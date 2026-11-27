"""Scenario -> Grafana k6 (JavaScript). One function per transaction, one call() per request."""
from __future__ import annotations

import json

from forge.exporters import ident

RUNTIME = r"""
// ---------------------------------------------------------------- PerfForge runtime (no edits needed below)
const P = (n, d) => (__ENV[n] !== undefined && __ENV[n] !== '' ? __ENV[n] : d);
const baseUrl = (v) => { const h = HOSTS[v]; const port = P(v + '_port', h.port);
  return P(v + '_protocol', h.protocol) + '://' + P(v, h.host) + (port ? ':' + port : ''); };

function parseCsv(text) {
  const rows = []; let row = [], cur = '', q = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (q) { if (c === '"' && text[i + 1] === '"') { cur += '"'; i++; } else if (c === '"') q = false; else cur += c; }
    else if (c === '"') q = true;
    else if (c === ',') { row.push(cur); cur = ''; }
    else if (c === '\n' || c === '\r') { if (c === '\r' && text[i + 1] === '\n') i++; row.push(cur); cur = '';
      if (row.length > 1 || row[0] !== '') rows.push(row); row = []; }
    else cur += c;
  }
  if (cur !== '' || row.length) { row.push(cur); rows.push(row); }
  return rows;
}
const ROWS = CSV_COLUMNS.length ? new SharedArray('data', () => parseCsv(open(P('data_file', CSV_FILE))).slice(1)) : [];

function uuid4() { return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
  const r = Math.random() * 16 | 0; return (c === 'x' ? r : (r & 0x3 | 0x8)).toString(16); }); }
function pad(n, w) { return String(n).padStart(w, '0'); }
function javaFmt(fmt, d) {
  let out = '', i = 0;
  const toks = [['yyyy', () => d.getUTCFullYear()], ['MM', () => pad(d.getUTCMonth() + 1, 2)], ['dd', () => pad(d.getUTCDate(), 2)],
    ['HH', () => pad(d.getUTCHours(), 2)], ['mm', () => pad(d.getUTCMinutes(), 2)], ['ss', () => pad(d.getUTCSeconds(), 2)],
    ['SSS', () => pad(d.getUTCMilliseconds(), 3)]];
  while (i < fmt.length) {
    if (fmt[i] === "'") { const j = fmt.indexOf("'", i + 1); out += fmt.substring(i + 1, j); i = j + 1; continue; }
    const t = toks.find(([k]) => fmt.startsWith(k, i));
    if (t) { out += t[1](); i += t[0].length; } else { out += fmt[i]; i++; }
  }
  return out;
}
function splitArgs(s) {
  const a = []; let depth = 0, cur = '';
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c === '\\' && i + 1 < s.length) { cur += s[++i]; continue; }
    if (s.startsWith('${', i)) { depth++; cur += '${'; i++; continue; }
    if (c === '}' && depth) depth--;
    if (c === ',' && depth === 0) { a.push(cur); cur = ''; } else cur += c;
  }
  a.push(cur); return a;
}
function ev(s, v) {
  if (!s || s.indexOf('${') < 0) return s || '';
  let out = '', i = 0;
  while (i < s.length) {
    const j = s.indexOf('${', i);
    if (j < 0) return out + s.substring(i);
    out += s.substring(i, j);
    let depth = 1, k = j + 2;
    while (k < s.length && depth) { if (s.startsWith('${', k)) { depth++; k += 2; continue; } if (s[k] === '}') depth--; k++; }
    out += one(s.substring(j + 2, k - 1), s.substring(j, k), v); i = k;
  }
  return out;
}
function one(inner, raw, v) {
  if (!inner.startsWith('__')) return v[inner] !== undefined ? String(v[inner]) : raw;
  const m = inner.match(/^__([A-Za-z]+)(?:\(([\s\S]*)\))?$/); if (!m) return raw;
  const a = m[2] !== undefined ? splitArgs(m[2]).map((x) => ev(x, v)) : []; const g = (n) => (a.length > n ? a[n] : '');
  switch (m[1]) {
    case 'P': return P(g(0), g(1));
    case 'UUID': return uuid4();
    case 'time': { const now = Date.now(); let r;
      if (g(0) === '') r = String(now); else if (g(0)[0] === '/') r = String(Math.floor(now / parseInt(g(0).substring(1), 10)));
      else r = javaFmt(g(0), new Date(now)); if (g(1)) v[g(1)] = r; return r; }
    case 'RandomString': { const cs = g(1) || 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ'; let r = '';
      for (let n = 0; n < parseInt(g(0) || '8', 10); n++) r += cs[Math.floor(Math.random() * cs.length)]; if (g(2)) v[g(2)] = r; return r; }
    case 'changeCase': return (g(1) || 'UPPER').toUpperCase() === 'UPPER' ? g(0).toUpperCase() : g(0).toLowerCase();
    case 'urlencode': return encodeURIComponent(g(0)).replace(/%20/g, '+');
    case 'urldecode': return decodeURIComponent(g(0).replace(/\+/g, ' '));
  }
  return raw;
}
function jsonpath(obj, expr) {
  const re = /\.([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]|\['((?:[^'\\]|\\.)*)'\]/g; let m;
  const s = expr.substring(1);
  while ((m = re.exec(s)) !== null) {
    if (obj === null || obj === undefined) return null;
    obj = m[1] !== undefined ? obj[m[1]] : (m[2] !== undefined ? obj[parseInt(m[2], 10)] : obj[m[3]]);
  }
  if (obj === null || obj === undefined) return null;
  if (typeof obj === 'object') return JSON.stringify(obj);
  return String(obj);
}
function regexFind(expr, src, n) {
  let flags = 'gm';
  while (/^\(\?([is]+)\)/.test(expr)) { const f = expr.match(/^\(\?([is]+)\)/); flags += f[1]; expr = expr.substring(f[0].length); }
  const re = new RegExp(expr, flags); const found = []; let m;
  while ((m = re.exec(src)) !== null) { found.push(m[1]); if (m[0] === '') re.lastIndex++; }
  return n > 0 && n <= found.length ? found[n - 1] : null;
}

// k6 cannot read a response as a stream, so it measures time to first BYTE (often the headers), not time to first token.
// For true TTFT / TPOT use the JMeter or Locust export of this scenario.
const llmTTFB = new Trend('llm_ttfb', true), llmTokens = new Trend('llm_tokens'), llmTPS = new Trend('llm_tokens_per_s');
class Failed extends Error {}

function call(v, name, method, host, path, o) {
  o = o || {};
  for (const [k, e] of (o.generated || [])) v[k] = ev(e, v);
  const url = baseUrl(host) + ev(path, v);
  const headers = {}; for (const [k, e] of (o.headers || [])) headers[k] = ev(e, v);
  const params = { headers, redirects: 0, tags: { name }, responseType: 'text' };
  if (o.status) params.responseCallback = http.expectedStatuses(o.status);
  const res = http.request(method, url, o.body ? ev(o.body, v) : null, params);
  const text = res.body || '';
  const htext = Object.entries(res.headers).map(([k, x]) => k + ': ' + x + '\n').join('');
  const errors = [];
  for (const [vr, kind, expr, match, where] of (o.extract || [])) {
    let val = null;
    if (kind === 'json') { try { val = jsonpath(JSON.parse(text), expr); } catch (e) { val = null; } }
    else val = regexFind(expr, where === 'headers' ? htext : (where === 'url' ? url : text), match);
    v[vr] = val !== null ? val : vr + '_NOT_FOUND';
    if (val === null && o.corr !== false) errors.push('correlation ' + vr + ' not found');
  }
  if (o.status && res.status !== o.status) errors.push('expected HTTP ' + o.status + ', got ' + res.status);
  const hit = (o.fail || []).filter((p) => text.indexOf(p) >= 0);
  if (hit.length) errors.push('response body contains ' + hit.join(', '));
  const miss = (o.must || []).filter((p) => text.indexOf(p) < 0);
  if (miss.length) errors.push('response body is missing ' + miss.join(', '));
  if (o.llm) {
    let chunks = 0, usage = null;
    for (const line of text.split('\n')) { const t = line.trim();
      if (t.startsWith('data:') && t.indexOf('[DONE]') < 0) chunks++;
      const m = t.match(/"(completion_tokens|output_tokens|eval_count|candidatesTokenCount)"\s*:\s*(\d+)/); if (m) usage = parseInt(m[2], 10); }
    const tokens = usage !== null ? usage : chunks; const total = res.timings.duration;
    llmTTFB.add(res.timings.waiting, { name }); llmTokens.add(tokens, { name });
    if (total > 0) llmTPS.add(tokens * 1000 / total, { name });
    if (tokens === 0) errors.push('LLM response had no tokens');
  }
  check(res, { [name + ' ok']: () => errors.length === 0 });
  if (errors.length) throw new Failed(name + ': ' + errors.join('; '));
  return res;
}
function think(ms, dev) {
  const base = parseInt(P('think_ms', String(ms)), 10); const d = Math.floor(base * Math.max(0, Math.min(parseInt(P('think_dev_pct', String(dev)), 10), 100)) / 100);
  const w = Math.max(0, base - d + Math.floor(Math.random() * (2 * d + 1))); if (w > 0) sleep(w / 1000);
}
function tx(name, fn) { group(name, fn); }

function workload() {
  const users = parseInt(P('users', String(USERS)), 10), rampup = parseInt(P('rampup', String(RAMPUP)), 10);
  const duration = parseInt(P('duration', String(DURATION)), 10), loops = parseInt(P('loops', String(LOOPS)), 10);
  const ipm = parseFloat(P('target_ipm', String(TARGET_IPM)));
  if (ipm > 0) return { executor: 'constant-arrival-rate', rate: Math.max(1, Math.round(ipm)), timeUnit: '1m',
    duration: (duration > 0 ? duration : 600) + 's', preAllocatedVUs: users, maxVUs: users * 2 };
  if (duration > 0) return { executor: 'ramping-vus', startVUs: 0, gracefulRampDown: '30s',
    stages: [{ duration: Math.max(1, rampup) + 's', target: users }, { duration: duration + 's', target: users }] };
  return { executor: 'per-vu-iterations', vus: users, iterations: Math.max(1, loops), maxDuration: '6h' };
}
export const options = { scenarios: { journey: workload() }, thresholds: THRESHOLDS, summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'] };

export default function () {
  const t0 = Date.now();
  for (const h of Object.keys(HOSTS)) http.cookieJar().clear(baseUrl(h));   // like JMeter: clear cookies each iteration
  const v = {};
  if (CSV_COLUMNS.length) {
    const i = exec.scenario.iterationInTest;
    if (DATA_MODE === 'unique' && i >= ROWS.length) { exec.test.abort('test data used up (unique mode)'); return; }
    const row = ROWS[i % ROWS.length]; CSV_COLUMNS.forEach((c, n) => { v[c] = row[n] !== undefined ? row[n] : ''; });
  }
  try { steps(v); } catch (e) { if (!(e instanceof Failed)) throw e; }     // like JMeter "start next loop" on error
  const pacing = parseInt(P('pacing_ms', String(PACING_MS)), 10); const left = pacing - (Date.now() - t0);
  if (left > 0) sleep(left / 1000);
}
"""


def _js(x):
    return json.dumps(x, ensure_ascii=False)


def to_k6(sc) -> str:
    L = ["// PerfForge - " + sc.app + " (k6)  |  generated script, safe to edit.",
         "// Smoke:  k6 run -e loops=2 -e think_ms=0 -e pacing_ms=0 <this file>",
         f"// Load:   k6 run -e users={max(sc.users, 10)} -e duration={max(sc.duration_s, 600)} -e rampup=60 --out json=results.json <this file>",
         "// Settings (-e name=value, like JMeter -J): users rampup loops duration target_ipm think_ms think_dev_pct pacing_ms data_file "
         + " ".join(sc.hosts),
         "// Transactions are k6 groups (group_duration); AI metrics: llm_ttfb (time to first byte - k6 cannot time the first token), llm_tokens, llm_tokens_per_s.",
         "import http from 'k6/http';",
         "import { check, group, sleep } from 'k6';",
         "import { SharedArray } from 'k6/data';",
         "import { Trend } from 'k6/metrics';",
         "import exec from 'k6/execution';",
         "",
         f"const HOSTS = {_js(sc.hosts)};",
         f"const CSV_FILE = {_js(sc.csv_file)};",
         f"const CSV_COLUMNS = {_js(sc.csv_columns)};",
         f"const DATA_MODE = {_js(sc.data_mode)};",
         f"const USERS = {int(sc.users)}, RAMPUP = {int(sc.rampup_s)}, LOOPS = {int(sc.loops if sc.loops > 0 else 1)}, "
         f"DURATION = {int(sc.duration_s)}, TARGET_IPM = {float(sc.target_ipm or 0)}, PACING_MS = {int(sc.pacing_ms)};"]
    th = {"checks": ["rate>0.95"]}
    for t in sc.transactions:
        if t.sla_ms:
            th[f"group_duration{{group:::{t.name}}}"] = [f"p(95)<{int(t.sla_ms)}"]
    L.append(f"const THRESHOLDS = {_js(th)};")
    L.append(RUNTIME)
    L.append("function steps(v) {")
    for t in sc.transactions:
        call = f"{ident('tx_' + t.name).lower()}(v);"
        if t.repeat > 1:
            call = f"for (let r = 0; r < {t.repeat}; r++) {call}"
        if t.percent < 100:
            call = f"if (Math.random() * 100 < {t.percent:.2f}) {{ {call} }}"
        L.append("  " + call)
    L.append("}")
    for t in sc.transactions:
        L.append("")
        L.append(f"function {ident('tx_' + t.name).lower()}(v) {{")
        L.append(f"  tx({_js(t.name)}, () => {{")
        for r in t.requests:
            o = {}
            if r.body:
                o["body"] = r.body
            if r.headers:
                o["headers"] = [list(h) for h in r.headers]
            if r.generated:
                o["generated"] = [list(g) for g in r.generated]
            if r.extractors:
                o["extract"] = [[x.var, x.kind, x.expr, x.match, x.where] for x in r.extractors]
            if r.assert_status:
                o["status"] = r.assert_status
            if r.fail_patterns:
                o["fail"] = r.fail_patterns
            if r.must_contain:
                o["must"] = r.must_contain
            if not r.assert_correlations:
                o["corr"] = False
            if r.llm is not None:
                o["llm"] = r.llm
            L.append(f"    call(v, {_js(r.name)}, {_js(r.method)}, {_js(r.host_var)}, {_js(r.path)}, {_js(o)});")
        L.append("  });")
        L.append(f"  think({t.think_ms}, {t.think_dev_pct});")
        L.append("}")
    return "\n".join(L) + "\n"
