"""A stand-in for AI providers (OpenAI / Azure / Anthropic / Gemini / Ollama request formats) used to test PerfForge's
AI mode without a real key. It records exactly what PerfForge sends, and answers with a canned scenario spec - the
kind of answer a real model gives for the AI Chat test app. It proves the plumbing, masking and validation; it does
not measure how good any real model is."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RECEIVED = []
APP_PORT = {"port": 8080}


def canned():
    return {"app": "AIChat", "base_url": f"http://127.0.0.1:{APP_PORT['port']}",
            "transactions": [
                {"name": "Login", "think_ms": 500, "requests": [{"method": "POST", "path": "/api/login",
                    "headers": {"Content-Type": "application/json"},
                    "body": "{\"username\":\"${p_username}\",\"password\":\"${p_password}\"}", "status": 200,
                    "extract": [{"var": "c_token", "jsonpath": "$.access_token"}]}]},
                {"name": "Start chat", "think_ms": 500, "requests": [{"method": "POST", "path": "/api/conversations",
                    "headers": {"Content-Type": "application/json", "Authorization": "Bearer ${c_token}"},
                    "body": "{\"model\":\"gpt-4o-mini\"}", "status": 200, "extract": [{"var": "c_conv", "jsonpath": "$.id"}]}]},
                {"name": "Ask", "think_ms": 1000, "requests": [{"method": "POST", "path": "/v1/chat/completions",
                    "headers": {"Content-Type": "application/json", "Authorization": "Bearer ${c_token}", "Accept": "text/event-stream"},
                    "body": "{\"model\":\"gpt-4o-mini\",\"conversation_id\":\"${c_conv}\",\"stream\":true,\"messages\":[{\"role\":\"user\",\"content\":\"${p_question}\"}]}",
                    "status": 200}]}],
            "data": {"p_username": ["asha", "ravi"], "p_password": ["Asha@123", "Ravi@123"],
                     "p_question": ["What is your refund policy?", "Where is my order?"]}}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        RECEIVED.append({"path": self.path, "headers": dict(self.headers), "body": body})
        text = "```json\n" + json.dumps(canned()) + "\n```"
        if "AUDIENCE" in json.dumps(body):
            text = "Overall: ready with risks. Login and chat met their targets; Ask Question missed its 6 s goal for 95% of users."
        if self.path.startswith("/v1/messages"):
            out = {"content": [{"type": "text", "text": text}], "usage": {"input_tokens": 900, "output_tokens": 400}}
        elif ":generateContent" in self.path:
            out = {"candidates": [{"content": {"parts": [{"text": text}]}}], "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 400}}
        elif self.path.startswith("/api/chat"):
            out = {"message": {"role": "assistant", "content": text}, "prompt_eval_count": 900, "eval_count": 400}
        else:
            out = {"choices": [{"message": {"role": "assistant", "content": text}}], "usage": {"prompt_tokens": 900, "completion_tokens": 400}}
        b = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def serve(port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
