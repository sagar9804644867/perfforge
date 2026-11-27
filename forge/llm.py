"""AI / LLM application testing: find LLM calls in a scenario and measure them the way AI apps are judged.

Metrics (same rules in every exporter and in the Groovy for JMeter):
  TTFT    time to first token  = time to the first response byte of a streamed answer
  tokens  output tokens        = usage.completion_tokens / output_tokens / eval_count when the API reports it,
                                 otherwise the number of streamed data: chunks
  TPOT    time per output token = (total - TTFT) / (tokens - 1)
  tok/s   output tokens per second over the whole answer
"""
from __future__ import annotations

import json
import re

# generation endpoints only; retrieval / embedding / RAG search calls are timed as ordinary requests (their own samplers)
LLM_PATH = re.compile(r"(/chat/completions|/completions|/v1/messages|/responses|/api/generate|/api/chat|/generate(_stream)?|"
                      r":(stream)?generateContent|/invoke(-with-response-stream)?|/converse(-stream)?|/ask|/chat)\b", re.I)
USAGE = re.compile(r'"(completion_tokens|output_tokens|eval_count|candidatesTokenCount)"\s*:\s*(\d+)')


def llm_metrics(text: str, ttft_ms: int, total_ms: int) -> dict:
    chunks, usage = 0, None
    for line in (text or "").splitlines():
        t = line.strip()
        if t.startswith("data:") and "[DONE]" not in t:
            chunks += 1
        m = USAGE.search(t)
        if m:
            usage = int(m.group(2))
    tokens = usage if usage is not None else chunks
    tpot = (total_ms - ttft_ms) / (tokens - 1) if tokens > 1 else 0.0
    tps = tokens * 1000.0 / total_ms if total_ms > 0 else 0.0
    return {"tokens": tokens, "ttft_ms": int(ttft_ms), "tpot_ms": round(tpot, 1), "tokens_per_s": round(tps, 1)}


def looks_like_llm(method: str, path: str, body: str, headers=()) -> dict | None:
    """Return {"stream": bool} when a request looks like a call to an LLM / AI endpoint."""
    if method.upper() != "POST":
        return None
    b = body or ""
    hit_body = any(k in b for k in ('"messages"', '"prompt"', '"contents"', '"inputText"', '"question"'))
    hit_path = bool(LLM_PATH.search(path or ""))
    accept_sse = any(k.lower() == "accept" and "event-stream" in (v or "") for k, v in headers)
    if not ((hit_path and hit_body) or accept_sse or ('"model"' in b and hit_body)):
        return None
    stream = accept_sse or bool(re.search(r'"stream"\s*:\s*true', b)) or "stream" in (path or "").lower()
    return {"stream": stream}


def mark_llm_requests(sc) -> int:
    """Flag LLM calls in a Scenario so every exporter adds the AI metrics. Returns how many were found."""
    n = 0
    for _, r in sc.requests():
        if r.llm is None:
            hit = looks_like_llm(r.method, r.path, r.body, r.headers)
            if hit:
                r.llm = hit
                n += 1
        else:
            n += 1
    return n


def prompts_csv(prompts: list[str]) -> str:
    """CSV of prompts for a prompt-variety test (column: prompt)."""
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["prompt"])
    for p in prompts:
        w.writerow([p])
    return buf.getvalue()


def parameterise_prompt(sc, column="prompt") -> int:
    """Replace the recorded user prompt in each LLM request body with ${prompt} from the CSV."""
    n = 0
    for _, r in sc.requests():
        if r.llm is None or not r.body.strip().startswith("{"):
            continue
        try:
            body = json.loads(r.body)
        except ValueError:
            continue
        msgs = body.get("messages")
        changed = False
        if isinstance(msgs, list):
            for m in reversed(msgs):
                if isinstance(m, dict) and m.get("role") == "user" and isinstance(m.get("content"), str):
                    m["content"] = "${" + column + "}"
                    changed = True
                    break
        elif isinstance(body.get("prompt"), str):
            body["prompt"] = "${" + column + "}"
            changed = True
        if changed:
            r.body = json.dumps(body)
            n += 1
    if n and column not in sc.csv_columns:
        sc.csv_columns.append(column)
        sc.csv_rows = [row + [""] for row in sc.csv_rows] if sc.csv_rows else []
    return n


# ------------------------------------------------------------------ LLM endpoint test without a recording
STYLES = {
    "openai": {"label": "OpenAI / OpenAI-compatible (vLLM, Groq, OpenRouter, LM Studio, TGI)", "path": "/v1/chat/completions"},
    "azure": {"label": "Azure OpenAI", "path": "/openai/deployments/{model}/chat/completions?api-version=2024-10-21"},
    "anthropic": {"label": "Anthropic Messages API", "path": "/v1/messages"},
    "gemini": {"label": "Google Gemini", "path": "/v1beta/models/{model}:streamGenerateContent?alt=sse"},
    "ollama": {"label": "Ollama", "path": "/api/chat"},
    "custom": {"label": "Custom chatbot / RAG API (JSON body with ${prompt})", "path": "/"},
}


def llm_endpoint_scenario(base_url: str, style: str, model: str, prompts: list[str], api_key_header: str = "",
                          stream: bool = True, system: str = "", max_tokens: int = 256, custom_path: str = "",
                          custom_body: str = "", app: str = "LLM"):
    """A ready scenario that hits an LLM endpoint with a CSV of prompts and measures TTFT / TPOT / tokens."""
    from forge.scenario import Request, Scenario, Transaction, slug
    m = re.match(r"(https?)://([^/:]+)(?::(\d+))?(/.*)?$", base_url.strip())
    if not m:
        raise ValueError("Enter the endpoint's base URL, e.g. https://api.openai.com or http://localhost:8000")
    base_path = (m.group(4) or "").rstrip("/")
    path = custom_path or STYLES.get(style, STYLES["custom"])["path"].replace("{model}", model)
    if base_path and not path.startswith(base_path):
        path = base_path + path
    headers = [("Content-Type", "application/json")]
    if stream:
        headers.append(("Accept", "text/event-stream"))
    if api_key_header.strip():
        k, _, v = api_key_header.partition(":")
        headers.append((k.strip(), v.strip()))
    if style == "anthropic":
        headers.append(("anthropic-version", "2023-06-01"))
        body = {"model": model, "max_tokens": max_tokens, "stream": stream, "messages": [{"role": "user", "content": "${prompt}"}]}
        if system:
            body["system"] = system
    elif style == "gemini":
        body = {"contents": [{"role": "user", "parts": [{"text": "${prompt}"}]}], "generationConfig": {"maxOutputTokens": max_tokens}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
    elif style == "ollama":
        body = {"model": model, "stream": stream, "messages": ([{"role": "system", "content": system}] if system else []) +
                [{"role": "user", "content": "${prompt}"}]}
    elif style == "custom":
        body = None
    else:
        body = {"model": model, "stream": stream, "max_tokens": max_tokens,
                "messages": ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": "${prompt}"}]}
        if stream and style == "openai":
            body["stream_options"] = {"include_usage": True}
        if style == "azure":
            body.pop("model")
    text = custom_body if style == "custom" else json.dumps(body)
    if "${prompt}" not in text:
        raise ValueError("The request body must contain ${prompt} where the question goes.")
    r = Request(name="01_01_POST_llm_answer", method="POST", host_var="host_llm", path=path, body=text, headers=headers,
                assert_status=200, fail_patterns=['"error":', '"error" :'], llm={"stream": stream},
                comment=f"{STYLES.get(style, {}).get('label', style)} - {model}")
    name = slug(app)
    sc = Scenario(name=f"PerfForge - {name} LLM", app=name, prefix="AI",
                  hosts={"host_llm": {"host": m.group(2), "protocol": m.group(1), "port": m.group(3) or ""}},
                  csv_columns=["prompt"], csv_rows=[[p] for p in prompts if p.strip()] or [["Hello"]],
                  csv_file=f"AI_{name}_prompts.csv", transactions=[Transaction(name=f"AI_{name}_01_Ask", requests=[r], think_ms=2000)])
    sc.notes.append("Each virtual user takes the next prompt from the CSV. The script measures TTFT, TPOT, output tokens and "
                    "tokens/s itself (JMeter and Locust: true first token; k6: first byte).")
    return sc
