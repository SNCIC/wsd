# -*- coding: utf-8 -*-
"""Kingdee document numbering rules and the numbers the documents take."""

from datetime import datetime
from unittest.mock import patch

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestKingdeeDocumentNumbering(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.account = cls.env["sn.wsd.kingdee.account"].create({
            "name": "ZZ Numbering Account",
            "code": "ZZ-NUM",
            "company_ids": [(6, 0, [cls.company.id])],
            "server_url": "https://kingdee.example/k3cloud/",
            "acct_id": "ZZ-ACCT",
            "user_name": "ZZ-USER",
            "app_id": "ZZ-APP",
            "app_secret": "ZZ-0123456789abcdef0123456789abcdef",
            "create_org_number": "100",
        })
        cls.rule_model = cls.env["sn.wsd.kingdee.number.rule"]
        cls.vendor = cls.env["res.partner"].create({
            "name": "ZZ Numbering Vendor",
            "supplier_rank": 1,
            "kingdee_supplier_number": "ZZ-NUM-SUP",
        })
        cls.customer = cls.env["res.partner"].create({
            "name": "ZZ Numbering Customer",
            "customer_rank": 1,
            "kingdee_number": "ZZ-NUM-CUS",
        })

    def _patch_client(self, existing_numbers=None):
        """Patch the Kingdee client with fixed existing numbers per form."""
        existing_numbers = existing_numbers or {}
        client_cls = type(self.env["sn.wsd.kingdee.client"])

        def fake_iter(client, form_id, field_keys, filter_string="",
                      order_string="", page_size=2000, sub_system_id="",
                      override=None):
            numbers = existing_numbers.get(form_id, [])
            field = field_keys.strip()
            return [{field: number} for number in numbers]

        return (
            patch.object(client_cls, "is_enabled", return_value=True),
            patch.object(client_cls, "iter_bill_query", new=fake_iter),
        )

    def test_rules_seeded(self):
        """The rules measured on the account are shipped with the module."""
        expected = {
            ("PUR_PurchaseOrder", "CGDD01_SYS"): ("CGDD", "%y%m", 4, "month", "FBillNo"),
            ("SAL_SaleOrder", "XSDD01_SYS"): ("XSDD", "%y%m", 4, "month", "FBillNo"),
            ("PRD_PickMtrl", "SCLLD01_SYS"): ("SOUT", "%y%m", 4, "month", "FBillNo"),
            ("PRD_MO", "SCDD03_SYS"): ("MO", "%y%m", 4, "month", "FBillNo"),
            ("SFC_OperationReport", "GXHB01_SYS"): ("GXHB", "%y%m", 5, "none", "FBillNo"),
            ("AP_Payable", "YFD02_SYS"): ("AP", "%y%m", 5, "none", "FBillNo"),
            ("PUR_PriceCategory", ""): ("CGJM", False, 6, "none", "FNumber"),
            ("PUR_PAT", ""): ("CGTJ", False, 4, "none", "FBillNo"),
        }
        for (form_id, bill_type), values in expected.items():
            rule = self.rule_model._sn_find_rule(form_id, bill_type, self.company)
            self.assertTrue(rule, "%s / %s has a numbering rule" % (form_id, bill_type))
            self.assertEqual(
                (rule.prefix, rule.date_format or False, rule.serial_padding,
                 rule.serial_reset, rule.kingdee_number_field),
                values)

    def test_allocation_aligns_with_account_and_shares_series(self):
        """The counter starts after the Kingdee maximum; shared forms share it."""
        numbers = {
            "PUR_PurchaseOrder": ["CGDD26120042"],
            "SAL_SaleOrder": ["XSDD26120010"],
            "PRD_PickMtrl": ["SOUT26120007"],
            "AP_Payable": ["AP261219138"],
            "SFC_OperationReport": ["GXHB261232246"],
            "PUR_PriceCategory": ["CGJM001270"],
            "PUR_PAT": ["CGTJ0834"],
        }
        enabled, query = self._patch_client(numbers)
        with enabled, query:
            doc_date = datetime(2026, 12, 19, 8, 0, 0)
            allocate = self.rule_model._sn_allocate_number
            self.assertEqual(
                allocate(self.company, "PUR_PurchaseOrder", "CGDD01_SYS", document_date=doc_date),
                "CGDD26120043")
            self.assertEqual(
                allocate(self.company, "PUR_PurchaseOrder", "CGDD01_SYS", document_date=doc_date),
                "CGDD26120044")
            self.assertEqual(
                allocate(self.company, "SAL_SaleOrder", "XSDD01_SYS", document_date=doc_date),
                "XSDD26120011")
            self.assertEqual(
                allocate(self.company, "PRD_PickMtrl", "SCLLD01_SYS", document_date=doc_date),
                "SOUT26120008")
            self.assertEqual(
                allocate(self.company, "PRD_PickMtrl", "SCLLD01_SYS", document_date=doc_date),
                "SOUT26120009")
            self.assertEqual(
                allocate(self.company, "AP_Payable", "YFD02_SYS", document_date=doc_date),
                "AP261219139")
            self.assertEqual(
                allocate(self.company, "AP_Payable", "YFD02_SYS", document_date=doc_date),
                "AP261219140")
            self.assertEqual(
                allocate(self.company, "SFC_OperationReport", "GXHB01_SYS",
                         create_date=doc_date),
                "GXHB261232247")
            self.assertEqual(
                allocate(self.company, "PUR_PriceCategory", ""),
                "CGJM001271")
            self.assertEqual(
                allocate(self.company, "PUR_PAT", ""),
                "CGTJ0835")

    def test_document_creates_follow_the_kingdee_rule(self):
        """A purchase order, sales order, price list and adjustment take the rule."""
        numbers = {
            "PUR_PurchaseOrder": ["CGDD26120042"],
            "SAL_SaleOrder": ["XSDD26120010"],
            "PUR_PriceCategory": ["CGJM001270"],
            "PUR_PAT": ["CGTJ0834"],
        }
        enabled, query = self._patch_client(numbers)
        with enabled, query:
            purchase = self.env["purchase.order"].create({
                "partner_id": self.vendor.id,
                "date_order": "2026-12-19 08:00:00",
            })
            self.assertEqual(purchase.name, "CGDD26120043")
            sale = self.env["sale.order"].create({
                "partner_id": self.customer.id,
                "date_order": "2026-12-19 08:00:00",
            })
            self.assertEqual(sale.name, "XSDD26120011")
            price_list = self.env["sn.purchase.price.list"].create({
                "name": "ZZ Numbered Price List",
                "partner_id": self.vendor.id,
                "currency_id": self.company.currency_id.id,
                "company_id": self.company.id,
            })
            self.assertEqual(price_list.kingdee_number, "CGJM001271")
            adjustment = self.env["sn.purchase.price.adjust"].create({
                "description": "ZZ Numbered Adjustment",
                "reason": "TJYY03_SYS",
                "date": "2026-12-19",
                "company_id": self.company.id,
            })
            self.assertEqual(adjustment.name, "CGTJ0835")

    def test_purchase_order_number_stays_and_rename_syncs_kingdee(self):
        """The creation number survives approval and a rename is queued."""
        numbers = {"PUR_PurchaseOrder": ["CGDD26120042"]}
        enabled, query = self._patch_client(numbers)
        with enabled, query:
            purchase = self.env["purchase.order"].create({
                "partner_id": self.vendor.id,
                "date_order": "2026-12-19 08:00:00",
            })
        self.assertEqual(purchase.name, "CGDD26120043")
        purchase.with_context(sn_kingdee_syncing=True).write({
            "date_approve": "2027-01-05 08:00:00",
            "state": "purchase",
        })
        map_row = self.env["sn.wsd.kingdee.bill.map"].search([
            ("kind", "=", "purchase_order"),
        ], limit=1)
        self.assertFalse(purchase._kingdee_ensure_rule_number(map_row))
        self.assertEqual(purchase.name, "CGDD26120043")

        purchase.with_context(sn_kingdee_syncing=True).write({
            "kingdee_number": purchase.name,
            "kingdee_master_id": "900001",
            "kingdee_sync_state": "audited",
        })
        with patch.object(type(purchase), "_kingdee_auto_push",
                          return_value=True):
            purchase.write({"name": "CGDD26120099"})
        self.assertEqual(purchase.kingdee_number, "CGDD26120099")
        self.assertEqual(purchase.kingdee_sync_state, "modified")

    def test_converted_order_takes_odoo_number_as_fbillno(self):
        """The converted target is renumbered to the Odoo number before Save."""
        purchase = self.env["purchase.order"].create({
            "name": "CGDD26120043",
            "partner_id": self.vendor.id,
            "date_order": "2026-12-19 08:00:00",
        })
        purchase.with_context(sn_kingdee_syncing=True).write({
            "kingdee_number": purchase.name,
            "kingdee_master_id": "900001",
            "kingdee_sync_state": "error",
        })
        map_row = self.env["sn.wsd.kingdee.bill.map"].search([
            ("kind", "=", "purchase_order"),
        ], limit=1)

        class FakeClient:
            def __init__(self):
                self.stored = "CGDD26120042"
                self.actions = []
                self.saved = []

            def bill_state(self, form_id, number, record_id=None):
                return {
                    "id": "900001", "number": self.stored, "status": "C",
                    "cancelled": False, "closed": False,
                }

            def bill_action(self, api_name, form_id, numbers=None,
                            res_record=None, **kwargs):
                self.actions.append((api_name, list(numbers or [])))

            def save(self, form_id, model, res_record=None, **options):
                self.saved.append((form_id, model, options))
                if model.get("FBillNo"):
                    self.stored = model["FBillNo"]
                return {}

            def view(self, form_id, number=None, record_id=None,
                     res_record=None, **kwargs):
                return {"record_id": record_id}

            def get_response_data(self, answer):
                return {
                    "Id": "900001", "FBillNo": self.stored,
                    "POOrderEntry": [],
                }

        client = FakeClient()
        data = purchase._kingdee_align_target_order_number(
            client, map_row,
            {"Id": "900001", "FBillNo": "CGDD26120042", "POOrderEntry": []},
            "900001")
        self.assertEqual(client.actions,
                         [("UnAudit", ["CGDD26120042"])])
        self.assertEqual(client.saved[0][1],
                         {"FID": 900001, "FBillNo": "CGDD26120043"})
        self.assertEqual(client.saved[0][2].get("NeedUpDateFields"),
                         ["FBillNo"])
        self.assertEqual(data["FBillNo"], "CGDD26120043")

    def test_unavailable_account_aligns_on_the_next_allocation(self):
        """Without the account the counter is kept unaligned and aligned later."""
        client_cls = type(self.env["sn.wsd.kingdee.client"])
        with patch.object(client_cls, "is_enabled", return_value=False):
            number = self.rule_model._sn_allocate_number(
                self.company, "PUR_PurchaseOrder", "CGDD01_SYS",
                document_date=datetime(2026, 12, 19, 8, 0, 0))
            self.assertEqual(number, "CGDD26120001")
        counter = self.env["sn.wsd.kingdee.number.counter"].search([
            ("rule_id", "=", self.rule_model._sn_find_rule(
                "PUR_PurchaseOrder", "CGDD01_SYS", self.company).id),
            ("company_id", "=", self.company.id),
        ], limit=1)
        self.assertTrue(counter)
        self.assertFalse(counter.synced)
        enabled, query = self._patch_client(
            {"PUR_PurchaseOrder": ["CGDD26120042"]})
        with enabled, query:
            number = self.rule_model._sn_allocate_number(
                self.company, "PUR_PurchaseOrder", "CGDD01_SYS",
                document_date=datetime(2026, 12, 19, 8, 0, 0))
        self.assertEqual(number, "CGDD26120043")
        self.assertTrue(counter.synced)

    def test_picking_and_mo_creates_follow_the_rule(self):
        """A pushed transfer and a production order take their Kingdee rule."""
        numbers = {
            "STK_MISCELLANEOUS": ["QTRK26120055"],
            "PRD_MO": ["MO26120041"],
        }
        enabled, query = self._patch_client(numbers)
        with enabled, query:
            warehouse = self.env["stock.warehouse"].search(
                [("company_id", "=", self.company.id)], limit=1)
            picking_type = warehouse.other_in_type_id or self.env[
                "stock.picking.type"].search([
                    ("company_id", "=", self.company.id),
                    ("sequence_code", "=", "OIN"),
                ], limit=1)
            self.assertTrue(picking_type)
            picking = self.env["stock.picking"].create({
                "picking_type_id": picking_type.id,
                "location_id": (picking_type.default_location_src_id
                                or warehouse.lot_stock_id).id,
                "location_dest_id": (picking_type.default_location_dest_id
                                     or warehouse.lot_stock_id).id,
                "scheduled_date": "2026-12-19 08:00:00",
            })
            self.assertEqual(picking.name, "QTRK26120056")
            product = self.env["product.product"].create({
                "name": "ZZ Numbering MO Product",
                "type": "consu",
            })
            production = self.env["mrp.production"].create({
                "product_id": product.id,
                "product_qty": 1.0,
                "picking_type_id": warehouse.manu_type_id.id,
                "date_start": "2026-12-19 08:00:00",
            })
            self.assertEqual(production.name, "MO26120042")

    def test_legacy_document_number_is_realigned_before_push(self):
        """An old Odoo-style number is replaced by a rule number before Save."""
        numbers = {
            "PUR_PurchaseOrder": ["CGDD26120042"],
            "PUR_PriceCategory": ["CGJM001270"],
        }
        enabled, query = self._patch_client(numbers)
        with enabled, query:
            purchase = self.env["purchase.order"].create({
                "name": "P99999",
                "partner_id": self.vendor.id,
                "date_order": "2026-12-19 08:00:00",
            })
            self.assertEqual(purchase.name, "P99999")
            self.rule_model._sn_ensure_document_number(
                purchase, "PUR_PurchaseOrder", "CGDD01_SYS",
                document_date=purchase.date_order, target_field="name")
            self.assertEqual(purchase.name, "CGDD26120043")
            self.assertFalse(self.rule_model._sn_ensure_document_number(
                purchase, "PUR_PurchaseOrder", "CGDD01_SYS",
                document_date=purchase.date_order, target_field="name"))
            price_list = self.env["sn.purchase.price.list"].create({
                "name": "ZZ Legacy Price List",
                "partner_id": self.vendor.id,
                "currency_id": self.company.currency_id.id,
                "company_id": self.company.id,
                "kingdee_number": "ODJM000099",
            })
            self.rule_model._sn_ensure_document_number(
                price_list, "PUR_PriceCategory", "",
                document_date=fields.Date.context_today(self),
                target_field="kingdee_number")
            self.assertEqual(price_list.kingdee_number, "CGJM001271")

    def test_sale_order_update_keeps_source_entries(self):
        """A re-saved order keeps its FEntryID and is un-audited before Save."""
        numbers = {"SAL_SaleOrder": ["XSDD26120010"]}
        enabled, query = self._patch_client(numbers)
        with enabled, query:
            product = self.env["product.product"].create({
                "name": "ZZ Entry Product",
                "type": "consu",
            })
            order = self.env["sale.order"].create({
                "partner_id": self.customer.id,
                "date_order": "2026-12-19 08:00:00",
                "order_line": [(0, 0, {
                    "product_id": product.id,
                    "product_uom_qty": 1.0,
                    "price_unit": 10.0,
                })],
            })
            line = order.order_line[:1]
            line.kingdee_entry_id = 123456
            map_row = self.env["sn.wsd.kingdee.bill.map"].search(
                [("kind", "=", "sale_order")], limit=1)
            parts = order._kingdee_bill_parts("sale_order", map_row, self.account)
            self.assertEqual(parts["FSaleOrderEntry"][0].get("FEntryID"), 123456)
            order.write({
                "kingdee_number": order.name,
                "kingdee_master_id": "109970",
            })
            calls = []

            class FakeClient:
                def bill_state(self, form_id, number):
                    return {"status": "C", "closed": False}

                def bill_action(self, api_name, form_id, numbers=None, res_record=None):
                    calls.append((api_name, numbers))

            order._kingdee_prepare_existing_document(
                FakeClient(), map_row, order.kingdee_number)
            self.assertEqual(calls, [("UnAudit", [order.kingdee_number])])

    def _create_synced_sale_order(self):
        """A confirmed order the account already holds, with one line."""
        product = self.env["product.product"].create({
            "name": "ZZ Order Product",
            "type": "consu",
        })
        order = self.env["sale.order"].create({
            "partner_id": self.customer.id,
            "date_order": "2026-12-19 08:00:00",
            "order_line": [(0, 0, {
                "product_id": product.id,
                "product_uom_qty": 6.0,
                "price_unit": 23.0,
            })],
        })
        order.with_context(sn_kingdee_syncing=True).write({
            "state": "sale",
            "kingdee_number": order.name,
            "kingdee_master_id": "109970",
            "kingdee_sync_state": "audited",
        })
        return order

    def test_sale_order_change_marks_modified_and_schedules_update(self):
        """Editing a confirmed pushed order queues its update in Kingdee."""
        order = self._create_synced_sale_order()
        line = order.order_line[:1]
        sale_class = type(self.env["sale.order"])
        with patch.object(sale_class, "_kingdee_defer_push",
                          return_value=True) as defer:
            line.write({"product_uom_qty": 3.0})
        self.assertEqual(order.kingdee_sync_state, "modified")
        self.assertEqual(order.kingdee_change_seq, 1)
        self.assertIn("waiting to update Kingdee", order.kingdee_sync_message)
        self.assertEqual(defer.call_count, 1)
        with patch.object(sale_class, "_kingdee_defer_push",
                          return_value=True) as defer:
            line.write({"price_unit": 25.0})
        self.assertEqual(order.kingdee_change_seq, 2)
        self.assertEqual(defer.call_count, 1)
        with patch.object(sale_class, "_kingdee_defer_push",
                          return_value=True) as defer:
            order.write({"date_order": "2026-12-20 08:00:00"})
        self.assertEqual(order.kingdee_change_seq, 3)
        self.assertEqual(defer.call_count, 1)

    def test_sale_order_unchanged_or_syncing_write_is_ignored(self):
        """Writing the same value or writing while synchronizing sends nothing."""
        order = self._create_synced_sale_order()
        line = order.order_line[:1]
        sale_class = type(self.env["sale.order"])
        with patch.object(sale_class, "_kingdee_defer_push",
                          return_value=True) as defer:
            line.write({"product_uom_qty": 6.0})
            line.write({"sequence": line.sequence})
            line.with_context(sn_kingdee_syncing=True).write({
                "product_uom_qty": 3.0})
            order.write({"name": order.name})
        self.assertEqual(order.kingdee_sync_state, "audited")
        self.assertEqual(order.kingdee_change_seq, 0)
        defer.assert_not_called()

    def test_sale_order_line_create_and_unlink_mark_modified(self):
        """Adding or removing a line of a pushed order updates the account copy."""
        order = self._create_synced_sale_order()
        product = order.order_line[:1].product_id
        sale_class = type(self.env["sale.order"])
        with patch.object(sale_class, "_kingdee_defer_push",
                          return_value=True) as defer:
            extra = self.env["sale.order.line"].create({
                "order_id": order.id,
                "product_id": product.id,
                "product_uom_qty": 1.0,
                "price_unit": 10.0,
            })
        self.assertEqual(order.kingdee_sync_state, "modified")
        self.assertEqual(order.kingdee_change_seq, 1)
        self.assertEqual(defer.call_count, 1)
        with patch.object(sale_class, "_kingdee_defer_push",
                          return_value=True) as defer:
            extra.unlink()
        self.assertEqual(order.kingdee_change_seq, 2)
        self.assertEqual(defer.call_count, 1)

    def test_sale_order_readback_compares_lines_taxes_and_prices(self):
        """The read-back checks line count, tax rates and rounded prices."""
        order = self._create_synced_sale_order()
        line = order.order_line[:1]
        self.assertEqual(order._kingdee_bill_entry_count(), 1)
        rate = order._kingdee_tax_rate(line)
        self.assertEqual(order._kingdee_bill_tax_rates(), [rate])
        data = {
            "SaleOrderEntry": [{
                "Seq": 1,
                "Price": 20.353982,
                "TaxPrice": 23.0,
                "EntryTaxRate": rate,
            }],
        }
        self.assertEqual(order._kingdee_readback_entry_count(data), 1)
        self.assertEqual(order._kingdee_readback_tax_rates(data), [rate])
        with patch.object(type(order), "_kingdee_bill_unit_prices",
                          return_value=[(20.353333, 23.0)]):
            self.assertEqual(order._kingdee_price_difference(data), "")
            data["SaleOrderEntry"][0]["Price"] = 20.5
            self.assertTrue(order._kingdee_price_difference(data))

    def test_company_without_account_keeps_native_numbering(self):
        """A company without a Kingdee account is left to the Odoo sequence."""
        other_company = self.env["res.company"].create({
            "name": "ZZ No Kingdee Company",
        })
        self.assertFalse(self.rule_model._sn_allocate_number(
            other_company, "PUR_PurchaseOrder", "CGDD01_SYS",
            document_date=fields.Datetime.now()))
