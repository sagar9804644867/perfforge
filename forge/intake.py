"""Scenarios without a recording: OpenAPI 3 / Swagger 2 specs and Postman v2.x collections (rule-based, no AI).

What gets wired automatically:
  * login / token operations first; their token goes into "Authorization: Bearer ..." of every secured call
  * an id returned by a POST (or any earlier call) feeds the {id} path parameter or <resource>_id body field of later calls
  * other path / query / body inputs become CSV parameters seeded with the spec's examples
  * Postman: {{variables}}, folder = transaction, pm.environment.set(..) test scripts become extractors
"""
from __future__ import annotations

import json
import re

from forge.scenario import Extractor, Request, Scenario, Transaction, slug

TOKEN_KEYS = ("access_token", "accessToken", "token", "id_token", "jwt", "auth_token", "authToken", "sessionToken")
LOGIN_RE = re.compile(r"(login|signin|sign-in|token|auth|session)", re.I)


def _load(text):
    text = text.strip()
    if text.startswith("{"):
        return json.loads(text)
    import yaml
    return yaml.safe_load(text)


def _ref(spec, node, depth=0):
    if isinstance(node, dict) and "$ref" in node and depth < 20:
        cur = spec
        for part in node["$ref"].lstrip("#/").split("/"):
            cur = cur.get(part, {}) if isinstance(cur, dict) else {}
        return _ref(spec, cur, depth + 1)
    return node


def _example(spec, schema, name="", depth=0):
    schema = _ref(spec, schema or {})
    if depth > 6:
        return None
    if "example" in schema:
        return schema["example"]
    if schema.get("examples"):
        ex = schema["examples"]
        return ex[0] if isinstance(ex, list) else next(iter(ex.values()), None)
    if "default" in schema:
        return schema["default"]
    if schema.get("enum"):
        return schema["enum"][0]
    for k in ("allOf", "oneOf", "anyOf"):
        if schema.get(k):
            if k == "allOf":
                out = {}
                for s in schema[k]:
                    v = _example(spec, s, name, depth + 1)
                    if isinstance(v, dict):
                        out.update(v)
                return out
            return _example(spec, schema[k][0], name, depth + 1)
    t = schema.get("type") or ("object" if "properties" in schema else "string")
    if t == "object":
        return {k: _example(spec, v, k, depth + 1) for k, v in (schema.get("properties") or {}).items()}
    if t == "array":
        return [_example(spec, schema.get("items", {}), name, depth + 1)]
    if t in ("integer", "number"):
        return 1
    if t == "boolean":
        return True
    fmt = schema.get("format", "")
    if fmt == "date-time":
        return "2026-01-15T10:00:00Z"
    if fmt == "date":
        return "2026-01-15"
    if fmt == "email" or "email" in name.lower():
        return "user1@example.com"
    if fmt == "uuid":
        return "3fa85f64-5717-4562-b3fc-2c963f66afa6"
    if "password" in name.lower():
        return "Password@123"
    return f"sample_{name}" if name else "sample"


def _resp_schema(spec, op):
    for code, r in sorted((op.get("responses") or {}).items()):
        if str(code).startswith("2"):
            r = _ref(spec, r)
            content = r.get("content") or {}
            for mt, c in content.items():
                if "json" in mt:
                    return int(code) if str(code).isdigit() else 200, _ref(spec, c.get("schema", {}))
            if "schema" in r:  # Swagger 2
                return int(code) if str(code).isdigit() else 200, _ref(spec, r["schema"])
            return int(code) if str(code).isdigit() else 200, {}
    return 200, {}


def _props_of(spec, schema, depth=0):
    """[(jsonpath, name)] of the scalar fields of a schema (to find ids and tokens)."""
    schema = _ref(spec, schema or {})
    out = []
    if depth > 4:
        return out
    for k, v in (schema.get("properties") or {}).items():
        v = _ref(spec, v)
        if (v.get("type") or ("object" if "properties" in v else "string")) == "object":
            out += [(f".{k}{p}", n) for p, n in _props_of(spec, v, depth + 1)]
        else:
            out.append((f".{k}", k))
    for k in ("allOf",):
        for s in schema.get(k, []):
            out += _props_of(spec, s, depth + 1)
    return out


def _singular(w):
    w = w.lower()
    return w[:-3] + "y" if w.endswith("ies") else (w[:-1] if w.endswith("s") and len(w) > 3 else w)


def from_openapi(text: str, app: str = "", prefix: str = "API") -> Scenario:
    spec = _load(text)
    title = (spec.get("info") or {}).get("title") or "API"
    sc = Scenario(name=f"PerfForge - {title}", app=app or slug(title.replace(" ", "")), prefix=prefix)
    if spec.get("servers"):
        url = spec["servers"][0].get("url", "http://localhost")
        for k, v in (spec["servers"][0].get("variables") or {}).items():
            url = url.replace("{" + k + "}", str(v.get("default", "")))
    else:
        scheme = (spec.get("schemes") or ["https"])[0]
        url = f"{scheme}://{spec.get('host', 'localhost')}{spec.get('basePath', '')}"
    m = re.match(r"(https?)://([^/:]+)(?::(\d+))?(/.*)?$", url)
    proto, host, port, base_path = (m.group(1), m.group(2), m.group(3) or "", (m.group(4) or "").rstrip("/")) if m else ("https", "localhost", "", "")
    sc.hosts = {"host_api": {"host": host, "protocol": proto, "port": port}}
    ops = []
    for path, item in (spec.get("paths") or {}).items():
        shared = item.get("parameters", [])
        for method in ("get", "post", "put", "patch", "delete"):
            if method in item:
                ops.append((path, method.upper(), item[method], shared))
    # login / token operations first, then spec order
    ops.sort(key=lambda o: 0 if (o[1] == "POST" and LOGIN_RE.search(o[0] + " " + (o[2].get("operationId") or ""))) else 1)
    produced = {}        # name -> (var, request) ids/tokens returned by earlier operations
    token_var = None
    params = {}          # csv column -> example
    secured_default = bool(spec.get("security"))
    for i, (path, method, op, shared) in enumerate(ops, start=1):
        opid = op.get("operationId") or f"{method}_{path}"
        tname = f"{prefix}_{slug(sc.app)}_{i:02d}_{slug(op.get('summary') or opid, 40)}"
        r = Request(name=f"{i:02d}_01_{method}_{slug(path.strip('/').replace('/', '_'), 30) or 'root'}", method=method,
                    host_var="host_api", path=base_path + path, comment=f"{method} {path} ({opid})")
        # parameters
        qs = []
        for prm in [_ref(spec, p) for p in shared + (op.get("parameters") or [])]:
            loc, nm = prm.get("in"), prm.get("name", "")
            ex = prm.get("example", _example(spec, prm.get("schema", prm), nm))
            if loc == "path":
                ref = _link(nm, path, produced) or _csv(params, nm, ex)
                r.path = r.path.replace("{" + nm + "}", ref)
            elif loc == "query" and (prm.get("required") or prm.get("example") is not None):
                qs.append(f"{nm}={_link(nm, path, produced) or _csv(params, nm, ex)}")
            elif loc == "header" and prm.get("required"):
                r.headers.append((nm, _csv(params, nm, ex)))
            elif loc == "body":  # Swagger 2 body parameter
                op = dict(op, requestBody={"content": {"application/json": {"schema": prm.get("schema", {})}}})
        if qs:
            r.path += "?" + "&".join(qs)
        # body
        rb = _ref(spec, op.get("requestBody") or {})
        for mt, c in (rb.get("content") or {}).items():
            ex = c.get("example") or (next(iter((c.get("examples") or {}).values()), {}) or {}).get("value") \
                or _example(spec, c.get("schema", {}))
            if "json" in mt and isinstance(ex, (dict, list)):
                r.body = json.dumps(_wire_body(ex, produced, params, path), indent=None)
                r.headers.append(("Content-Type", "application/json"))
            elif "form" in mt and isinstance(ex, dict):
                r.body = "&".join(f"{k}={_csv(params, k, v)}" for k, v in ex.items())
                r.headers.append(("Content-Type", "application/x-www-form-urlencoded"))
            break
        r.headers.append(("Accept", "application/json"))
        secured = op.get("security", spec.get("security")) if "security" in op else secured_default
        if token_var and (secured or secured is None or not LOGIN_RE.search(path)):
            r.headers.append(("Authorization", "Bearer ${" + token_var + "}"))
        status, schema = _resp_schema(spec, op)
        r.assert_status = status
        r.fail_patterns = ['"error":"', '"error": "', '"errors":[']
        # what this response gives later calls
        for jp, nm in _props_of(spec, schema):
            if nm in TOKEN_KEYS and not token_var:
                token_var = "c_" + nm
                r.extractors.append(Extractor(token_var, "json", "$" + jp))
            elif re.fullmatch(r"(id|.*_id|.*Id|.*Number|.*_no|uuid|key)", nm) and method in ("POST", "PUT", "GET") and jp.count(".") == 1:
                res = _singular(path.rstrip("/").split("/")[-1]) if "{" not in path.rstrip("/").split("/")[-1] else None
                var = "c_" + (res + "_" + nm if res and nm == "id" else nm)
                var = re.sub(r"\W", "_", var)
                if var not in [x.var for x in r.extractors] and method == "POST":
                    r.extractors.append(Extractor(var, "json", "$" + jp))
                    produced[nm.lower()] = var
                    if res:
                        produced[res + "id"] = var
                        produced[res + "_id"] = var
        sc.transactions.append(Transaction(name=tname, requests=[r], think_ms=1000))
    sc.csv_columns = list(params)
    sc.csv_rows = [[str(v) for v in params.values()]] if params else []
    sc.csv_file = f"{prefix}_{slug(sc.app)}_data.csv"
    sc.notes.append(f"Built from the OpenAPI spec '{title}' ({len(ops)} operations). Review the CSV values: they are the spec's examples.")
    return sc


def _csv(params, name, example):
    col = "p_" + re.sub(r"\W", "_", name)
    params.setdefault(col, "" if example is None else (json.dumps(example) if isinstance(example, (dict, list)) else example))
    return "${" + col + "}"


def _link(name, path, produced):
    n = name.lower().replace("-", "_")
    if n in produced:
        return "${" + produced[n] + "}"
    if n == "id":
        segs = [s for s in path.split("/") if s and "{" not in s]
        if segs and _singular(segs[-1]) + "id" in produced:
            return "${" + produced[_singular(segs[-1]) + "id"] + "}"
    return None


def _wire_body(ex, produced, params, path, key=""):
    if isinstance(ex, dict):
        return {k: _wire_body(v, produced, params, path, k) for k, v in ex.items()}
    if isinstance(ex, list):
        return [_wire_body(v, produced, params, path, key) for v in ex[:1]]
    k = key.lower()
    if k in produced:
        return "${" + produced[k] + "}"
    if k.endswith("_id") or k.endswith("id"):
        res = re.sub(r"_?id$", "", k)
        if res + "id" in produced:
            return "${" + produced[res + "id"] + "}"
    if isinstance(ex, str) and key:
        return _csv(params, key, ex)
    return ex


# ------------------------------------------------------------------ Postman
PM_SET_START = re.compile(r"pm\.(?:environment|collectionVariables|globals|variables)\.set\(\s*['\"]([\w.-]+)['\"]\s*,\s*")


def _pm_sets(src):
    """[(variable, expression)] for every pm.*.set("name", <expression>) - expression read up to its matching ')'."""
    out = []
    for m in PM_SET_START.finditer(src):
        depth, i = 1, m.end()
        while i < len(src) and depth:
            depth += {"(": 1, ")": -1}.get(src[i], 0)
            i += 1
        out.append((m.group(1), src[m.end():i - 1].strip()))
    return out


def _pm_expr_to_jsonpath(expr):
    e = expr.strip()
    m = re.match(r"(?:pm\.response\.json\(\)|jsonData|responseJson|data|json|body|res)((?:\.[A-Za-z_]\w*|\[\d+\]|\[['\"][^'\"]+['\"]\])+)$", e)
    if not m:
        return None
    return "$" + re.sub(r"\[\"([^\"]+)\"\]", r"['\1']", m.group(1))


def _pm(s):
    return re.sub(r"\{\{\s*([\w.-]+)\s*\}\}", lambda m: "${" + m.group(1) + "}", s or "")


def from_postman(text: str, app: str = "", prefix: str = "API", environment: str = "") -> Scenario:
    col = json.loads(text)
    info = col.get("info") or {}
    name = info.get("name") or "Collection"
    sc = Scenario(name=f"PerfForge - {name}", app=app or slug(name.replace(" ", "")), prefix=prefix)
    variables = {v.get("key"): v.get("value", "") for v in col.get("variable", []) if v.get("key")}
    if environment:
        env = json.loads(environment)
        variables.update({v.get("key"): v.get("value", "") for v in env.get("values", []) if v.get("key") and v.get("enabled", True)})
    set_by_script = set()
    hosts = {}

    def walk(items, folder=None):
        for it in items:
            if "item" in it:
                walk(it["item"], it.get("name"))
                continue
            rq = it.get("request") or {}
            if isinstance(rq, str):
                rq = {"method": "GET", "url": rq}
            url = rq.get("url") or ""
            raw = url if isinstance(url, str) else (url.get("raw") or "")
            raw = _pm(raw)
            for k, v in variables.items():  # a base-URL variable like {{baseUrl}} resolves to the host
                if isinstance(v, str) and re.match(r"https?://", v):
                    raw = raw.replace("${" + k + "}", v)
            m = re.match(r"(https?)://([^/:?]+)(?::(\d+))?(.*)$", raw)
            if not m:
                continue
            hv = "host_" + slug(m.group(2).replace(".", "_"), 30).lower()
            hosts.setdefault(hv, {"host": m.group(2), "protocol": m.group(1), "port": m.group(3) or ""})
            method = (rq.get("method") or "GET").upper()
            r = Request(name=f"{len(sc.transactions) + 1:02d}_01_{method}_{slug(it.get('name', ''), 30)}", method=method,
                        host_var=hv, path=m.group(4) or "/", comment=it.get("name", ""))
            for h in rq.get("header", []) or []:
                if not h.get("disabled"):
                    r.headers.append((h.get("key"), _pm(h.get("value", ""))))
            auth = rq.get("auth") or col.get("auth") or {}
            if auth.get("type") == "bearer":
                tok = next((x.get("value") for x in auth.get("bearer", []) if x.get("key") == "token"), "")
                r.headers.append(("Authorization", "Bearer " + _pm(tok)))
            body = rq.get("body") or {}
            if body.get("mode") == "raw":
                r.body = _pm(body.get("raw", ""))
                if r.body.strip().startswith(("{", "[")) and not any(k.lower() == "content-type" for k, _ in r.headers):
                    r.headers.append(("Content-Type", "application/json"))
            elif body.get("mode") == "urlencoded":
                r.body = "&".join(f"{p['key']}={_pm(p.get('value', ''))}" for p in body.get("urlencoded", []) if not p.get("disabled"))
                r.headers.append(("Content-Type", "application/x-www-form-urlencoded"))
            for ev in it.get("event", []) or []:
                if ev.get("listen") == "test":
                    src = "\n".join((ev.get("script") or {}).get("exec", []))
                    for var, expr in _pm_sets(src):
                        jp = _pm_expr_to_jsonpath(expr)
                        if jp:
                            r.extractors.append(Extractor(var, "json", jp))
                            set_by_script.add(var)
                    for inc in re.findall(r"to\.include\(\s*['\"]([^'\"]+)['\"]\s*\)", src):
                        r.must_contain.append(inc)
                    sm = re.search(r"to\.have\.status\((\d{3})\)|response\.code\)\.to\.(?:eql|equal)\((\d{3})\)", src)
                    if sm:
                        r.assert_status = int(sm.group(1) or sm.group(2))
            r.fail_patterns = ['"error":"', '"error": "', '"errors":[']
            tname = f"{prefix}_{slug(sc.app)}_{len(sc.transactions) + 1:02d}_{slug(it.get('name') or 'Request', 40)}"
            sc.transactions.append(Transaction(name=tname, requests=[r], think_ms=1000))

    walk(col.get("item", []))
    sc.hosts = hosts
    used = set()
    for _, r in sc.requests():
        for t in [r.path, r.body] + [v for _, v in r.headers]:
            used.update(re.findall(r"\$\{([\w.-]+)\}", t or ""))
    data = [v for v in sorted(used) if v not in set_by_script]
    sc.csv_columns = data
    sc.csv_rows = [[str(variables.get(v, "")) for v in data]] if data else []
    sc.csv_file = f"{prefix}_{slug(sc.app)}_data.csv"
    sc.notes.append(f"Built from the Postman collection '{name}'. Variables set by test scripts became extractors; "
                    f"the rest ({', '.join(data) or 'none'}) are CSV columns seeded with their current values.")
    return sc
