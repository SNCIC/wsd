# PI UI verification: real headless Edge against http://127.0.0.1:8069 (db mes)
# Flow: login -> raw RPC proof (private method denied, public method OK)
#       -> MO list multi-select -> Batch Work Report button -> OWL workbench
#       -> switch mode, change qty, remove operator, preview refresh.
# READ-ONLY on business data: never clicks Review & Submit.
import re
import sys
import time
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8069"
LOGIN, PW = "pi_ui_test", "PiUiTest!2026"
EDGE = r"C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
SHOTS = []
failures = []

def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (" | " + detail if detail and not cond else ""))
    if not cond:
        failures.append(name)

def accept_reshare(page, timeout=3000):
    """The mode-switch confirm dialog (by design when fixed rows exist):
    wait for it and click Re-share when it pops."""
    try:
        btn = page.get_by_role("button", name="Re-share")
        btn.wait_for(state="visible", timeout=timeout)
        btn.click()
        page.wait_for_timeout(1500)
        return True
    except Exception:
        return False

with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=EDGE, headless=True)
    ctx = browser.new_context(viewport={"width": 1600, "height": 900})
    page = ctx.new_page()
    console_errors = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: console_errors.append(str(e)))

    # -- login --------------------------------------------------------
    page.goto(BASE + "/web/login", wait_until="networkidle")
    page.fill("#login", LOGIN)
    page.fill("#password", PW)
    page.click("button[type=submit]")
    page.wait_for_url(re.compile(r"/odoo"), timeout=30000)
    check("login ok", "/odoo" in page.url or "web#" in page.url, page.url)

    # -- raw RPC contract: private denied / public allowed ------------
    rpc = """async ({model, method, args}) => {
        const r = await fetch('/web/dataset/call_kw', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({jsonrpc: '2.0', method: 'call',
                params: {model, method, args, kwargs: {}}}),
        });
        const j = await r.json();
        return j.error ? j.error.data.name + ': ' + j.error.data.message
                       : 'OK';
    }"""
    priv = page.evaluate(rpc, {"model": "mes.batch.work.report.wizard",
                               "method": "_mes_wizard_load", "args": [[49644]]})
    check("private _mes_wizard_load denied by RPC", "cannot be called remotely" in priv, priv)
    pub = page.evaluate(rpc, {"model": "mes.batch.work.report.wizard",
                              "method": "mes_wizard_load", "args": [[49644]]})
    check("public mes_wizard_load allowed", pub == "OK", pub)

    # -- MO list: multi-select two confirmed orders -------------------
    page.goto(BASE + "/odoo/action-mrp.mrp_production_action", wait_until="domcontentloaded")
    page.wait_for_selector("table.o_list_table", timeout=40000)
    page.wait_for_timeout(2500)
    # the default list is grouped by operation type: expand the
    # "Manufacturing" group (the second one)
    page.locator("table.o_list_table tbody tr.o_group_header").nth(1).click()
    page.wait_for_timeout(2500)
    candidates = ["WH/MO/49473", "WH/MO/49472", "WH/MO/49051", "WH/MO/49037",
                  "WH/MO/48987", "WH/MO/48986"]
    picked = 0
    for name in candidates:
        row = page.locator(
            "table.o_list_table tbody tr", has_text=name).first
        if row.count() == 0:
            continue
        box = row.locator("td.o_list_record_selector input[type=checkbox]")
        if box.count() and not box.is_checked():
            box.click()
            picked += 1
        if picked == 2:
            break
    check("two candidate orders found", picked == 2, f"picked={picked}")
    page.wait_for_timeout(500)

    # -- the original list button opens the workbench -----------------
    page.get_by_role("button", name="Batch Work Report").click()
    page.wait_for_selector(".o_mes_batch_workbench", timeout=30000)
    check("workbench client action opened", page.locator(".o_mes_batch_workbench").count() == 1)
    page.wait_for_selector(".o_workbench_left table", timeout=30000)
    page.screenshot(path=r"D:/workspace/odoo/odoo-19.0/wsd/tools/ui_wb_1_loaded.png")

    groups = page.locator(".o_workbench_group").count()
    check("two order groups rendered", groups == 2, f"groups={groups}")
    body = page.locator(".o_mes_batch_workbench").inner_text()
    chrome = (page.locator(".o_workbench_top").inner_text() + "\n"
              + page.locator(".o_workbench_footer").inner_text())
    for label in ["Batch mode", "By quantity", "By ratio", "Team", "Shift",
                  "Type", "Report time", "Expected receipt", "Cancel"]:
        check(f"English label '{label}'", label in chrome)
    footer = page.locator(".o_workbench_footer").inner_text()
    check("footer has no Chinese", not re.search(r"[\u4e00-\u9fff]", footer),
          footer[:120])

    # -- switch mode qty -> weight ------------------------------------
    top_selects = page.locator(".o_workbench_top select")
    top_selects.nth(0).select_option("weight")
    accepted = accept_reshare(page)
    check("mode switch confirm dialog shown & accepted", accepted)
    page.wait_for_timeout(1200)
    check("weight mode shows Ratio % column",
          page.get_by_text("Ratio %").count() >= 1)
    check("weight mode hides Personal qty",
          page.get_by_text("Personal qty").count() == 0)
    page.screenshot(path=r"D:/workspace/odoo/odoo-19.0/wsd/tools/ui_wb_2_weight.png")
    top_selects.nth(0).select_option("qty")
    accept_reshare(page)
    page.wait_for_timeout(1200)

    # -- change good qty on the current line --------------------------
    qty_input = page.locator(".o_workbench_left tbody tr:not(.o_wb_error_row)").first.locator("input[type=number]").first
    before = qty_input.input_value()
    page.get_by_text("Process pay").wait_for(timeout=10000)
    amt0 = page.locator(".o_workbench_right .alert strong").first.inner_text()
    qty_input.fill("1")
    qty_input.press("Tab")
    page.wait_for_timeout(1800)  # 350ms debounce + preview RPC
    check("qty change took effect", qty_input.input_value() == "1",
          qty_input.input_value())
    amt1 = page.locator(".o_workbench_right .alert strong").first.inner_text()
    check("preview recalculated after qty change", amt0 != amt1 or before == "1",
          f"before={amt0} after={amt1}")
    page.screenshot(path=r"D:/workspace/odoo/odoo-19.0/wsd/tools/ui_wb_3_qty.png")

    # -- remove one operator from the current line --------------------
    rows0 = page.locator(".o_workbench_right table tbody tr").count()
    page.get_by_role("button", name="Remove").first.click()
    page.wait_for_timeout(1500)
    rows1 = page.locator(".o_workbench_right table tbody tr").count()
    check("operator removed from crew", rows1 == rows0 - 1, f"{rows0} -> {rows1}")
    page.screenshot(path=r"D:/workspace/odoo/odoo-19.0/wsd/tools/ui_wb_4_removed.png")

    # -- sanity: no console errors ------------------------------------
    real = [e for e in console_errors
            if "favicon" not in e and "ERR_" not in e and "429" not in e]
    check("no console/page errors", not real, "; ".join(real[:3]))
    check("no RPC access errors", not any("cannot be called remotely" in e for e in console_errors))

    browser.close()

print()
if failures:
    print("RESULT: FAILED ->", failures)
    sys.exit(1)
print("RESULT: ALL UI CHECKS PASSED")
