"""Writes replay samples in JMeter's CSV results format (.jtl), incl. transaction-controller rows and the llm_* sample
variables - used to test PerfForge's JMeter results parser where JMeter itself cannot run (this test machine)."""
import csv, io

COLS = ["timeStamp", "elapsed", "label", "responseCode", "responseMessage", "threadName", "dataType", "success", "failureMessage",
        "bytes", "sentBytes", "grpThreads", "allThreads", "URL", "Latency", "IdleTime", "Connect",
        "llm_tokens", "llm_ttft_ms", "llm_tpot_ms", "llm_tokens_per_s"]


def jtl_from_replay(results, start_ms, users=1):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(COLS)
    t = start_ms
    tx_acc = {}
    order = []
    for x in results:
        key = (x["iteration"], x["transaction"])
        if key not in tx_acc:
            tx_acc[key] = {"start": t, "ms": 0, "n": 0, "fail": 0}
            order.append(key)
        llm = x.get("llm") or {}
        w.writerow([t, x["ms"], x["sampler"], x["status"], "OK" if x["ok"] else "Failed", "TG 1-1", "text",
                    "true" if x["ok"] else "false", x.get("error", ""), 1000, 200, users, users, x["url"], x.get("ttfb_ms", x["ms"]), 0, 1,
                    llm.get("tokens", ""), llm.get("ttft_ms", ""), llm.get("tpot_ms", ""), llm.get("tokens_per_s", "")])
        a = tx_acc[key]
        a["ms"] += x["ms"]
        a["n"] += 1
        a["fail"] += 0 if x["ok"] else 1
        t += x["ms"] + 50
    for key in order:
        a = tx_acc[key]
        w.writerow([a["start"], a["ms"], key[1], "200" if not a["fail"] else "500",
                    f"Number of samples in transaction : {a['n']}, number of failing samples : {a['fail']}", "TG 1-1", "",
                    "true" if not a["fail"] else "false", "", 0, 0, users, users, "null", 0, 0, 0, "", "", "", ""])
    return buf.getvalue()
