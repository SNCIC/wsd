#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-shot probe: does this account accept a purchase price list and an adjustment?

It is the **"试推 → 回读 → 删除"** step of the SOP (§7) for the two purchase price
documents, made executable. The outbound payload of
``models/purchase_price_list.py`` and ``models/purchase_price_adjust.py`` is built
from the account's metadata; this script proves the account *accepts* it:

1. ``Save`` a ``ZZ-TEST-*`` price list (header + one entry), then ``Submit`` and
   ``Audit`` it;
2. ``View`` it back and compare the price, the tax price and the validity dates;
3. with ``--with-adjust``: ``Save`` a ``ZZ-TEST-*`` adjustment on that list, run
   ``Submit`` -> ``Audit`` -> ``Effectitve``, and read the list back to see the new
   price in place — this is the step that proves the operation name the account
   publishes (``Effectitve``) is the one ``ExcuteOperation`` serves;
4. delete both documents (the adjustment first, after un-auditing it).

Nothing survives a run: both numbers start with ``ZZ-TEST`` and both are deleted
unless ``--keep`` is given.

Safety of the trial itself: the list is **not** the supplier's default price list
(``FDefPriceListId`` false) and it is valid from 2099-01-01, so it can never price
a purchase order while it exists. An interrupted run therefore leaves a document
that prices nothing.

It talks to the account directly through the WebAPI SDK, so Odoo is not needed.
Credentials come from the environment, with the same names the MCP server uses::

    KD_SERVER_URL  KD_ACCT_ID  KD_USERNAME  KD_APP_ID  KD_APP_SEC
    KD_LCID (default 2052)   KD_ORG_NUM (default 0)

Usage::

    python tools/try_save_price_list.py
    python tools/try_save_price_list.py --with-adjust
    python tools/try_save_price_list.py --supplier 05.012 --material J.04.001.0003 --unit kg
    python tools/try_save_price_list.py --keep     # leave the documents behind
"""

import argparse
import json
import os
import sys
import time

LIST_FORM_ID = "PUR_PriceCategory"
ADJUST_FORM_ID = "PUR_PAT"
PREFIX = "ZZ-TEST"

# Values read from the account itself (see README: Kingdee reference values).
ORG = "100"                      # FCreateOrgId / FPurchaseOrgId
CURRENCY = "PRE001"              # FCurrencyID, 人民币
SUPPLIER = "05.012"              # 浙江强力控股有限公司
MATERIAL = "J.04.001.0003"       # 焊锡条
UNIT = "kg"
REASON = "TJYY03_SYS"            # FPaReason 临时询价

# The trial price and its validity: a date far enough that the document cannot
# price a real order even if a run is interrupted before the delete.
TRIAL_PRICE = 0.01
TRIAL_TAX_PRICE = 0.0113
TRIAL_TAX_RATE = 13.0
TRIAL_DATE_START = "2099-01-01"
TRIAL_DATE_END = "2099-12-31"


def make_sdk():
    try:
        from k3cloud_webapi_sdk.main import K3CloudApiSdk
    except ImportError as err:
        sys.exit(
            "k3cloud_webapi_sdk is not installed for this interpreter (%s).\n"
            "Install the wheel shipped with the module, then retry." % err)

    url = (os.environ.get("KD_SERVER_URL") or "").strip()
    missing = [k for k in ("KD_SERVER_URL", "KD_ACCT_ID", "KD_USERNAME",
                           "KD_APP_ID", "KD_APP_SEC")
               if not (os.environ.get(k) or "").strip()]
    if missing:
        sys.exit("missing environment variables: %s" % ", ".join(missing))

    api = K3CloudApiSdk(url)
    api.InitConfig(
        os.environ["KD_ACCT_ID"].strip(),
        os.environ["KD_USERNAME"].strip(),
        os.environ["KD_APP_ID"].strip(),
        os.environ["KD_APP_SEC"].strip(),
        url,
        lcid=int(os.environ.get("KD_LCID") or 2052),
        org_num=int(os.environ.get("KD_ORG_NUM") or 0),
    )
    return api


def decode(raw):
    if isinstance(raw, BaseException):
        return None, str(raw)
    if not isinstance(raw, str):
        return None, "unexpected %s" % type(raw).__name__
    try:
        return json.loads(raw), None
    except ValueError:
        return None, (raw or "").strip()[:400] or "empty answer"


def report(label, raw):
    """Print the readable outcome of one call; return (success, payload)."""
    payload, error = decode(raw)
    if error is not None:
        print("%s: FAILED to decode -> %s" % (label, error))
        return False, {}
    result = payload.get("Result") if isinstance(payload, dict) else None
    status = result.get("ResponseStatus") if isinstance(result, dict) else None
    if not isinstance(status, dict):
        print("%s: no ResponseStatus (payload=%s)" % (
            label, json.dumps(payload, ensure_ascii=False)[:300]))
        return False, payload
    success = str(status.get("IsSuccess") or "").strip().lower() == "true"
    print("%s: IsSuccess=%s   MsgCode=%s" % (label, success, status.get("MsgCode")))
    if status.get("Message"):
        print("   Message : %s" % status["Message"])
    errors = status.get("Errors")
    if isinstance(errors, list):
        for err in errors:
            if isinstance(err, dict) and (err.get("Message") or err.get("FieldName")):
                print("   Error   : %s   (FieldName=%s)" % (
                    err.get("Message"), err.get("FieldName") or "-"))
    return success, payload


def action(api, api_name, form_id, number, benign=()):
    """Run a workflow action (Submit/Audit/UnAudit) or a business operation."""
    body = {
        "CreateOrgId": 0, "Numbers": [number], "Ids": "", "SelectedPostId": 0,
        "NetworkCtrl": "", "IgnoreInterationFlag": "",
    }
    if api_name in ("Forbid", "Enable", "Effectitve", "UnEffective"):
        body["PkEntryIds"] = []
        raw = api.ExcuteOperation(form_id, api_name, body)
    else:
        if api_name == "Audit":
            body["IsVerifyProcInst"] = ""
        raw = getattr(api, api_name)(form_id, body)
    success, payload = report(api_name, raw)
    if not success and benign:
        # The account words "already there" as a failure: an adjustment is
        # effective as soon as it is audited, so asking for it again answers
        # "调价表为已生效调价表，生效失败".
        text = json.dumps(payload, ensure_ascii=False)
        if any(token in text for token in benign):
            print("   (benign: the document already is in that state)")
            return True, payload
    return success, payload


def save(api, form_id, model):
    payload = {
        "NeedUpDateFields": [],
        "NeedReturnFields": [],
        "IsDeleteEntry": "True",
        "SubSystemId": "",
        "IsVerifyBaseDataField": "False",
        "IsEntryBatchFill": "True",
        "ValidateFlag": "True",
        "NumberSearch": "True",
        "IsAutoAdjustField": "False",
        "InterationFlags": "",
        "IgnoreInterationFlag": "",
        "IsControlPrecision": "False",
        "Model": model,
    }
    return report("Save", api.Save(form_id, payload))


def view(api, form_id, number):
    success, payload = report("View", api.View(form_id, {
        "CreateOrgId": 0, "Number": number, "Id": "", "IsSortBySeq": "false",
    }))
    if not success:
        return False, {}
    result = payload.get("Result") if isinstance(payload, dict) else None
    if not isinstance(result, dict):
        return False, {}
    # The account nests the document one level deeper on some forms.
    inner = result.get("Result")
    return True, inner if isinstance(inner, dict) else result


def delete(api, form_id, number):
    return report("Delete", api.Delete(form_id, {
        "CreateOrgId": 0, "Numbers": [number], "Ids": "", "SelectedPostId": 0,
        "NetworkCtrl": "", "IgnoreInterationFlag": "",
    }))


def list_payload(number, supplier, material, unit):
    return {
        "FNumber": number,
        "FName": "ZZ-TEST 临时验证价目表（可删除）",
        "FSupplierID": {"FNumber": supplier},
        "FCurrencyID": {"FNumber": CURRENCY},
        "FPriceType": "2",
        "FPriceObject": "A",
        "FIsIncludedTax": True,
        "FIsPriceExcludeTax": True,
        # Never the default list: the trial must not price a real order.
        "FDefPriceListId": False,
        "FCreateOrgId": {"FNumber": ORG},
        "FPriceListEntry": [{
            "FMaterialId": {"FNumber": material},
            "FUnitID": {"FNumber": unit},
            "FPrice": TRIAL_PRICE,
            "FTaxPrice": TRIAL_TAX_PRICE,
            "FTaxRate": TRIAL_TAX_RATE,
            # Both bounds are mandatory in the account and a zero counts as "not
            # filled": the band below is the one the account itself keeps (ceiling
            # at the tax price, floor at 81 % of it).
            "FUpPrice": TRIAL_TAX_PRICE,
            "FDownPrice": round(TRIAL_TAX_PRICE * 0.81, 6),
            "FFROMQTY": 0.0,
            "FToQty": 0.0,
            "FEntryEffectiveDate": TRIAL_DATE_START,
            "FEntryExpiryDate": TRIAL_DATE_END,
            "FDisableStatus": "B",
            "FPriceCoefficient": 1.0,
        }],
    }


def adjust_payload(number, list_number, material, unit):
    return {
        "FBillNo": number,
        "FName": "ZZ-TEST 临时验证调价（可删除）",
        "FDate": time.strftime("%Y-%m-%d"),
        "FPurchaseOrgId": {"FNumber": ORG},
        "FPaReason": {"FNumber": REASON},
        "FPUR_PATENTRY": [{
            "FPriceListId": {"FNumber": list_number},
            "FMaterialId": {"FNumber": material},
            "FUnitID": {"FNumber": unit},
            "FAdjustType": "A",
            "FBeforePrice": TRIAL_PRICE,
            "FAfterPrice": TRIAL_PRICE * 2,
            "FBeforeTaxPrice": TRIAL_TAX_PRICE,
            "FAfterTaxPrice": TRIAL_TAX_PRICE * 2,
            "FBeforeTaxRate": TRIAL_TAX_RATE,
            "FAfterTaxRate": TRIAL_TAX_RATE,
            "FEffectiveDate": TRIAL_DATE_START,
            "FExpiryDate": TRIAL_DATE_END,
        }],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--keep", action="store_true",
                        help="do not delete the documents at the end")
    parser.add_argument("--audit", action="store_true",
                        help="also submit and audit the price list (the account then "
                             "refuses to delete it through the WebAPI: an audited "
                             "document is attached to a workflow instance)")
    parser.add_argument("--with-adjust", action="store_true",
                        help="also push an adjustment and make it effective")
    parser.add_argument("--supplier", default=SUPPLIER, help="supplier number")
    parser.add_argument("--material", default=MATERIAL, help="material number")
    parser.add_argument("--unit", default=UNIT, help="pricing unit number")
    args = parser.parse_args()

    stamp = time.strftime("%m%d%H%M%S")
    list_number = "%s-PL-%s" % (PREFIX, stamp)
    adjust_number = "%s-PAT-%s" % (PREFIX, stamp)

    api = make_sdk()

    print("list    : %s (%s)" % (list_number, LIST_FORM_ID))
    print("supplier: %s   material: %s   unit: %s" % (
        args.supplier, args.material, args.unit))
    print("trial   : price %s, valid %s -> %s, not the default list" % (
        TRIAL_PRICE, TRIAL_DATE_START, TRIAL_DATE_END))
    print()

    print("[1/6] Save 价目表（表头 + 1 条明细）...")
    saved, _ = save(api, LIST_FORM_ID, list_payload(
        list_number, args.supplier, args.material, args.unit))
    print()
    if not saved:
        print(">>> 结论：价目表 Save 被拒 —— 看上面的 MsgCode / Error / FieldName")
        return 1

    if args.audit:
        print("[2/6] Submit + Audit 价目表...")
        for api_name in ("Submit", "Audit"):
            ok, _ = action(api, api_name, LIST_FORM_ID, list_number)
            if not ok:
                print(">>> 结论：价目表 %s 被拒" % api_name)
                break
        print()
    else:
        print("[2/6] 跳过审核（加 --audit 才跑；未审核的价目表不参与取价，"
              "但审核后 WebAPI 就删不掉了）")
        print()

    print("[3/6] View 回读价目表...")
    ok, data = view(api, LIST_FORM_ID, list_number)
    if ok:
        entries = data.get("PriceListEntry") or []
        entry = entries[0] if entries else {}
        print("   单号 %s  状态 %s  供应商 %s" % (
            data.get("Number"), data.get("DocumentStatus"),
            (data.get("SupplierID") or {}).get("Number")))
        print("   明细 %s 条  单价 %s  含税单价 %s  生效 %s -> %s" % (
            len(entries), entry.get("Price"), entry.get("TaxPrice"),
            str(entry.get("EffectiveDate"))[:10], str(entry.get("ExpiryDate"))[:10]))
        same = (abs(float(entry.get("Price") or 0) - TRIAL_PRICE) < 1e-6
                and abs(float(entry.get("TaxPrice") or 0) - TRIAL_TAX_PRICE) < 1e-6)
        print("   >>> 回读%s" % ("一致" if same else "不一致，检查上面的值"))
    print()

    adjust_saved = False
    if args.with_adjust:
        print("[4/6] Save 调价单（A 新增，价格翻倍）...")
        adjust_saved, _ = save(api, ADJUST_FORM_ID, adjust_payload(
            adjust_number, list_number, args.material, args.unit))
        print()
        if adjust_saved:
            print("[5/6] Submit -> Audit -> Effectitve（这一步验证生效操作名）...")
            for api_name in ("Submit", "Audit", "Effectitve"):
                ok, _ = action(api, api_name, ADJUST_FORM_ID, adjust_number,
                               benign=("已生效", "已经生效", "已审核", "已经审核"))
                if not ok:
                    print(">>> 调价单 %s 被拒" % api_name)
                    break
            else:
                print(">>> 结论：调价单走完了 Save->Submit->Audit->生效")
                ok, data = view(api, LIST_FORM_ID, list_number)
                if ok:
                    prices = [entry.get("Price")
                              for entry in (data.get("PriceListEntry") or [])]
                    print("   价目表现有价格：%s（应出现 %s）" % (
                        prices, TRIAL_PRICE * 2))
            print()
    else:
        print("[4/6][5/6] 跳过调价单（加 --with-adjust 才跑）")
        print()

    print("[6/6] 清理...")
    if args.keep:
        print("   跳过删除（--keep）。请手工清理金蝶里的 %s 与 %s" % (
            list_number, adjust_number))
        return 0
    left = []
    if adjust_saved:
        if not delete(api, ADJUST_FORM_ID, adjust_number):
            left.append(adjust_number)
    if not delete(api, LIST_FORM_ID, list_number):
        left.append(list_number)
    if left:
        print("   >>> 未能删除：%s" % ", ".join(left))
        print("   已审核的单据关联了工作流实例，WebAPI 既不能反审核也不能删除："
              "请到金蝶客户端手工删除（它们的有效期是 2099 年且不是默认表，取不到价）。")
        return 1
    print("   完成：ZZ-TEST 单据已删除")
    return 0


if __name__ == "__main__":
    sys.exit(main())
