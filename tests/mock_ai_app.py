"""Strict mock of an AI chatbot / RAG application, plus a client that records it through a proxy.

  POST /api/login                 -> {"access_token": random}
  POST /api/conversations         -> {"id": "conv_<random>"}            (Bearer required)
  POST /api/rag/search            -> top documents for a query           (Bearer required)
  GET  /api/conversations/{id}    -> the conversation, only for its owner
  POST /v1/chat/completions       -> OpenAI-style streaming answer (text/event-stream) for that conversation:
                                     first token after FIRST_TOKEN_MS, then one token every TOKEN_MS, usage in the last chunk.
  A wrong conversation id or token gives HTTP 200 with {"error": ...} in the stream - the case only body checks catch.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

USERS = {"asha": "Asha@123", "ravi": "Ravi@123", "neha": "Neha@123"}
S = {"tokens": {}, "convs": {}, "first_token_ms": 150, "token_ms": 15, "tokens_out": 24}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        user = self._user()
        if not user:
            return self._json(401, {"error": "unauthorized"})
        if self.path.startswith("/api/conversations/"):
            cid = self.path.rsplit("/", 1)[-1].split("?")[0]
            if S["convs"].get(cid) != user:
                return self._json(404, {"error": "conversation not found"})
            return self._json(200, {"id": cid, "messages": [], "owner": user})
        if self.path.startswith("/api/health"):
            return self._json(200, {"status": "up"})
        return self._json(404, {"error": "not found"})

    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _user(self):
        a = self.headers.get("Authorization", "")
        return S["tokens"].get(a[7:]) if a.startswith("Bearer ") else None

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/api/login":
            if USERS.get(body.get("username")) != body.get("password"):
                return self._json(401, {"error": "invalid credentials"})
            tok = secrets.token_urlsafe(24)
            S["tokens"][tok] = body["username"]
            return self._json(200, {"access_token": tok, "expires_in": 3600})
        user = self._user()
        if not user:
            return self._json(401, {"error": "unauthorized"})
        if self.path == "/api/conversations":
            cid = "conv_" + secrets.token_hex(8)
            S["convs"][cid] = user
            return self._json(200, {"id": cid, "model": body.get("model", "gpt-4o-mini")})
        if self.path == "/api/rag/search":
            time.sleep(0.04)
            return self._json(200, {"documents": [{"id": "kb-17", "score": 0.91, "title": "Refund policy"},
                                                  {"id": "kb-04", "score": 0.83, "title": "Shipping times"}]})
        if self.path == "/v1/chat/completions":
            cid = body.get("conversation_id")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            if S["convs"].get(cid) != user:
                self.wfile.write(b'data: {"error": "conversation not found"}\n\n')
                return
            time.sleep(S["first_token_ms"] / 1000)
            words = ("Our refund policy allows returns within thirty days of delivery when the item is unused and "
                     "in its original packaging so you can").split()
            for i in range(S["tokens_out"]):
                chunk = {"id": "chatcmpl-1", "object": "chat.completion.chunk",
                         "choices": [{"index": 0, "delta": {"content": words[i % len(words)] + " "}}]}
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.flush()
                time.sleep(S["token_ms"] / 1000)
            usage = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 42, "completion_tokens": S["tokens_out"], "total_tokens": 42 + S["tokens_out"]}}
            self.wfile.write(("data: " + json.dumps(usage) + "\n\ndata: [DONE]\n\n").encode())
            return
        return self._json(404, {"error": "not found"})


def serve(port: int):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def run_client(base, proxy, session_dir, user, pwd, question, think=0.3):
    import requests
    s = requests.Session()
    s.trust_env = False
    s.proxies = {"http": proxy, "https": proxy}

    def step(name):
        with open(os.path.join(session_dir, "step.txt"), "w") as fh:
            fh.write(name)
        time.sleep(think)

    step("Login")
    tok = s.post(base + "/api/login", json={"username": user, "password": pwd}).json()["access_token"]
    h = {"Authorization": "Bearer " + tok}
    step("New Chat")
    cid = s.post(base + "/api/conversations", json={"model": "gpt-4o-mini"}, headers=h).json()["id"]
    step("Ask Question")
    s.post(base + "/api/rag/search", json={"query": question, "top_k": 2}, headers=h)
    r = s.post(base + "/v1/chat/completions", headers={**h, "Accept": "text/event-stream"},
               json={"model": "gpt-4o-mini", "conversation_id": cid, "stream": True,
                     "messages": [{"role": "system", "content": "You are a helpful support assistant."},
                                  {"role": "user", "content": question}]})
    return r.text
