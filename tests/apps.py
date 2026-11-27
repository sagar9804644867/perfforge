"""Shared helpers: start the strict mock apps and turn their bundled recordings into scenarios.

Every app is a local server built to fail a naive replay (one-time tokens, CSRF, signatures, cookies...),
so a script only passes if correlation and parameterisation are really right.
"""
from __future__ import annotations

import os
import socket
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine.model import load_any  # noqa: E402
from engine.pipeline import Options, generate  # noqa: E402
from forge.scenario import read_jmx  # noqa: E402

failed = False


def check(cond, msg):
    global failed
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)
    failed = failed or not cond
    return cond


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sample(name):
    p = os.path.join(ROOT, "samples", name)
    with open(p, "rb") as fh:
        return load_any(p, fh.read())


APPS = {
    "MobiBank": ("mock_mobile_backend", ("mobibank_alice.har", "mobibank_bob.har"), "mobile"),
    "ShopKart": ("mock_shop_app", ("shopkart_riya_nomarkers.har", "shopkart_aman_nomarkers.har"), "mobile"),
    "ShopWeb": ("mock_web_app", ("shopweb_alice.har", "shopweb_bob.har"), "web"),
}


def start(app):
    """Start the app's mock server on a free port. Returns (server, port)."""
    mod = __import__(APPS[app][0])
    port = free_port()
    return mod.serve(port), port


def scenario_for(app, **opts):
    """Engine result + Scenario for an app's bundled recordings (the HAR path of the platform)."""
    _, (h1, h2), kind = APPS[app]
    res = generate(sample(h1), sample(h2), Options(app_name=app, kind=kind, **opts))
    sc = read_jmx(res.jmx, res.csv, app=app, csv_file=res.file_names()[1])
    return res, sc


def point_to(sc, port):
    """Point every 127.0.0.1 host of a scenario at the port the mock server runs on today."""
    for h in sc.hosts.values():
        if h["host"] in ("127.0.0.1", "localhost"):
            h["port"] = str(port)
            h["protocol"] = "http"
    return sc


def props_for(sc, port, extra=None):
    p = {"think_ms": "0", "pacing_ms": "0"}
    for var, h in sc.hosts.items():
        if h["host"] in ("127.0.0.1", "localhost"):
            p[var + "_port"] = str(port)
    p.update(extra or {})
    return p
