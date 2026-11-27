"""Stand-ins for the APM query APIs (Datadog, Dynatrace, New Relic NerdGraph, App Insights query, Prometheus), answering in
each product's documented response shape with a CPU series that rises with load. They check the auth header each real
API needs. This tests PerfForge's connectors and analysis - not a live account."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

WINDOW = {"start": 0, "end": 60}
SEEN = []


def cpu_at(t):
    span = max(1, WINDOW["end"] - WINDOW["start"])
    return round(30 + 60 * (t - WINDOW["start"]) / span, 2)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _points(self, step=10):
        return list(range(int(WINDOW["start"]), int(WINDOW["end"]) + 1, step))

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        SEEN.append((u.path, dict(self.headers)))
        if u.path == "/api/v1/query":  # Datadog
            if not (self.headers.get("DD-API-KEY") and self.headers.get("DD-APPLICATION-KEY")):
                return self._send(403, {"errors": ["Forbidden"]})
            return self._send(200, {"status": "ok", "series": [{"metric": "system.cpu.user", "scope": "host:app-1",
                                                                "pointlist": [[t * 1000, cpu_at(t)] for t in self._points()]}]})
        if u.path == "/api/v2/metrics/query":  # Dynatrace
            if not (self.headers.get("Authorization") or "").startswith("Api-Token "):
                return self._send(401, {"error": {"code": 401}})
            pts = self._points()
            return self._send(200, {"totalCount": 1, "result": [{"metricId": q.get("metricSelector"), "data": [
                {"dimensions": ["HOST-1"], "timestamps": [t * 1000 for t in pts], "values": [cpu_at(t) for t in pts]}]}]})
        if u.path == "/api/v1/query_range":  # Prometheus
            pts = list(range(int(q["start"]), int(q["end"]) + 1, int(q.get("step", 60))))
            return self._send(200, {"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {"instance": "gpu-node-1"}, "values": [[t, str(cpu_at(t))] for t in pts]}]}})
        return self._send(404, {})

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        SEEN.append((u.path, dict(self.headers)))
        if u.path == "/graphql":  # New Relic
            if not self.headers.get("API-Key"):
                return self._send(401, {"errors": [{"message": "unauthorized"}]})
            rows = [{"beginTimeSeconds": t, "endTimeSeconds": t + 10, "average.cpuPercent": cpu_at(t)} for t in self._points()]
            return self._send(200, {"data": {"actor": {"account": {"nrql": {"results": rows}}}}})
        if u.path.startswith("/v1/apps/") and u.path.endswith("/query"):  # App Insights
            if not (self.headers.get("Authorization") or "").startswith("Bearer "):
                return self._send(401, {"error": {"code": "InvalidAuthenticationToken"}})
            from datetime import datetime, timezone
            rows = [[datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z"), cpu_at(t)] for t in self._points()]
            return self._send(200, {"tables": [{"name": "PrimaryResult", "columns": [{"name": "timestamp", "type": "datetime"},
                                                                                     {"name": "value", "type": "real"}], "rows": rows}]})
        return self._send(404, {})


def serve(port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
