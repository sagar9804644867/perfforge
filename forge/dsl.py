"""'Write your requirements' without AI: a short, forgiving step format -> Scenario.

    BASE https://api.example.com
    STEP Login
    POST /api/login {"username":"${user}","password":"${pass}"}
    EXTRACT token $.access_token              (JSONPath)      or  EXTRACT sid regex "sid=(\\w+)"
    STEP Search
    GET /api/search?q=${term}
    HEADER Authorization: Bearer ${token}      (applies to this request)
    EXPECT 200
    CONTAINS "results"                         (fail unless the response has this text)
    THINK 3000
    DATA user, pass, term
    DATA alice, Secret1, shoes
    DATA bob, Secret2, boots
"""
from __future__ import annotations

import re

from forge.scenario import Extractor, Request, Scenario, Transaction, slug

EXAMPLE = """BASE https://api.example.com
STEP Login
POST /api/login {"username":"${user}","password":"${pass}"}
HEADER Content-Type: application/json
EXTRACT token $.access_token
EXPECT 200
THINK 3000
STEP Search
GET /api/search?q=${term}
HEADER Authorization: Bearer ${token}
EXPECT 200
CONTAINS results
THINK 3000
DATA user, pass, term
DATA alice, Secret1, shoes
DATA bob, Secret2, boots"""


def parse(text: str, app: str = "App", prefix: str = "API") -> Scenario:
    sc = Scenario(name=f"PerfForge - {app}", app=slug(app), prefix=prefix)
    tx, req, data, errors = None, None, [], []
    base = None
    for n, raw in enumerate(text.splitlines(), start=1):
        # drop side notes written after 2+ spaces, e.g.  "EXTRACT token $.x      (JSONPath)   or ..."
        line = re.sub(r"\s{2,}\((?:[^\"{}]*)$|\s{2,}\(.*\)\s*(?:or\s.*)?$", "", raw).strip()
        if not line or line.startswith("#"):
            continue
        word, _, rest = line.partition(" ")
        word = word.upper()
        rest = rest.strip()
        if word == "BASE":
            m = re.match(r"(https?)://([^/:]+)(?::(\d+))?(/.*)?$", rest)
            if not m:
                errors.append(f"line {n}: BASE needs a URL like https://host:port")
                continue
            base = (m.group(4) or "").rstrip("/")
            sc.hosts["host_api"] = {"host": m.group(2), "protocol": m.group(1), "port": m.group(3) or ""}
        elif word == "STEP":
            tx = Transaction(name=f"{prefix}_{sc.app}_{len(sc.transactions) + 1:02d}_{slug(rest or 'Step', 40)}", think_ms=1000)
            sc.transactions.append(tx)
            req = None
        elif word in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
            if base is None:
                errors.append(f"line {n}: put a BASE line first")
                continue
            if tx is None:
                tx = Transaction(name=f"{prefix}_{sc.app}_01_Step", think_ms=1000)
                sc.transactions.append(tx)
            path, _, body = rest.partition(" ")
            req = Request(name=f"{len(sc.transactions):02d}_{len(tx.requests) + 1:02d}_{word}_{slug(path.strip('/').split('?')[0].replace('/', '_'), 30) or 'root'}",
                          method=word, host_var="host_api", path=base + path, body=body.strip(),
                          fail_patterns=['"error":"', '"error": "', '"errors":['])
            if req.body.startswith(("{", "[")):
                req.headers.append(("Content-Type", "application/json"))
            elif req.body:
                req.headers.append(("Content-Type", "application/x-www-form-urlencoded"))
            tx.requests.append(req)
        elif word == "HEADER" and req is not None:
            k, _, v = rest.partition(":")
            req.headers.append((k.strip(), v.strip()))
        elif word == "EXTRACT" and req is not None:
            m = re.match(r"(\w+)\s+regex\s+\"(.+)\"$", rest) or re.match(r"(\w+)\s+regex\s+(.+)$", rest)
            if m:
                req.extractors.append(Extractor(m.group(1), "regex", m.group(2)))
            else:
                parts = rest.split()
                if len(parts) == 2 and parts[1].startswith("$"):
                    req.extractors.append(Extractor(parts[0], "json", parts[1]))
                else:
                    errors.append(f"line {n}: EXTRACT name $.json.path   or   EXTRACT name regex \"left(.+?)right\"")
        elif word == "EXPECT" and req is not None and rest.isdigit():
            req.assert_status = int(rest)
        elif word == "CONTAINS" and req is not None and rest:
            req.must_contain.append(rest.strip().strip('"'))
        elif word == "THINK" and tx is not None and rest.isdigit():
            tx.think_ms = int(rest)
        elif word == "DATA":
            data.append([c.strip() for c in rest.split(",")])
        else:
            errors.append(f"line {n}: not understood - {raw.strip()[:60]}")
    if data:
        sc.csv_columns, sc.csv_rows = data[0], data[1:]
        sc.csv_file = f"{prefix}_{sc.app}_data.csv"
    if not sc.transactions:
        errors.append("no requests found")
    sc.notes += errors
    return sc, errors
