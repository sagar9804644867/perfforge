"""Strict mock of an SAP Fiori / S/4HANA OData app (Gateway style) + a client that records it through a proxy.

What makes it strict, like a real SAP Gateway:
  * login (POST /sap/bc/ui5_ui5/ui2/ushell/shells/abap/FioriLaunchpad.html with sap-user / sap-password form fields)
    sets SAP_SESSIONID_<SID>_<client> and sap-usercontext cookies
  * every modifying call needs the x-csrf-token fetched with "x-csrf-token: Fetch" in THIS session
  * the purchase order is created inside an OData $batch (multipart/mixed changeset); the new PO number comes back
    inside the multipart response and the next request reads that PO
  * a request with a stale token gets HTTP 403 "CSRF token validation failed", like SAP
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

USERS = {"S4USER1": "Welcome1", "S4USER2": "Welcome2", "S4USER3": "Welcome3"}
SID = "SAP_SESSIONID_S4H_100"
SVC = "/sap/opu/odata/sap/ZMM_PO_SRV"
S = {"sessions": {}, "pos": {}, "seq": [4500001000]}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json", headers=None):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        for k, v in (headers or {}).items():
            if isinstance(v, list):
                for x in v:
                    self.send_header(k, x)
            else:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def _sess(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == SID and v in S["sessions"]:
                return S["sessions"][v]
        return None

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n).decode("utf-8", "replace") if n else ""

    def do_GET(self):
        path = self.path.split("?")[0]
        if path.endswith("FioriLaunchpad.html"):
            return self._send(200, "<html><title>SAP Fiori launchpad</title><form method=post></form></html>", "text/html")
        s = self._sess()
        if not s:
            return self._send(401, '{"error":{"code":"/IWFND/CM/401","message":{"value":"Unauthorized"}}}')
        if path == SVC + "/" or path == SVC:
            hdr = {"sap-contextid": s["ctx"]}
            if (self.headers.get("x-csrf-token") or "").lower() == "fetch":
                s["csrf"] = secrets.token_urlsafe(18) + "=="
                hdr["x-csrf-token"] = s["csrf"]
            return self._send(200, json.dumps({"d": {"EntitySets": ["PurchaseOrderSet", "VendorSet"]}}), headers=hdr)
        if path == SVC + "/VendorSet":
            return self._send(200, json.dumps({"d": {"results": [{"VendorId": "100045", "Name": "Tata Steel"},
                                                                 {"VendorId": "100046", "Name": "Infra Parts"}]}}))
        m = re.match(re.escape(SVC) + r"/PurchaseOrderSet\('(\d+)'\)$", path)
        if m:
            po = S["pos"].get(m.group(1))
            if not po or po["owner"] != s["user"]:
                return self._send(404, '{"error":{"code":"/IWBEP/CM_MGW_RT/020","message":{"value":"Resource not found"}}}')
            return self._send(200, json.dumps({"d": po}))
        return self._send(404, "{}")

    def do_POST(self):
        path = self.path.split("?")[0]
        body = self._body()
        if path.endswith("FioriLaunchpad.html"):
            f = {k: v[0] for k, v in parse_qs(body).items()}
            if USERS.get(f.get("sap-user")) != f.get("sap-password"):
                return self._send(401, "Logon failed", "text/plain")
            sid = secrets.token_urlsafe(32)
            S["sessions"][sid] = {"user": f["sap-user"], "csrf": None, "ctx": "SID:ANON:s4h_" + secrets.token_hex(8)}
            return self._send(200, "<html>Fiori launchpad</html>", "text/html",
                              {"Set-Cookie": [f"{SID}={sid}; path=/; HttpOnly", "sap-usercontext=sap-client=100; path=/"]})
        s = self._sess()
        if not s:
            return self._send(401, "{}")
        tok = self.headers.get("x-csrf-token") or ""
        if not s["csrf"] or tok != s["csrf"]:
            return self._send(403, "CSRF token validation failed", "text/plain", {"x-csrf-token": "Required"})
        if path == SVC + "/$batch":
            ctype = self.headers.get("Content-Type") or ""
            m = re.search(r"boundary=([^;\s]+)", ctype)
            if not m or ("--" + m.group(1)) not in body:
                return self._send(400, "Batch boundary missing", "text/plain")
            jm = re.search(r"\{.*\}", body, re.S)
            data = json.loads(jm.group(0)) if jm else {}
            if not data.get("VendorId") or not data.get("Material"):
                return self._send(400, '{"error":{"message":{"value":"Vendor and material are mandatory"}}}')
            S["seq"][0] += 1
            po = str(S["seq"][0])
            S["pos"][po] = {"PoNumber": po, "VendorId": data["VendorId"], "Material": data["Material"],
                            "Quantity": data.get("Quantity", "1"), "owner": s["user"], "Status": "Created"}
            rb = f"batch_{uuid.uuid4()}"
            cs = f"changeset_{uuid.uuid4()}"
            resp = (f"--{rb}\r\nContent-Type: multipart/mixed; boundary={cs}\r\n\r\n--{cs}\r\n"
                    "Content-Type: application/http\r\nContent-Transfer-Encoding: binary\r\n\r\n"
                    "HTTP/1.1 201 Created\r\nContent-Type: application/json\r\n\r\n"
                    + json.dumps({"d": {"PoNumber": po, "Status": "Created"}}) + f"\r\n--{cs}--\r\n--{rb}--\r\n")
            return self._send(202, resp, f"multipart/mixed; boundary={rb}")
        return self._send(404, "{}")


def serve(port: int):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def run_client(base, proxy, session_dir, user, pwd, material, think=0.3):
    """What the Fiori app's browser does, sent through a recording proxy."""
    import requests
    s = requests.Session()
    s.trust_env = False
    s.proxies = {"http": proxy, "https": proxy}

    def step(name):
        with open(os.path.join(session_dir, "step.txt"), "w") as fh:
            fh.write(name)
        time.sleep(think)

    step("Open Launchpad")
    s.get(base + "/sap/bc/ui5_ui5/ui2/ushell/shells/abap/FioriLaunchpad.html?sap-client=100")
    step("Logon")
    s.post(base + "/sap/bc/ui5_ui5/ui2/ushell/shells/abap/FioriLaunchpad.html?sap-client=100",
           data={"sap-user": user, "sap-password": pwd, "sap-client": "100"})
    step("Open Create PO App")
    r = s.get(base + SVC + "/", headers={"x-csrf-token": "Fetch", "Accept": "application/json"})
    token = r.headers.get("x-csrf-token")
    s.get(base + SVC + "/VendorSet?$format=json", headers={"Accept": "application/json"})
    step("Create Purchase Order")
    b = f"batch_{uuid.uuid4()}"
    c = f"changeset_{uuid.uuid4()}"
    payload = json.dumps({"VendorId": "100045", "Material": material, "Quantity": "10"})
    body = (f"--{b}\r\nContent-Type: multipart/mixed; boundary={c}\r\n\r\n--{c}\r\nContent-Type: application/http\r\n"
            f"Content-Transfer-Encoding: binary\r\n\r\nPOST PurchaseOrderSet HTTP/1.1\r\nContent-Type: application/json\r\n\r\n"
            f"{payload}\r\n--{c}--\r\n--{b}--\r\n")
    r = s.post(base + SVC + "/$batch", data=body.encode(), headers={"Content-Type": f"multipart/mixed; boundary={b}",
                                                                    "x-csrf-token": token, "Accept": "application/json"})
    po = re.search(r'"PoNumber":\s*"(\d+)"', r.text).group(1)
    step("Display Purchase Order")
    s.get(base + SVC + f"/PurchaseOrderSet('{po}')?$format=json", headers={"Accept": "application/json"})
    return po
