"""Tool-neutral test scenario - the one model every input becomes and every exporter reads.

    HAR recordings --(engine)--> JMX --read_jmx--> Scenario --> JMeter / k6 / Locust / Gatling
    OpenAPI, Postman, requirements (AI) ----------> Scenario
    Any existing .jmx ---------------read_jmx---> Scenario   (convert a JMeter script to k6 / Locust / Gatling)

Values keep JMeter's template syntax (${var}, ${__UUID()}, ${__time(...)}, ${__RandomString(...)}, ${__P(...)},
${__changeCase(...)}, ${__urlencode(...)}); each exporter ships a small evaluator for exactly these.
"""
from __future__ import annotations

import copy
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, asdict

from engine import jmx_builder as jb
from engine.validator import _pairs, _props

LLM_MARK = "forge:llm"


@dataclass
class Extractor:
    var: str
    kind: str              # json | regex
    expr: str
    match: int = 1
    where: str = "body"    # body | headers | url


@dataclass
class Request:
    name: str
    method: str
    host_var: str
    path: str
    body: str = ""
    headers: list = field(default_factory=list)        # [(name, value)]
    generated: list = field(default_factory=list)      # [(var, expression)] evaluated before the request
    extractors: list = field(default_factory=list)     # [Extractor]
    assert_status: int | None = None
    fail_patterns: list = field(default_factory=list)
    must_contain: list = field(default_factory=list)
    assert_correlations: bool = True
    llm: dict | None = None                            # {"stream": bool} for an LLM / AI endpoint
    comment: str = ""


@dataclass
class Transaction:
    name: str
    requests: list = field(default_factory=list)
    think_ms: int = 0
    think_dev_pct: int = 20
    repeat: int = 1          # times per iteration (Loop Controller)
    percent: float = 100.0   # % of iterations that run it (Throughput Controller)
    sla_ms: int | None = None
    target_tps: float | None = None


@dataclass
class Scenario:
    name: str
    app: str
    prefix: str = "WEB"
    hosts: dict = field(default_factory=dict)           # var -> {"host", "protocol", "port"}
    csv_columns: list = field(default_factory=list)
    csv_rows: list = field(default_factory=list)
    csv_file: str = "test_data.csv"
    data_mode: str = "shared"                           # shared | unique
    transactions: list = field(default_factory=list)
    pacing_ms: int = 0
    users: int = 1
    rampup_s: int = 1
    loops: int = 2
    duration_s: int = 0                                 # > 0: run for this long (steady state)
    target_ipm: float = 0.0                             # > 0: iterations per minute for the whole test (open model)
    notes: list = field(default_factory=list)

    # ---- helpers
    def requests(self):
        for t in self.transactions:
            for r in t.requests:
                yield t, r

    def base_url(self, host_var):
        h = self.hosts[host_var]
        port = f":{h['port']}" if h.get("port") else ""
        return f"{h.get('protocol') or 'https'}://{h['host']}{port}"

    def to_dict(self):
        return asdict(self)

    @staticmethod
    def from_dict(d):
        d = copy.deepcopy(d)
        txs = []
        for t in d.pop("transactions", []):
            reqs = []
            for r in t.pop("requests", []):
                r["extractors"] = [Extractor(**x) for x in r.get("extractors", [])]
                r["headers"] = [tuple(h) for h in r.get("headers", [])]
                r["generated"] = [tuple(g) for g in r.get("generated", [])]
                reqs.append(Request(**r))
            txs.append(Transaction(requests=reqs, **t))
        return Scenario(transactions=txs, **d)


def slug(s, n=40):
    return re.sub(r"[^A-Za-z0-9]+", "_", str(s)).strip("_")[:n] or "x"


# =================================================================== JMX -> Scenario
_P_RE = re.compile(r"^\$\{__P\(([^,()]+),(.*)\)\}$", re.S)


def _p_default(v, fallback=""):
    m = _P_RE.match((v or "").strip())
    return (m.group(1), m.group(2)) if m else (None, v if v not in (None, "") else fallback)


def _num(v, default):
    _, d = _p_default(v)
    try:
        return int(float(d))
    except (TypeError, ValueError):
        return default


def read_jmx(jmx_text: str, csv_text: str = "", app: str = "", csv_file: str = "") -> Scenario:
    """Read a JMeter plan - MobPerf/PerfForge output or a hand-made script (best effort) - into a Scenario."""
    root = ET.fromstring(jmx_text.encode("utf-8"))
    top = root.find("hashTree")
    (tp, plan), = [(e, h) for e, h in _pairs(top) if e.tag == "TestPlan"][:1]
    sc = Scenario(name=tp.get("testname") or "Test plan", app=app or slug(tp.get("testname") or "App").split("_")[-1])
    hosts, env, global_headers = {}, {}, []
    for el, ht in _pairs(plan):
        if el.get("enabled") == "false":
            continue
        if el.tag == "Arguments":
            for a in el.iter("elementProp"):
                p = _props(a)
                n = p.get("Argument.name")
                if n:
                    env[n] = p.get("Argument.value", "")
        elif el.tag == "CSVDataSet":
            p = _props(el)
            sc.csv_columns = [c.strip() for c in p.get("variableNames", "").split(",") if c.strip()]
            sc.data_mode = "unique" if p.get("stopThread") == "true" and p.get("recycle") == "false" else "shared"
            _, f = _p_default(p.get("filename", ""))
            sc.csv_file = csv_file or (f.split("/")[-1].split("\\")[-1] if f else "test_data.csv")
        elif el.tag == "HeaderManager":
            global_headers += _headers(el)
        elif el.tag == "ThreadGroup":
            tgp = _props(el)
            lc = el.find("elementProp[@name='ThreadGroup.main_controller']")
            sc.users = _num(tgp.get("ThreadGroup.num_threads"), 1)
            sc.rampup_s = _num(tgp.get("ThreadGroup.ramp_time"), 1)
            if lc is not None:
                sc.loops = _num(_props(lc).get("LoopController.loops"), 1)
            if tgp.get("ThreadGroup.scheduler") == "true":
                sc.duration_s = _num(tgp.get("ThreadGroup.duration"), 0)
            _walk_tg(ht, sc, hosts, env, global_headers)
    # hosts from the environment arguments: var, var_protocol, var_port
    for var in list(hosts):
        _, host = _p_default(env.get(var, hosts[var]["host"]))
        _, proto = _p_default(env.get(var + "_protocol", hosts[var].get("protocol", "https")))
        _, port = _p_default(env.get(var + "_port", hosts[var].get("port", "")))
        hosts[var] = {"host": host or hosts[var]["host"], "protocol": proto or "https", "port": port or ""}
    sc.hosts = hosts
    if csv_text.strip():
        import csv as _csv
        import io
        rows = list(_csv.reader(io.StringIO(csv_text)))
        if rows:
            sc.csv_rows = rows[1:] if [c.strip() for c in rows[0]] == sc.csv_columns else rows
    if sc.duration_s and sc.loops in (-1, 0):
        sc.loops = -1
    return sc


def _headers(el):
    out = []
    for h in el.iter("elementProp"):
        p = _props(h)
        if p.get("Header.name"):
            out.append((p["Header.name"], p.get("Header.value", "")))
    return out


def _walk_tg(tree, sc, hosts, env, global_headers, tx=None, repeat=1, percent=100.0):
    for el, ht in _pairs(tree):
        if el.get("enabled") == "false":
            continue
        tag = el.tag
        if tag == "TransactionController":
            t = Transaction(name=el.get("testname") or f"TX_{len(sc.transactions) + 1:02d}", repeat=repeat, percent=percent)
            sc.transactions.append(t)
            if ht is not None:
                _walk_tg(ht, sc, hosts, env, global_headers, t, repeat, percent)
        elif tag == "LoopController":
            n = _num(_props(el).get("LoopController.loops"), 1)
            _walk_tg(ht, sc, hosts, env, global_headers, tx, max(1, n) * repeat, percent)
        elif tag == "ThroughputController":
            pct = 100.0
            for f in el.iter():
                if (f.get("name") == "ThroughputController.percentThroughput") or f.findtext("name") == "ThroughputController.percentThroughput":
                    try:
                        pct = float(f.text if f.get("name") else f.findtext("value"))
                    except (TypeError, ValueError):
                        pass
            _walk_tg(ht, sc, hosts, env, global_headers, tx, repeat, percent * pct / 100.0)
        elif tag in ("GenericController", "IfController", "OnceOnlyController", "WhileController", "RandomOrderController"):
            _walk_tg(ht, sc, hosts, env, global_headers, tx, repeat, percent)
        elif tag == "JSR223Sampler" and LLM_SAMPLER_MARK in _props(el).get("script", ""):
            target = tx
            if target is None:
                target = Transaction(name=el.get("testname") or f"TX_{len(sc.transactions) + 1:02d}", repeat=repeat, percent=percent)
                sc.transactions.append(target)
            target.requests.append(_read_llm_sampler(el, ht, hosts))
        elif tag == "HTTPSamplerProxy":
            target = tx
            if target is None:  # a sampler outside any transaction becomes its own transaction
                target = Transaction(name=el.get("testname") or f"TX_{len(sc.transactions) + 1:02d}", repeat=repeat, percent=percent)
                sc.transactions.append(target)
            target.requests.append(_read_sampler(el, ht, hosts, env, global_headers))
        elif tag == "TestAction" and ht is not None:
            for t, _ in _pairs(ht):
                p = _props(t)
                script = p.get("script", "")
                if t.tag == "JSR223Timer" and "think" in script and tx is not None:
                    a = (p.get("parameters") or "0").split()
                    tx.think_ms = int(a[0]) if a and a[0].lstrip("-").isdigit() else 0
                    tx.think_dev_pct = int(a[1]) if len(a) > 1 and a[1].isdigit() else 20
                elif t.tag == "JSR223Timer" and "pacing_end" in script:
                    sc.pacing_ms = int((p.get("parameters") or "0").strip() or 0)
                elif t.tag == "ConstantThroughputTimer":
                    v = p.get("throughput") or (t.findtext("doubleProp/value") or "0")
                    _, d = _p_default(v)
                    try:
                        sc.target_ipm = float(d)
                    except ValueError:
                        pass
                elif t.tag in ("ConstantTimer", "UniformRandomTimer", "GaussianRandomTimer") and tx is not None:
                    tx.think_ms = _num(p.get("ConstantTimer.delay") or p.get("RandomTimer.range"), 0)
        elif tag in ("ConstantTimer", "UniformRandomTimer", "GaussianRandomTimer") and tx is not None:
            tx.think_ms = _num(_props(el).get("ConstantTimer.delay"), 0)
        elif tag == "ConstantThroughputTimer":
            _, d = _p_default(_props(el).get("throughput", "0"))
            try:
                sc.target_ipm = float(d)
            except ValueError:
                pass


def _host_var_for(domain, protocol, port, hosts):
    m = re.fullmatch(r"\$\{([A-Za-z_][\w.]*)\}", domain or "")
    if m:
        var = m.group(1)
        hosts.setdefault(var, {"host": var, "protocol": "https", "port": ""})
        return var
    host = domain or "localhost"
    var = "host_" + slug(host.replace(".", "_"), 30).lower()
    hosts.setdefault(var, {"host": host, "protocol": protocol if protocol and "${" not in protocol else "https",
                           "port": port if port and "${" not in port else ""})
    return var


def _read_llm_sampler(el, ht, hosts):
    p = _props(el)
    r = Request(name=el.get("testname") or "LLM call", method=(p.get("parameters") or "POST").strip(), host_var="",
                path="/", llm={"stream": True}, comment=p.get("TestElement.comments", ""))
    parts = {}
    kids = _pairs(ht) if ht is not None else []
    for c, _ in kids:
        if c.tag == "UserParameters":
            names = [x.text for x in c.find("collectionProp[@name='UserParameters.names']")]
            tv = c.find("collectionProp[@name='UserParameters.thread_values']")
            vals = [x.text or "" for x in tv[0]] if tv is not None and len(tv) else []
            for n, v in zip(names, vals):
                if n.startswith("__llm_"):
                    parts[n] = v
                else:
                    r.generated.append((n, v))
    m = re.fullmatch(r"\$\{([A-Za-z_][\w.]*)\}", parts.get("__llm_host", ""))
    r.host_var = m.group(1) if m else _host_var_for(parts.get("__llm_host", "localhost"), "https", "", hosts)
    hosts.setdefault(r.host_var, {"host": r.host_var, "protocol": "https", "port": ""})
    r.path = parts.get("__llm_path", "/")
    r.body = parts.get("__llm_body", "")
    r.headers = [tuple(x.split(":", 1)) for x in parts.get("__llm_headers", "").split("\n") if ":" in x]
    r.headers = [(k.strip(), v.strip()) for k, v in r.headers]
    rest = _read_sampler_children(r, kids)
    return rest


def _read_sampler(el, ht, hosts, env, global_headers):
    p = _props(el)
    var = _host_var_for(p.get("HTTPSampler.domain", ""), p.get("HTTPSampler.protocol", ""), p.get("HTTPSampler.port", ""), hosts)
    path = p.get("HTTPSampler.path", "/") or "/"
    if path.startswith("http://") or path.startswith("https://"):
        m = re.match(r"(https?)://([^/:]+)(?::(\d+))?(/.*)?$", path)
        if m:
            var = _host_var_for(m.group(2), m.group(1), m.group(3) or "", hosts)
            path = m.group(4) or "/"
    method = (p.get("HTTPSampler.method") or "GET").upper()
    body, form = "", []
    for a in el.findall("elementProp[@name='HTTPsampler.Arguments']//elementProp"):
        ap = _props(a)
        if p.get("HTTPSampler.postBodyRaw") == "true":
            body = ap.get("Argument.value", "")
        elif ap.get("Argument.name") is not None or ap.get("Argument.value"):
            form.append((ap.get("Argument.name", ""), ap.get("Argument.value", "")))
    if form and not body:
        from urllib.parse import quote
        enc = lambda s: s if "${" in s else quote(s, safe="")
        q = "&".join(f"{enc(k)}={enc(v)}" for k, v in form)
        if method in ("GET", "DELETE", "HEAD", "OPTIONS"):
            path += ("&" if "?" in path else "?") + q
        else:
            body = q
    r = Request(name=el.get("testname") or f"{method} {path}", method=method, host_var=var, path=path, body=body,
                headers=list(global_headers), comment=p.get("TestElement.comments", ""))
    if form and body and method not in ("GET", "DELETE", "HEAD", "OPTIONS") and not any(h[0].lower() == "content-type" for h in r.headers):
        r.headers.append(("Content-Type", "application/x-www-form-urlencoded"))
    return _read_sampler_children(r, _pairs(ht) if ht is not None else [])


def _read_sampler_children(r, kids):
    has_corr_assert = False
    for c, _ in kids:
        if c.get("enabled") == "false":
            continue
        cp = _props(c)
        if c.tag == "HeaderManager":
            own = _headers(c)
            names = {k.lower() for k, _ in own}
            r.headers = [h for h in r.headers if h[0].lower() not in names] + own
        elif c.tag == "UserParameters":
            names = [s.text for s in c.find("collectionProp[@name='UserParameters.names']")]
            tv = c.find("collectionProp[@name='UserParameters.thread_values']")
            vals = [s.text for s in tv[0]] if tv is not None and len(tv) else []
            r.generated += [(n, v) for n, v in zip(names, vals) if not n.startswith("__llm_")]
        elif c.tag == "JSONPostProcessor":
            names = cp.get("JSONPostProcessor.referenceNames", "").split(";")
            exprs = cp.get("JSONPostProcessor.jsonPathExprs", "").split(";")
            matches = (cp.get("JSONPostProcessor.match_numbers", "1") or "1").split(";")
            for i, (n, x) in enumerate(zip(names, exprs)):
                m = matches[i] if i < len(matches) else "1"
                r.extractors.append(Extractor(n.strip(), "json", x.strip(), int(m) if m.strip().lstrip("-").isdigit() else 1))
        elif c.tag == "RegexExtractor":
            where = {"true": "headers", "URL": "url"}.get(cp.get("RegexExtractor.useHeaders"), "body")
            m = cp.get("RegexExtractor.match_number", "1")
            r.extractors.append(Extractor(cp.get("RegexExtractor.refname", ""), "regex", cp.get("RegexExtractor.regex", ""),
                                          int(m) if m.strip().lstrip("-").isdigit() else 1, where))
        elif c.tag == "ResponseAssertion":
            strings = [s.text or "" for s in (c.find("collectionProp[@name='Asserion.test_strings']") or [])]
            if cp.get("Assertion.scope") == "variable":
                has_corr_assert = True
            elif cp.get("Assertion.test_field") == "Assertion.response_code" and strings and strings[0].isdigit():
                r.assert_status = int(strings[0])
            elif cp.get("Assertion.test_field") == "Assertion.response_data" and int(cp.get("Assertion.test_type") or 0) & 4:
                r.fail_patterns += [s for s in strings if s]
            elif cp.get("Assertion.test_field") == "Assertion.response_data" and int(cp.get("Assertion.test_type") or 0) & 16:
                r.must_contain += [s for s in strings if s]
        elif c.tag == "JSR223PostProcessor" and LLM_MARK in cp.get("script", ""):
            r.llm = {"stream": "stream=true" in cp.get("parameters", "stream=true")}
    r.assert_correlations = has_corr_assert or not r.extractors
    return r


# =================================================================== Scenario -> JMX
LLM_SCRIPT = """// forge:llm - LLM / AI endpoint metrics. JMeter Latency = time to first byte = time to first token (TTFT) when streaming.
String body = prev.getResponseDataAsString() ?: ''
int chunks = 0
Integer usage = null
body.eachLine { String l ->
    String t = l.trim()
    if (t.startsWith('data:') && !t.contains('[DONE]')) { chunks++ }
    def m = (t =~ /"(completion_tokens|output_tokens|eval_count)"\\s*:\\s*(\\d+)/)
    if (m.find()) { usage = m.group(2) as int }
}
int tokens = usage != null ? usage : chunks
long ttft = prev.getLatency()
long total = prev.getTime()
double tpot = tokens > 1 ? (total - ttft) / (tokens - 1.0d) : 0.0d
double tps = total > 0 ? tokens * 1000.0d / total : 0.0d
vars.put('llm_tokens', String.valueOf(tokens))
vars.put('llm_ttft_ms', String.valueOf(ttft))
vars.put('llm_tpot_ms', String.format('%.1f', tpot))
vars.put('llm_tokens_per_s', String.format('%.1f', tps))
if (tokens == 0) { prev.setSuccessful(false); prev.setResponseMessage('LLM response had no tokens') }"""


LLM_SAMPLER_MARK = "forge:llm-sampler"
LLM_SAMPLER_SCRIPT = r"""// forge:llm-sampler - calls a streaming LLM endpoint and records the time to the FIRST TOKEN as JMeter latency.
// (JMeter's HTTP sampler can only time the response headers, which LLM servers often send before any token.)
// Request parts come from the User Parameters below (__llm_*), so JMeter variables and functions still work.
import java.net.URI
import java.net.http.HttpClient
import java.net.http.HttpRequest
import java.net.http.HttpResponse
import java.time.Duration
String proto = vars.get('__llm_proto') ?: 'https'
String port = vars.get('__llm_port') ?: ''
String url = proto + '://' + vars.get('__llm_host') + (port ? ':' + port : '') + (vars.get('__llm_path') ?: '/')
String method = (Parameters ?: 'POST').trim()
String body = vars.get('__llm_body') ?: ''
String hdrText = vars.get('__llm_headers') ?: ''
long timeout = ((props.getProperty('response_timeout') ?: '120000').trim()) as long
def b = HttpRequest.newBuilder(URI.create(url)).timeout(Duration.ofMillis(timeout))
        .method(method, body ? HttpRequest.BodyPublishers.ofString(body) : HttpRequest.BodyPublishers.noBody())
Set restricted = ['host', 'content-length', 'connection', 'expect', 'upgrade', 'accept-encoding'] as Set
hdrText.split('\n').each { String line ->
    int i = line.indexOf(':')
    if (i > 0) {
        String k = line.substring(0, i).trim()
        if (k && !restricted.contains(k.toLowerCase())) { b.header(k, line.substring(i + 1).trim()) }
    }
}
// session cookies: run JMeter with -JCookieManager.save.cookies=true and they are forwarded here
String ck = vars.entrySet().findAll { it.key.startsWith('COOKIE_') }.collect { it.key.substring(7) + '=' + it.value }.join('; ')
if (ck && !hdrText.toLowerCase().contains('cookie:')) { b.header('Cookie', ck) }
SampleResult.setSamplerData(method + ' ' + url + '\n\n' + body)
SampleResult.setURL(new URL(url))
def client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(10)).followRedirects(HttpClient.Redirect.NEVER).build()
SampleResult.sampleStart()
def resp = client.send(b.build(), HttpResponse.BodyHandlers.ofInputStream())
def out = new ByteArrayOutputStream()
byte[] buf = new byte[8192]
boolean first = true
InputStream ins = resp.body()
try {
    int n
    while ((n = ins.read(buf)) != -1) {
        if (first && n > 0) { SampleResult.latencyEnd(); first = false }
        out.write(buf, 0, n)
    }
} finally { ins.close() }
if (first) { SampleResult.latencyEnd() }
SampleResult.sampleEnd()
int code = resp.statusCode()
SampleResult.setResponseCode(String.valueOf(code))
SampleResult.setResponseMessage(code < 400 ? 'OK' : 'HTTP error')
SampleResult.setResponseHeaders('HTTP/1.1 ' + code + '\n' + resp.headers().map().collect { k, v -> k + ': ' + v.join(', ') }.join('\n'))
SampleResult.setResponseData(out.toByteArray())
SampleResult.setDataType('text')
SampleResult.setSuccessful(code < 400)"""


def _llm_sampler(r: "Request"):
    el = jb._el("JSR223Sampler", "JSR223Sampler", "TestBeanGUI", r.name)
    jb.sp(el, "scriptLanguage", "groovy")
    jb.sp(el, "parameters", r.method)
    jb.sp(el, "filename", "")
    jb.sp(el, "cacheKey", "true")
    jb.sp(el, "script", LLM_SAMPLER_SCRIPT)
    jb.comment(el, r.comment or f"{r.method} {r.path} (streaming LLM call)")
    hv = r.host_var
    pairs = list(r.generated) + [("__llm_proto", "${" + hv + "_protocol}"), ("__llm_host", "${" + hv + "}"),
                                 ("__llm_port", "${" + hv + "_port}"), ("__llm_path", r.path), ("__llm_body", r.body),
                                 ("__llm_headers", "\n".join(f"{k}: {v}" for k, v in r.headers))]
    return el, pairs


def _jsr223_post(testname, script, parameters=""):
    el = jb._el("JSR223PostProcessor", "JSR223PostProcessor", "TestBeanGUI", testname)
    jb.sp(el, "scriptLanguage", "groovy")
    jb.sp(el, "parameters", parameters)
    jb.sp(el, "filename", "")
    jb.sp(el, "cacheKey", "true")
    jb.sp(el, "script", script)
    return el


def _loop_controller(name, n):
    el = jb._el("LoopController", "LoopController", "LoopControlPanel", name)
    jb.bp(el, "LoopController.continue_forever", True)
    jb.sp(el, "LoopController.loops", str(n))
    return el


def _throughput_controller(name, pct):
    el = jb._el("ThroughputController", "ThroughputController", "ThroughputControllerGui", name)
    jb.ip(el, "ThroughputController.style", 1)              # 1 = percent executions
    jb.bp(el, "ThroughputController.perThread", False)
    jb.ip(el, "ThroughputController.maxThroughput", 1)
    fp = ET.SubElement(el, "FloatProperty")
    ET.SubElement(fp, "name").text = "ThroughputController.percentThroughput"
    ET.SubElement(fp, "value").text = f"{pct:.2f}"
    ET.SubElement(fp, "savedValue").text = "0.0"
    return el


def _throughput_timer(ipm):
    el = jb._el("ConstantThroughputTimer", "ConstantThroughputTimer", "TestBeanGUI", "Target throughput (iterations per minute, whole test)")
    jb.ip(el, "calcMode", 4)  # all active threads in current thread group (shared)
    jb.sp(el, "throughput", "${__P(target_ipm," + f"{ipm:g}" + ")}")
    return el


def write_jmx(sc: Scenario) -> str:
    root = ET.Element("jmeterTestPlan", {"version": "1.2", "properties": "5.0", "jmeter": jb.JMETER_VERSION})
    top = ET.SubElement(root, "hashTree")
    tp = jb._el("TestPlan", "TestPlan", "TestPlanGui", sc.name or f"PerfForge - {sc.app}")
    jb.comment(tp, "Generated by PerfForge. Override at run time: -Jusers -Jrampup -Jloops -Jduration (s) -Jtarget_ipm "
                   "(iterations/min, whole test) -Jthink_ms -Jthink_dev_pct -Jpacing_ms -Jdata_file -J<host_var>=<host>")
    jb.bp(tp, "TestPlan.functional_mode", False)
    jb.bp(tp, "TestPlan.tearDown_on_shutdown", True)
    jb.bp(tp, "TestPlan.serialize_threadgroups", False)
    jb.arguments(tp, "TestPlan.user_defined_variables", [])
    jb.sp(tp, "TestPlan.user_define_classpath", "")
    plan = jb.add(top, tp)
    env = []
    for var, h in sc.hosts.items():
        env.append((var, "${__P(" + var + "," + h["host"] + ")}", "host"))
        env.append((var + "_protocol", "${__P(" + var + "_protocol," + (h.get("protocol") or "https") + ")}", ""))
        env.append((var + "_port", "${__P(" + var + "_port," + str(h.get("port") or "") + ")}", "empty = default port"))
    jb.add(plan, jb.udv(env))
    defaults = jb._el("ConfigTestElement", "ConfigTestElement", "HttpDefaultsGui", "HTTP Request Defaults")
    ep = ET.SubElement(defaults, "elementProp", {"name": "HTTPsampler.Arguments", "elementType": "Arguments",
                                                 "guiclass": "HTTPArgumentsPanel", "testclass": "Arguments",
                                                 "testname": "User Defined Variables", "enabled": "true"})
    ET.SubElement(ep, "collectionProp", {"name": "Arguments.arguments"})
    jb.sp(defaults, "HTTPSampler.implementation", "HttpClient4")
    jb.sp(defaults, "HTTPSampler.connect_timeout", "${__P(connect_timeout,10000)}")
    jb.sp(defaults, "HTTPSampler.response_timeout", "${__P(response_timeout,120000)}")
    jb.add(plan, defaults)
    ck = jb._el("CookieManager", "CookieManager", "CookiePanel", "HTTP Cookie Manager")
    ET.SubElement(ck, "collectionProp", {"name": "CookieManager.cookies"})
    jb.bp(ck, "CookieManager.clearEachIteration", True)
    jb.bp(ck, "CookieManager.controlledByThreadGroup", False)
    jb.add(plan, ck)
    if sc.csv_columns:
        cs = jb._el("CSVDataSet", "CSVDataSet", "TestBeanGUI", "CSV Data Set - test data")
        jb.sp(cs, "delimiter", ",")
        jb.sp(cs, "fileEncoding", "UTF-8")
        jb.sp(cs, "filename", "${__P(data_file," + sc.csv_file + ")}")
        jb.bp(cs, "ignoreFirstLine", True)
        jb.bp(cs, "quotedData", True)
        unique = sc.data_mode == "unique"
        jb.bp(cs, "recycle", not unique)
        jb.sp(cs, "shareMode", "shareMode.all")
        jb.bp(cs, "stopThread", unique)
        jb.sp(cs, "variableNames", ",".join(sc.csv_columns))
        jb.comment(cs, "UNIQUE: each row once across all users, a user stops when rows run out (provide >= users x loops rows)."
                       if unique else "SHARED: rows handed out in turn and reused from the top.")
        jb.add(plan, cs)

    tg = jb._el("ThreadGroup", "ThreadGroup", "ThreadGroupGui", f"TG_{slug(sc.app)}_{sc.prefix}_Journey")
    jb.sp(tg, "ThreadGroup.on_sample_error", "startnextloop")
    lc = ET.SubElement(tg, "elementProp", {"name": "ThreadGroup.main_controller", "elementType": "LoopController",
                                           "guiclass": "LoopControlPanel", "testclass": "LoopController",
                                           "testname": "Loop Controller", "enabled": "true"})
    jb.bp(lc, "LoopController.continue_forever", False)
    jb.sp(lc, "LoopController.loops", "${__P(loops," + str(-1 if sc.duration_s else max(1, sc.loops)) + ")}")
    jb.sp(tg, "ThreadGroup.num_threads", "${__P(users," + str(sc.users) + ")}")
    jb.sp(tg, "ThreadGroup.ramp_time", "${__P(rampup," + str(sc.rampup_s) + ")}")
    jb.bp(tg, "ThreadGroup.scheduler", bool(sc.duration_s))
    jb.sp(tg, "ThreadGroup.duration", "${__P(duration," + str(sc.duration_s) + ")}" if sc.duration_s else "")
    jb.sp(tg, "ThreadGroup.delay", "")
    jb.bp(tg, "ThreadGroup.same_user_on_next_iteration", True)
    tgt = jb.add(plan, tg)

    pst = jb.add(tgt, jb.pause_action("Pacing - iteration start"))
    jb.add(pst, jb.jsr223_timer("Pacing start (records the time, no wait)", jb.PACING_START_SCRIPT))
    if sc.target_ipm and sc.target_ipm > 0:
        jb.add(pst, _throughput_timer(sc.target_ipm))

    for t in sc.transactions:
        parent = tgt
        if t.percent < 100:
            parent = jb.add(parent, _throughput_controller(f"Mix {t.percent:.1f}% - {t.name}", t.percent))
        if t.repeat > 1:
            parent = jb.add(parent, _loop_controller(f"Repeat x{t.repeat} - {t.name}", t.repeat))
        tc = jb._el("TransactionController", "TransactionController", "TransactionControllerGui", t.name)
        jb.bp(tc, "TransactionController.includeTimers", False)
        jb.bp(tc, "TransactionController.parent", False)
        tct = jb.add(parent, tc)
        for r in t.requests:
            if r.llm is not None and r.llm.get("stream"):
                s, pairs = _llm_sampler(r)
                st = jb.add(tct, s)
                jb.add(st, jb.user_parameters(pairs, "LLM request parts"))
            else:
                s = jb.http_sampler(r.name, r.host_var, r.method, r.path, r.body, r.comment or f"{r.method} {r.path}")
                st = jb.add(tct, s)
                if r.headers:
                    jb.add(st, jb.header_manager(r.headers))
                if r.generated:
                    jb.add(st, jb.user_parameters(r.generated, "Generate " + ", ".join(g[0] for g in r.generated)))
            for x in r.extractors:
                if x.kind == "json":
                    jb.add(st, jb.json_extractor(x.var, x.expr, x.match))
                else:
                    jb.add(st, jb.regex_extractor(x.var, x.expr, x.match, x.where))
                if r.assert_correlations:
                    jb.add(st, jb.correlation_assertion(x.var))
            if r.llm is not None:
                jb.add(st, _jsr223_post("LLM metrics (TTFT, tokens, TPOT)", LLM_SCRIPT, "stream=" + str(bool(r.llm.get("stream", True))).lower()))
            if r.assert_status:
                jb.add(st, jb.code_assertion(r.assert_status))
            if r.fail_patterns:
                jb.add(st, jb.body_assertion(r.fail_patterns, f"No error text in body - {r.name}"))
            if r.must_contain:
                jb.add(st, jb.contains_assertion(r.must_contain, f"Must contain - {r.name}"))
        tat = jb.add(tct, jb.pause_action(f"Think Time - {t.name}"))
        jb.add(tat, jb.jsr223_timer(f"Think Time {t.think_ms} ms +/- {t.think_dev_pct}%", jb.THINK_SCRIPT, f"{t.think_ms} {t.think_dev_pct}"))
    pet = jb.add(tgt, jb.pause_action("Pacing - wait for the rest of the iteration"))
    jb.add(pet, jb.jsr223_timer(f"Pacing {sc.pacing_ms} ms per iteration (0 = off)", jb.PACING_END_SCRIPT, str(sc.pacing_ms)))
    for gui, tn in (("ViewResultsFullVisualizer", "View Results Tree"), ("SummaryReport", "Summary Report")):
        rc = jb._el("ResultCollector", "ResultCollector", gui, tn)
        jb.bp(rc, "ResultCollector.error_logging", False)
        jb.sp(rc, "filename", "")
        jb.add(plan, rc)
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")


def write_csv(sc: Scenario) -> str:
    if not sc.csv_columns:
        return ""
    import csv as _csv
    import io
    buf = io.StringIO()
    w = _csv.writer(buf, lineterminator="\n")
    w.writerow(sc.csv_columns)
    for row in sc.csv_rows:
        w.writerow(row)
    return buf.getvalue()
