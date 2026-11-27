"""Clicks through the running app in real Chromium: every page, every input type, workload, export, reports.

    streamlit run streamlit_app.py --server.port 8502 &
    python tests/test_ui.py [http://localhost:8502] [screenshot_dir]
"""
from __future__ import annotations

import os
import sys

from playwright.sync_api import sync_playwright

URL = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8502"
SHOTS = sys.argv[2] if len(sys.argv) > 2 else ""
failed = False


def check(cond, msg):
    global failed
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)
    failed = failed or not cond


def settle(p, ms=1500):
    p.wait_for_timeout(400)
    try:
        p.wait_for_function("() => !document.querySelector('[data-testid=\"stStatusWidget\"]')?.innerText?.includes('Running')", timeout=60000)
    except Exception:
        pass
    p.wait_for_timeout(ms)


def no_error(p, where):
    errs = p.locator('[data-testid="stException"]').all_inner_texts()
    check(not errs, f"{where}: no app exception" + (f" -> {errs[0][:300]}" if errs else ""))


def shot(p, name):
    if SHOTS:
        p.screenshot(path=os.path.join(SHOTS, name + ".png"), full_page=True)


def nav(p, title):
    p.locator('[data-testid="stSidebarNav"] a').filter(has_text=title).first.click()
    settle(p)


def seg(p, label):
    r = p.get_by_role("radio").filter(has_text=label.split(" ", 1)[1]).first
    if r.get_attribute("aria-checked") != "true":   # clicking the selected option would deselect it
        r.click()
        settle(p, 700)


def tab(p, name):
    p.get_by_role("tab", name=name).first.click()
    settle(p, 800)


def main():
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
    with sync_playwright() as pw:
        b = pw.chromium.launch(args=["--no-sandbox"])
        p = b.new_page(viewport={"width": 1440, "height": 1000})
        p.goto(URL)
        p.wait_for_selector("text=Build a script", timeout=90000)
        settle(p)
        print("Home")
        check(p.get_by_text("Tested before every release").count() > 0, "home shows the measured benchmark")
        no_error(p, "home")
        shot(p, "01_home")

        print("Build: web recording sample (SAP Fiori)")
        nav(p, "Build script")
        seg(p, "🌐 Web / API recording")
        p.locator('[data-testid="stSelectbox"]').filter(has_text="try a bundled sample").first.click()
        p.get_by_role("option", name="SAP Fiori - purchase order (OData $batch)").click()
        settle(p, 600)
        p.get_by_role("button", name="⚡ Build the script").click()
        settle(p, 2500)
        check(p.get_by_text("Next → 2 · Review").count() > 0, "SAP Fiori sample built")
        no_error(p, "build SAP")
        tab(p, "2 · Review")
        check(p.get_by_text("JMX checkpoint passed").count() > 0, "review: checkpoint passed")
        no_error(p, "review")
        shot(p, "02_review_sap")

        print("Build: mobile, OpenAPI, Postman, steps, JMX convert")
        tab(p, "1 · Source")
        seg(p, "📱 Mobile recording")
        p.locator('[data-testid="stSelectbox"]').filter(has_text="try a bundled sample").first.click()
        p.get_by_role("option", name="MobiBank - mobile banking").click()
        settle(p, 500)
        p.get_by_role("button", name="⚡ Build the script").click()
        settle(p, 2500)
        check(p.get_by_text("Next → 2 · Review").count() > 0, "mobile sample built")
        for label, btn in (("📄 OpenAPI / Swagger", "⚡ Build from spec"), ("📮 Postman collection", "⚡ Build from collection"),
                           ("✍️ Requirements", "⚡ Build from steps")):
            seg(p, label)
            p.get_by_role("button", name=btn).click()
            settle(p, 2000)
            check(p.get_by_text("Next → 2 · Review").count() > 0, f"{label} built")
            no_error(p, label)

        print("Build: AI Chat sample -> prompts -> workload -> export")
        seg(p, "🌐 Web / API recording")
        p.locator('[data-testid="stSelectbox"]').filter(has_text="try a bundled sample").first.click()
        p.get_by_role("option", name="AI Chat - chatbot with streaming LLM").click()
        settle(p, 500)
        p.get_by_role("button", name="⚡ Build the script").click()
        settle(p, 2500)
        tab(p, "2 · Review")
        p.get_by_role("tab", name="AI prompts").click()
        settle(p, 600)
        p.get_by_role("button", name="Use these prompts").click()
        settle(p, 1200)
        check(p.get_by_text("now read ${prompt}").count() > 0, "AI prompts parameterised")
        tab(p, "3 · Workload")
        p.get_by_text("Use the bundled AI Chat NFR sheet and access log").click()
        settle(p, 2000)
        p.get_by_role("button", name="📐 Build workload model").click()
        settle(p, 2000)
        check(p.get_by_text("How it was worked out").count() > 0, "workload model built from NFR + logs")
        no_error(p, "workload")
        shot(p, "03_workload")
        tab(p, "4 · Export")
        check(p.get_by_role("button", name="⬇️ Download scripts (.zip)").count() > 0, "export offers the zip")
        no_error(p, "export")
        shot(p, "04_export")

        print("AI app testing page")
        nav(p, "AI app testing")
        p.get_by_role("button", name="🤖 Build the AI test").click()
        settle(p, 1500)
        check(p.get_by_text("AI endpoint test ready").count() > 0, "LLM endpoint test built")
        no_error(p, "ai page")
        shot(p, "05_ai")

        print("Results & reports (sample run)")
        nav(p, "Results & reports")
        settle(p, 3000)
        check(p.get_by_role("button", name="⬇️ Stakeholder summary (.html)").count() > 0, "reports generated")
        no_error(p, "results")
        shot(p, "06_results")

        print("Record, checkpoint, about; AI toggle")
        for t in ("Record", "JMX checkpoint", "About & limits"):
            nav(p, t)
            no_error(p, t)
        p.get_by_text("AI-assisted · your key").click()
        settle(p, 1000)
        nav(p, "Build script")
        seg(p, "✍️ Requirements")
        p.locator("textarea").first.fill("API at https://api.shop.test. Login POST /auth/login with user1@shop.test / Pass@123 returns token.")
        p.keyboard.press("Control+Enter")
        settle(p, 1500)
        check(p.get_by_text("sensitive value(s) masked").count() > 0, "AI mode shows token / cost estimate and masking count")
        no_error(p, "AI requirements")
        shot(p, "07_ai_requirements")
        b.close()
    print("\nRESULT:", "ALL PASSED" if not failed else "FAILURES")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
