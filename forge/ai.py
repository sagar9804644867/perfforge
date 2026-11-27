"""AI-assisted mode (bring your own key). Everything here is optional: the rule-based engine works without it.

Privacy rules, enforced in code:
  * the key is passed per call and never written to disk or logs
  * every text sent to a provider goes through mask() first (tokens, passwords, emails, cards, cookies, keys)
  * estimate() shows the approximate token cost before anything is sent
"""
from __future__ import annotations

import json
import re
import time

PROVIDERS = {
    "openai": {"label": "OpenAI", "models": ["gpt-4.1-mini", "gpt-4.1", "gpt-4o-mini", "gpt-4o"], "base": "https://api.openai.com/v1"},
    "anthropic": {"label": "Anthropic Claude", "models": ["claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5"], "base": "https://api.anthropic.com"},
    "azure": {"label": "Azure OpenAI", "models": ["(your deployment name)"], "base": "https://<resource>.openai.azure.com"},
    "gemini": {"label": "Google Gemini", "models": ["gemini-2.5-flash", "gemini-2.5-pro"], "base": "https://generativelanguage.googleapis.com/v1beta"},
    "ollama": {"label": "Ollama (local, free)", "models": ["llama3.1", "qwen2.5"], "base": "http://localhost:11434"},
    "compatible": {"label": "OpenAI-compatible (Groq, OpenRouter, LM Studio, vLLM...)", "models": ["(model id)"], "base": "https://<host>/v1"},
}
# Approximate list prices in USD per 1M tokens (input, output) - for the cost preview only; check your provider's page.
PRICES = {"gpt-4.1-mini": (0.40, 1.60), "gpt-4.1": (2.00, 8.00), "gpt-4o-mini": (0.15, 0.60), "gpt-4o": (2.50, 10.00),
          "gemini-2.5-flash": (0.30, 2.50), "gemini-2.5-pro": (1.25, 10.00)}

MASKS = [
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}"), "<JWT>"),
    (re.compile(r"(?i)(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 <TOKEN>"),
    (re.compile(r"(?i)(\"?(?:password|passwd|pwd|secret|api[_-]?key|apikey|client_secret|access_token|refresh_token|token|otp|pin|ssn|card(?:_?number)?|cvv)\"?\s*[:=]\s*\"?)([^\"&,\s}]{1,})"), r"\1<REDACTED>"),
    (re.compile(r"(?i)((?:cookie|set-cookie|x-api-key|api-key|x-csrf-token|authorization)\s*:\s*)([^\r\n]+)"), r"\1<REDACTED>"),
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}\b"), "<KEY>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<AWS_KEY>"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<EMAIL>"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "<NUMBER>"),
    (re.compile(r"\b[A-Fa-f0-9]{32,}\b"), "<HEX>"),
    # password-shaped words in free text: upper + lower + digit + symbol, no URL / path characters
    (re.compile(r"(?<![\w/:.@-])(?=[^\s/:'\"]*[a-z])(?=[^\s/:'\"]*[A-Z])(?=[^\s/:'\"]*\d)(?=[^\s/:'\"]*[@#$%^&*!?~+=])[^\s/:,;'\"()<>]{6,64}"), "<SECRET>"),
]


def mask(text: str):
    """Returns (masked text, number of values masked)."""
    n = 0
    out = text or ""
    for rx, rep in MASKS:
        out, k = rx.subn(rep, out)
        n += k
    return out, n


def estimate(prompt_chars: int, model: str, out_tokens: int = 2000, price=None) -> dict:
    """price: optional (input, output) USD per 1M tokens typed by the user; otherwise the approximate table."""
    tin = max(1, prompt_chars // 4)
    p = price or PRICES.get(model)
    usd = None if not p else round(tin / 1e6 * p[0] + out_tokens / 1e6 * p[1], 4)
    return {"input_tokens": tin, "output_tokens": out_tokens, "usd": usd,
            "note": "approximate (list price, ~4 characters per token)" if p else "price unknown for this model"}


class AIError(Exception):
    pass


def complete(provider: str, api_key: str, model: str, system: str, user: str, base_url: str = "", max_tokens: int = 4000,
             azure_api_version: str = "2024-10-21", timeout: int = 180) -> dict:
    """One chat completion. Returns {"text", "input_tokens", "output_tokens", "seconds"}."""
    import requests
    t0 = time.time()
    if provider in ("openai", "compatible", "azure"):
        if provider == "azure":
            url = f"{base_url.rstrip('/')}/openai/deployments/{model}/chat/completions?api-version={azure_api_version}"
            headers = {"api-key": api_key, "Content-Type": "application/json"}
        else:
            url = (base_url or PROVIDERS["openai"]["base"]).rstrip("/") + "/chat/completions"
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        body = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}], "temperature": 0}
        if provider != "azure":
            body["model"] = model
        body["max_tokens"] = max_tokens
        r = requests.post(url, headers=headers, json=body, timeout=timeout)
        j = _json(r)
        text = j["choices"][0]["message"]["content"]
        u = j.get("usage") or {}
        return {"text": text, "input_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens"), "seconds": round(time.time() - t0, 1)}
    if provider == "anthropic":
        url = (base_url or PROVIDERS["anthropic"]["base"]).rstrip("/") + "/v1/messages"
        r = requests.post(url, headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"},
                          json={"model": model, "max_tokens": max_tokens, "system": system, "temperature": 0,
                                "messages": [{"role": "user", "content": user}]}, timeout=timeout)
        j = _json(r)
        text = "".join(b.get("text", "") for b in j.get("content", []) if b.get("type") == "text")
        u = j.get("usage") or {}
        return {"text": text, "input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens"), "seconds": round(time.time() - t0, 1)}
    if provider == "gemini":
        url = (base_url or PROVIDERS["gemini"]["base"]).rstrip("/") + f"/models/{model}:generateContent"
        r = requests.post(url, headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                          json={"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": [{"text": user}]}],
                                "generationConfig": {"temperature": 0, "maxOutputTokens": max_tokens}}, timeout=timeout)
        j = _json(r)
        text = "".join(p.get("text", "") for p in j["candidates"][0]["content"]["parts"])
        u = j.get("usageMetadata") or {}
        return {"text": text, "input_tokens": u.get("promptTokenCount"), "output_tokens": u.get("candidatesTokenCount"), "seconds": round(time.time() - t0, 1)}
    if provider == "ollama":
        url = (base_url or PROVIDERS["ollama"]["base"]).rstrip("/") + "/api/chat"
        r = requests.post(url, json={"model": model, "stream": False, "options": {"temperature": 0},
                                     "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}, timeout=timeout)
        j = _json(r)
        return {"text": j["message"]["content"], "input_tokens": j.get("prompt_eval_count"), "output_tokens": j.get("eval_count"),
                "seconds": round(time.time() - t0, 1)}
    raise AIError(f"unknown provider {provider}")


def _json(r):
    if r.status_code >= 400:
        raise AIError(f"HTTP {r.status_code}: {r.text[:300]}")
    try:
        return r.json()
    except ValueError:
        raise AIError("provider did not return JSON")


def _extract_json(text):
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", t, re.S)
    if m:
        t = m.group(1)
    else:
        i, j = t.find("{"), t.rfind("}")
        t = t[i:j + 1] if i >= 0 else t
    return json.loads(t)


# ------------------------------------------------------------------ requirements -> scenario
SPEC_SYSTEM = """You are a senior performance test engineer. Turn the user's description of an application journey into a
load-test scenario. Reply with ONE JSON object only, no prose, in exactly this shape:
{"app": "ShortName", "base_url": "https://host[:port]",
 "transactions": [{"name": "Login", "think_ms": 2000, "requests": [
   {"method": "POST", "path": "/api/login", "headers": {"Content-Type": "application/json"},
    "body": "{\\"username\\":\\"${p_username}\\",\\"password\\":\\"${p_password}\\"}",
    "status": 200,
    "extract": [{"var": "c_token", "jsonpath": "$.access_token"}]}]}],
 "data": {"p_username": ["user1", "user2"], "p_password": ["Secret1", "Secret2"]}}
Rules:
- Use ${c_name} for values taken from an earlier response, and define each with "extract" (jsonpath like $.a.b[0].c,
  or "regex" with one capture group) on the response that returns it.
- Use ${p_name} for test data the user types, and list example values under "data".
- Use ${__UUID()} for client-generated ids and ${__time()} for epoch milliseconds.
- Bodies are strings. Include auth headers like "Authorization": "Bearer ${c_token}" where needed.
- Only use endpoints the description gives or clearly implies. Never invent hosts.
- For LLM/chat endpoints that stream, add "Accept": "text/event-stream" and "stream": true in the JSON body if the API supports it."""


def requirements_to_scenario(text: str, provider: str, api_key: str, model: str, base_url: str = "", prefix: str = "API"):
    """Ask the model for a scenario spec, then validate it into a Scenario. Returns (Scenario, info)."""
    masked, n = mask(text)
    out = complete(provider, api_key, model, SPEC_SYSTEM, masked, base_url=base_url)
    spec = _extract_json(out["text"])
    sc = spec_to_scenario(spec, prefix=prefix)
    sc.notes.append(f"Built with AI ({PROVIDERS.get(provider, {}).get('label', provider)} {model}). {n} sensitive values were "
                    "masked before sending. Review every request before a load test.")
    return sc, {"masked_values": n, "usage": {k: out[k] for k in ("input_tokens", "output_tokens", "seconds")}, "raw": out["text"]}


def spec_to_scenario(spec: dict, prefix: str = "API"):
    from forge.scenario import Extractor, Request, Scenario, Transaction, slug
    app = slug(spec.get("app") or "App")
    m = re.match(r"(https?)://([^/:]+)(?::(\d+))?(/.*)?$", spec.get("base_url") or "")
    if not m:
        raise AIError("the AI answer has no valid base_url")
    base_path = (m.group(4) or "").rstrip("/")
    sc = Scenario(name=f"PerfForge - {app}", app=app, prefix=prefix,
                  hosts={"host_api": {"host": m.group(2), "protocol": m.group(1), "port": m.group(3) or ""}})
    for i, t in enumerate(spec.get("transactions") or [], start=1):
        tx = Transaction(name=f"{prefix}_{app}_{i:02d}_{slug(t.get('name') or 'Step', 40)}", think_ms=int(t.get("think_ms") or 1000))
        for j, rq in enumerate(t.get("requests") or [], start=1):
            method = str(rq.get("method") or "GET").upper()
            path = str(rq.get("path") or "/")
            if path.startswith("http"):
                pm = re.match(r"https?://[^/]+(/.*)?$", path)
                path = (pm.group(1) if pm else "/") or "/"
            body = rq.get("body") or ""
            if isinstance(body, (dict, list)):
                body = json.dumps(body)
            r = Request(name=f"{i:02d}_{j:02d}_{method}_{slug(path.strip('/').split('?')[0].replace('/', '_'), 30) or 'root'}",
                        method=method, host_var="host_api", path=base_path + path, body=str(body),
                        headers=[(k, str(v)) for k, v in (rq.get("headers") or {}).items()],
                        assert_status=int(rq["status"]) if str(rq.get("status", "")).isdigit() else None,
                        fail_patterns=['"error":"', '"error": "', '"errors":['])
            for x in rq.get("extract") or []:
                if x.get("jsonpath"):
                    r.extractors.append(Extractor(x["var"], "json", x["jsonpath"]))
                elif x.get("regex"):
                    r.extractors.append(Extractor(x["var"], "regex", x["regex"], 1, x.get("where", "body")))
            tx.requests.append(r)
        sc.transactions.append(tx)
    data = spec.get("data") or {}
    cols = [k for k in data if isinstance(data[k], list) and data[k]]
    sc.csv_columns = cols
    sc.csv_rows = [[str(data[c][i % len(data[c])]) for c in cols] for i in range(max([len(data[c]) for c in cols] or [0]))]
    sc.csv_file = f"{prefix}_{app}_data.csv"
    return sc


# ------------------------------------------------------------------ report narrative
REPORT_SYSTEM = """You write performance test summaries. Given test results as JSON, write for the AUDIENCE given.
stakeholders: 5-8 short plain-language sentences - overall verdict first (ready / ready with risks / not ready), which
business transactions met or missed their SLA, the main risk and the recommended next step. No jargon, no percentiles
beyond '95% of users'. engineers: concise technical findings - bottleneck hypotheses linking response times, errors and
APM metrics, with the evidence numbers. Never invent numbers that are not in the JSON."""


def narrative(results: dict, audience: str, provider: str, api_key: str, model: str, base_url: str = "") -> str:
    payload, _ = mask(json.dumps(results, default=str)[:60000])
    out = complete(provider, api_key, model, REPORT_SYSTEM, f"AUDIENCE: {audience}\nRESULTS:\n{payload}", base_url=base_url, max_tokens=1200)
    return out["text"].strip()
