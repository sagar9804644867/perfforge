"""Scenario -> Locust (Python). Readable: one method per transaction, one self.call per request."""
from __future__ import annotations

from forge.exporters import ident

RUNTIME = r'''
# ---------------------------------------------------------------- PerfForge runtime (no edits needed below)
import csv, json, os, random, re, string, threading, time, uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import quote_plus, unquote_plus

from locust import HttpUser, task, constant, events
from locust.exception import StopUser


def P(name, default=""):
    """Like JMeter -J properties: set an environment variable to override (e.g. think_ms=0)."""
    v = os.environ.get(name)
    return default if v is None or v == "" else v


def base_url(var):
    h = HOSTS[var]
    host, proto, port = P(var, h["host"]), P(var + "_protocol", h["protocol"]), P(var + "_port", h["port"])
    return f"{proto}://{host}" + (f":{port}" if port else "")


_rows, _lock, _next = [], threading.Lock(), [0]
if CSV_COLUMNS:
    _path = P("data_file", CSV_FILE)
    if not os.path.isabs(_path):
        _path = os.path.join(os.path.dirname(os.path.abspath(__file__)), _path)
    with open(_path, newline="", encoding="utf-8") as fh:
        _rows = [r for r in list(csv.reader(fh))[1:] if r]


def next_row():
    if not CSV_COLUMNS:
        return {}
    with _lock:
        i = _next[0]
        _next[0] += 1
    if DATA_MODE == "unique" and i >= len(_rows):
        return None                      # like JMeter stopThread on EOF: this user stops
    row = _rows[i % len(_rows)]
    return dict(zip(CSV_COLUMNS, row))


def _java_fmt(fmt):
    out, i = "", 0
    while i < len(fmt):
        if fmt[i] == "'":
            j = fmt.index("'", i + 1)
            out += fmt[i + 1:j]
            i = j + 1
            continue
        for tok, py in (("yyyy", "%Y"), ("MM", "%m"), ("dd", "%d"), ("HH", "%H"), ("mm", "%M"), ("ss", "%S"), ("SSS", "{ms}")):
            if fmt.startswith(tok, i):
                out += py
                i += len(tok)
                break
        else:
            out += fmt[i]
            i += 1
    return out


def _split_args(s):
    args, depth, cur, i = [], 0, "", 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            cur += s[i + 1]
            i += 2
            continue
        if s.startswith("${", i):
            depth += 1
            cur += "${"
            i += 2
            continue
        if c == "}" and depth:
            depth -= 1
        if c == "," and depth == 0:
            args.append(cur)
            cur = ""
        else:
            cur += c
        i += 1
    args.append(cur)
    return args


class Vars(dict):
    def ev(self, s):
        """Evaluates the JMeter-style ${...} templates the scenario uses."""
        if not s or "${" not in s:
            return s or ""
        out, i = "", 0
        while i < len(s):
            j = s.find("${", i)
            if j < 0:
                return out + s[i:]
            out += s[i:j]
            depth, k = 1, j + 2
            while k < len(s) and depth:
                if s.startswith("${", k):
                    depth, k = depth + 1, k + 2
                    continue
                if s[k] == "}":
                    depth -= 1
                k += 1
            inner = s[j + 2:k - 1]
            out += self._one(inner, s[j:k])
            i = k
        return out

    def _one(self, inner, raw):
        if not inner.startswith("__"):
            return str(self.get(inner, raw))
        m = re.match(r"__([A-Za-z]+)(?:\((.*)\))?$", inner, re.S)
        if not m:
            return raw
        fn, a = m.group(1), [self.ev(x) for x in _split_args(m.group(2))] if m.group(2) is not None else []
        g = lambda n: a[n] if len(a) > n else ""
        if fn == "P":
            return P(g(0), g(1))
        if fn == "UUID":
            return str(uuid.uuid4())
        if fn == "time":
            now = time.time()
            if g(0) == "":
                r = str(int(now * 1000))
            elif g(0).startswith("/"):
                r = str(int(now * 1000) // int(g(0)[1:]))
            else:
                dt = datetime.fromtimestamp(now, tz=timezone.utc)
                r = dt.strftime(_java_fmt(g(0))).replace("{ms}", f"{dt.microsecond // 1000:03d}")
            if g(1):
                self[g(1)] = r
            return r
        if fn == "RandomString":
            r = "".join(random.choice(g(1) or string.ascii_letters) for _ in range(int(g(0) or 8)))
            if g(2):
                self[g(2)] = r
            return r
        if fn == "changeCase":
            return g(0).upper() if (g(1) or "UPPER").upper() == "UPPER" else g(0).lower()
        if fn == "urlencode":
            return quote_plus(g(0))
        if fn == "urldecode":
            return unquote_plus(g(0))
        return raw


def jsonpath(obj, expr):
    for name, idx, quoted in re.findall(r"\.([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]|\['((?:[^'\\]|\\.)*)'\]", expr[1:]):
        try:
            obj = obj[name] if name else (obj[int(idx)] if idx else obj[quoted])
        except (KeyError, IndexError, TypeError):
            return None
    if obj is None:
        return None
    if isinstance(obj, bool):
        return "true" if obj else "false"
    if isinstance(obj, (dict, list)):
        return json.dumps(obj, separators=(",", ":"))
    return str(obj)


class Failed(Exception):
    pass


def llm_metrics(text, ttft_ms, total_ms):
    chunks, usage = 0, None
    for line in (text or "").splitlines():
        t = line.strip()
        if t.startswith("data:") and "[DONE]" not in t:
            chunks += 1
        m = re.search(r'"(completion_tokens|output_tokens|eval_count|candidatesTokenCount)"\s*:\s*(\d+)', t)
        if m:
            usage = int(m.group(2))
    tokens = usage if usage is not None else chunks
    return tokens, ((total_ms - ttft_ms) / (tokens - 1) if tokens > 1 else 0.0)


class PerfForgeUser(HttpUser):
    abstract = True
    wait_time = constant(0)

    def fire(self, kind, name, ms, exc=None, length=0):
        self.environment.events.request.fire(request_type=kind, name=name, response_time=ms, response_length=length,
                                             exception=exc, context={})

    @contextmanager
    def transaction(self, name):
        t0 = time.time()
        try:
            yield
        except Failed as ex:
            self.fire("TRANSACTION", name, int((time.time() - t0) * 1000), ex)
            raise
        self.fire("TRANSACTION", name, int((time.time() - t0) * 1000))

    def think(self, ms, dev):
        base = int(P("think_ms", ms))
        dev = max(0, min(int(P("think_dev_pct", dev)), 100))
        d = base * dev // 100
        time.sleep(max(0, base - d + random.randint(0, 2 * d)) / 1000.0)

    def call(self, v, name, method, host, path, body="", headers=(), generated=(), extract=(), status=None,
             fail=(), corr=True, llm=None, must=()):
        for var, expr in generated:
            v[var] = v.ev(expr)
        url = base_url(host) + v.ev(path)
        hdrs = {k: v.ev(val) for k, val in headers}
        data = v.ev(body).encode("utf-8") if body else None
        t0 = time.time()
        first = None
        with self.client.request(method, url, data=data, headers=hdrs, name=name, catch_response=True,
                                 allow_redirects=False, stream=llm is not None) as r:
            if llm is not None:              # time to the first BODY byte = time to first token
                it = r.iter_content(chunk_size=1)
                head = next(it, b"")
                first = time.time() if head else None
                r._content = head + ((r.raw.read(decode_content=True) or b"") if head else b"")
                r._content_consumed = True
            text = r.text or ""
            errors = []
            htext = "".join(f"{k}: {val}\n" for k, val in r.headers.items())
            for var, kind, expr, match, where in extract:
                if kind == "json":
                    try:
                        val = jsonpath(json.loads(text), expr)
                    except ValueError:
                        val = None
                else:
                    flags = re.I if expr.startswith("(?i)") else 0
                    src = htext if where == "headers" else (url if where == "url" else text)
                    found = [m.group(1) for m in re.finditer(expr[4:] if flags else expr, src, flags | re.M)]
                    val = found[match - 1] if 0 < match <= len(found) else None
                v[var] = val if val is not None else f"{var}_NOT_FOUND"
                if val is None and corr:
                    errors.append(f"correlation {var} not found")
            if status and r.status_code != status:
                errors.append(f"expected HTTP {status}, got {r.status_code}")
            hit = [p for p in fail if p in text]
            if hit:
                errors.append("response body contains " + ", ".join(repr(h) for h in hit))
            miss = [p for p in must if p not in text]
            if miss:
                errors.append("response body is missing " + ", ".join(repr(m) for m in miss))
            if llm is not None:
                total = int((time.time() - t0) * 1000)
                ttft = int(((first or time.time()) - t0) * 1000)
                tokens, tpot = llm_metrics(text, ttft, total)
                if tokens == 0:
                    errors.append("LLM response had no tokens")
                self.fire("LLM", "TTFT | " + name, ttft, length=tokens)
                self.fire("LLM", "TPOT | " + name, int(round(tpot)), length=tokens)
            if llm is not None:              # count the whole streamed answer, not just the time to the headers
                r.request_meta["response_time"] = (time.time() - t0) * 1000
            if errors:
                r.failure("; ".join(errors))
                raise Failed("; ".join(errors))
            r.success()

    @task
    def journey(self):
        t0 = time.time()
        self.client.cookies.clear()          # like JMeter's cookie manager: clear each iteration
        row = next_row()
        if row is None:
            raise StopUser()
        v = Vars(row)
        loops = int(P("loops", "0") or 0)
        self._iter = getattr(self, "_iter", 0) + 1
        try:
            self.steps(v)
        except Failed:
            pass                              # like JMeter "start next loop" on error
        pacing = int(P("pacing_ms", PACING_MS))
        target = float(P("target_ipm", TARGET_IPM) or 0)
        if target > 0:                         # open model: whole test runs target_ipm iterations per minute
            users = max(1, self.environment.runner.user_count if self.environment.runner else 1)
            pacing = max(pacing, int(users * 60000 / target))
        left = pacing - int((time.time() - t0) * 1000)
        if left > 0:
            time.sleep(left / 1000.0)
        if loops and self._iter >= loops:
            raise StopUser()
'''


def _lit(x):
    return repr(x)


def to_locust(sc) -> str:
    cls = ident(f"{sc.app}User")
    L = []
    L.append(f'"""PerfForge - {sc.app} (Locust)  |  generated script, safe to edit.')
    L.append("")
    L.append("Smoke test (1 user x 2 iterations, no waits):")
    L.append(f"    loops=2 think_ms=0 pacing_ms=0 locust -f {sc.prefix}_{ident(sc.app)}_locust.py --headless -u 1 -r 1 -t 2m --csv smoke")
    L.append("Load test:")
    L.append(f"    locust -f {sc.prefix}_{ident(sc.app)}_locust.py --headless -u {max(sc.users, 10)} -r 2 -t {max(sc.duration_s, 600)}s --csv run --html report.html")
    L.append("Settings come from environment variables, like JMeter -J: think_ms, think_dev_pct, pacing_ms, target_ipm, loops,")
    L.append("data_file and each host (" + ", ".join(sc.hosts) + "). Transactions are reported as type TRANSACTION, AI metrics as type LLM.")
    L.append('"""')
    L.append(f"HOSTS = {_lit(sc.hosts)}")
    L.append(f"CSV_FILE = {_lit(sc.csv_file)}")
    L.append(f"CSV_COLUMNS = {_lit(sc.csv_columns)}")
    L.append(f"DATA_MODE = {_lit(sc.data_mode)}")
    L.append(f"PACING_MS = {int(sc.pacing_ms)}")
    L.append(f"TARGET_IPM = {float(sc.target_ipm or 0)}")
    L.append(RUNTIME)
    first = next(iter(sc.hosts), None)
    L.append("")
    L.append(f"class {cls}(PerfForgeUser):")
    L.append(f"    host = base_url({_lit(first)})" if first else "    host = 'http://localhost'")
    L.append("")
    L.append("    def steps(self, v):")
    if not sc.transactions:
        L.append("        pass")
    for i, t in enumerate(sc.transactions):
        call = f"self.{ident('tx_' + t.name).lower()}(v)"
        if t.repeat > 1:
            call = f"for _ in range({t.repeat}):\n            {call}"
        if t.percent < 100:
            call = f"if random.random() * 100 < {t.percent:.2f}:\n            " + call.replace("\n", "\n    ")
        L.append("        " + call)
    for t in sc.transactions:
        L.append("")
        L.append(f"    def {ident('tx_' + t.name).lower()}(self, v):")
        L.append(f"        with self.transaction({_lit(t.name)}):")
        if not t.requests:
            L.append("            pass")
        for r in t.requests:
            args = [_lit(r.name), _lit(r.method), _lit(r.host_var), _lit(r.path)]
            kw = []
            if r.body:
                kw.append(f"body={_lit(r.body)}")
            if r.headers:
                kw.append(f"headers={_lit([tuple(h) for h in r.headers])}")
            if r.generated:
                kw.append(f"generated={_lit([tuple(g) for g in r.generated])}")
            if r.extractors:
                kw.append("extract=" + _lit([(x.var, x.kind, x.expr, x.match, x.where) for x in r.extractors]))
            if r.assert_status:
                kw.append(f"status={r.assert_status}")
            if r.fail_patterns:
                kw.append(f"fail={_lit(r.fail_patterns)}")
            if r.must_contain:
                kw.append(f"must={_lit(r.must_contain)}")
            if not r.assert_correlations:
                kw.append("corr=False")
            if r.llm is not None:
                kw.append(f"llm={_lit(r.llm)}")
            L.append(f"            self.call(v, {', '.join(args)},")
            L.append("                      " + ",\n                      ".join(kw) + ")" if kw else "                      )")
        L.append(f"        self.think({t.think_ms}, {t.think_dev_pct})")
    return "\n".join(L) + "\n"
