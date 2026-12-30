# -*- coding: utf-8 -*-
"""Purchase price lists and adjustments: payload, push order, application.

The account itself is not called here: the WebAPI client is replaced by a stub
that records the calls, which is what proves the two things this module is
responsible for - the **shape** of the payload and the **order** of the lifecycle
steps (Save, Submit, Audit, and the ``Effectitve`` operation the account publishes
for 采购调价表). Whether the account accepts that payload is answered by
``tools/try_save_price_list.py``, not by a unit test.
"""

from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

LIST_FORM_ID = "PUR_PriceCategory"
ADJUST_FORM_ID = "PUR_PAT"


@tagged("post_install", "-at_install")
class TestPurchasePrices(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The prices of the account are kept with six decimals (1.017699 =
        # 1.15 / 1.13); the assertions below compare them at that precision.
        precision = cls.env["decimal.precision"].search(
            [("name", "=", "Product Price")], limit=1)
        if precision:
            precision.digits = 6
        cls.company = cls.env.company
        cls.currency = cls.company.currency_id
        cls.currency.kingdee_number = "PRE001"
        cls.uom = cls.env["uom.uom"].search([], limit=1)
        cls.uom.kingdee_number = "001"
        cls.supplier = cls.env["res.partner"].create({
            "name": "ZZ Test Supplier",
            "supplier_rank": 1,
            "kingdee_supplier_number": "ZZ-TEST-001",
            "kingdee_supplier_state": "audited",
        })
        cls.product = cls.env["product.template"].create({
            "name": "ZZ Test Material",
            "kingdee_number": "ZZ-TEST-MAT",
            "uom_id": cls.uom.id,
            "standard_price": 10.0,
        })
        cls.price_list = cls.env["sn.purchase.price.list"].create({
            "name": "ZZ Test Price List",
            "partner_id": cls.supplier.id,
            "currency_id": cls.currency.id,
            "line_ids": [(0, 0, {
                "product_tmpl_id": cls.product.id,
                "product_uom_id": cls.uom.id,
                "price": 10.0,
                "sn_tax_price": 10.0,
                "sn_price_exclude_tax": 8.849558,
                "sn_tax_rate": 13.0,
                "date_start": "2026-01-01",
                "date_end": "2100-01-01",
            })],
        })
        cls.price_list.line_ids.with_context(sn_approval_write=True).write({
            "sn_approved": True,
        })
        cls.price_list._kingdee_mark_done(
            "audited", "test", number=cls.price_list.kingdee_number, master_id="42")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _stub_client(self, calls, save_error=None):
        """Replace the WebAPI client by a recorder."""
        client_model = type(self.env["sn.wsd.kingdee.client"])

        def fake_save(form_id, model, res_record=None, **options):
            calls.append(("save", form_id, model))
            if save_error:
                raise save_error
            return {"Result": {"ResponseStatus": {"IsSuccess": True},
                               "Id": 42, "Number": model.get("FNumber")
                               or model.get("FBillNo")}}

        def fake_bill_action(api_name, form_id, numbers=None, ids=None, res_record=None):
            calls.append((api_name, form_id, numbers))

        return (
            patch.object(client_model, "save", side_effect=fake_save),
            patch.object(client_model, "bill_action", side_effect=fake_bill_action),
            patch.object(client_model, "get_default_org", return_value="100"),
            patch.object(client_model, "is_enabled", return_value=True),
            patch.object(client_model, "document_status", return_value="A"),
            patch.object(client_model, "iter_bill_query", return_value=[]),
            patch.object(client_model, "view", return_value={}),
        )

    def _adjustment(self, adjust_type="A", after_price=12.0, date_start="2026-06-01"):
        return self.env["sn.purchase.price.adjust"].create({
            "description": "ZZ Test Adjustment",
            "reason": "TJYY03_SYS",
            "line_ids": [(0, 0, {
                "price_entry_id": self.price_list.line_ids[:1].id,
                "adjust_type": adjust_type,
                "after_price": after_price,
                "after_tax_price": round(after_price / 1.13, 6),
                "after_tax_rate": 13.0,
                "date_start": date_start,
            })],
        })

    # ------------------------------------------------------------------
    # Payload
    # ------------------------------------------------------------------
    def test_price_list_payload(self):
        """The header is flat, the entries nested under the metadata entity key."""
        payload = self.price_list._kingdee_payload(self.env["sn.wsd.kingdee.client"])
        self.assertEqual(payload["FNumber"], self.price_list.kingdee_number)
        self.assertEqual(payload["FSupplierID"], {"FNumber": "ZZ-TEST-001"})
        self.assertEqual(payload["FCurrencyID"], {"FNumber": "PRE001"})
        self.assertEqual(payload["FPriceType"], "2")
        self.assertEqual(payload["FPriceObject"], "A")
        self.assertIn("FDefPriceListId", payload)
        entries = payload["FPriceListEntry"]
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["FMaterialId"], {"FNumber": "ZZ-TEST-MAT"})
        self.assertEqual(entry["FUnitID"], {"FNumber": "001"})
        self.assertAlmostEqual(entry["FPrice"], 8.849558)
        self.assertAlmostEqual(entry["FTaxPrice"], 10.0)
        self.assertAlmostEqual(entry["FTaxRate"], 13.0)
        self.assertEqual(entry["FEntryEffectiveDate"], "2026-01-01")
        self.assertEqual(entry["FEntryExpiryDate"], "2100-01-01")
        self.assertEqual(entry["FDisableStatus"], "B")

    def test_a_vendor_price_added_in_the_standard_screen_joins_a_price_list(self):
        """A row created without a list is filed under the supplier's list."""
        partner = self.env["res.partner"].create({
            "name": "ZZ Walk-in Vendor", "supplier_rank": 1,
            "kingdee_supplier_number": "ZZ-TEST-WALK"})
        entry = self.env["product.supplierinfo"].create({
            "partner_id": partner.id,
            "product_tmpl_id": self.product.id,
            "price": 3.5,
        })
        self.assertTrue(entry.sn_price_list_id)
        self.assertEqual(entry.sn_price_list_id.partner_id, partner)
        self.assertTrue(entry.sn_price_list_id.kingdee_number)
        self.assertTrue(entry.sn_price_list_id.is_default_price_list)
        second = self.env["product.supplierinfo"].create({
            "partner_id": partner.id,
            "product_tmpl_id": self.product.id,
            "min_qty": 10.0,
            "price": 3.0,
        })
        self.assertEqual(second.sn_price_list_id, entry.sn_price_list_id)
        self.assertEqual(sorted(second.sn_price_list_id.line_ids.ids),
                         sorted([entry.id, second.id]))

    def test_price_list_payload_resolves_the_company_currency_number(self):
        """The price list reads the currency number like the documents do."""
        self.currency.kingdee_number = False
        try:
            expected = self.price_list._kd_currency_number(self.currency)
            payload = self.price_list._kingdee_payload(
                self.env["sn.wsd.kingdee.client"])
        finally:
            self.currency.kingdee_number = "PRE001"
        self.assertTrue(expected)
        self.assertEqual(payload["FCurrencyID"], {"FNumber": expected})

    def test_price_list_readback_uses_the_view_property_names(self):
        """A View answers the property names, not the BillQuery field keys."""
        data = {
            "Number": "CGJM001276",
            "Name": [{"Key": 2052, "Value": "ZZ View List"}],
            "DocumentStatus": "C",
            "ForbidStatus": "A",
            "SupplierID": {"Number": "01.495"},
            "CurrencyID": {"Number": "PRE001"},
            "PriceType": "2",
            "PriceObject": "A",
        }
        flat = self.price_list._kingdee_data_from_view(data)
        self.assertEqual(flat["FNumber"], "CGJM001276")
        self.assertEqual(flat["FName"], "ZZ View List")
        self.assertEqual(flat["FDocumentStatus"], "C")
        self.assertEqual(flat["FSupplierID.FNumber"], "01.495")
        self.assertEqual(self.price_list._kingdee_sync_state(flat), "audited")

    def test_a_buyer_submits_and_a_manager_approves_and_pushes(self):
        """A new list has a next step: submit for approval, then approve."""
        buyer = new_test_user(
            self.env, login="zz_price_buyer",
            groups="base.group_user,purchase.group_purchase_user",
        ).with_company(self.company)
        price_list = self.env["sn.purchase.price.list"].with_user(buyer).create({
            "name": "ZZ Approval List",
            "partner_id": self.supplier.id,
            "currency_id": self.currency.id,
            "line_ids": [(0, 0, {
                "product_tmpl_id": self.product.id,
                "product_uom_id": self.uom.id,
                "price": 10.0,
                "sn_tax_price": 10.0,
                "sn_price_exclude_tax": 8.849558,
                "sn_tax_rate": 13.0,
                "date_start": "2026-01-01",
                "date_end": "2100-01-01",
            })],
        })
        self.assertEqual(price_list.sn_approval_state, "to_submit")
        self.assertFalse(price_list.sn_approval_requested)
        price_list.with_user(buyer).action_sn_submit_approval()
        price_list.invalidate_recordset()
        self.assertTrue(price_list.sn_approval_requested)
        self.assertEqual(price_list.sn_approval_requested_by, buyer)
        self.assertEqual(price_list.sn_approval_state, "submitted")
        with self.assertRaises(AccessError):
            price_list.with_user(buyer).action_sn_approve()
        admin = self.env.ref("base.user_admin")
        calls = []
        patches = self._stub_client(calls)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
            price_list.with_user(admin).action_sn_approve()
        self.assertEqual([call[0] for call in calls],
                         ["save", "Submit", "Audit"])
        self.assertEqual(price_list.kingdee_sync_state, "audited")
        self.assertTrue(price_list.sn_all_entries_approved)
        self.assertFalse(price_list.sn_approval_requested)
        self.assertEqual(price_list.sn_approval_state, "approved")
        self.assertTrue(price_list.line_ids.sn_approved)

    def test_changing_an_entry_withdraws_the_approval_request(self):
        """An edit after submission needs a new approval, not a stale one."""
        buyer = new_test_user(
            self.env, login="zz_price_buyer_edit",
            groups="base.group_user,purchase.group_purchase_user",
        ).with_company(self.company)
        price_list = self.env["sn.purchase.price.list"].with_user(buyer).create({
            "name": "ZZ Approval Edit",
            "partner_id": self.supplier.id,
            "currency_id": self.currency.id,
            "line_ids": [(0, 0, {
                "product_tmpl_id": self.product.id,
                "product_uom_id": self.uom.id,
                "price": 10.0,
                "date_start": "2026-01-01",
            })],
        })
        price_list.with_user(buyer).action_sn_submit_approval()
        self.assertTrue(price_list.sn_approval_requested)
        price_list.line_ids.with_user(buyer).write({"price": 11.0})
        price_list.invalidate_recordset()
        self.assertFalse(price_list.sn_approval_requested)
        self.assertFalse(price_list.line_ids.sn_approved)
        self.assertEqual(price_list.sn_approval_state, "to_submit")

    def test_payload_carries_the_internal_id_for_an_update(self):
        """Without the id the account takes a re-save as a new list ("编码唯一")."""
        self.price_list.kingdee_master_id = "861888"
        payload = self.price_list._kingdee_payload(self.env["sn.wsd.kingdee.client"])
        self.assertEqual(payload["FID"], 861888)
        self.price_list.kingdee_master_id = False
        payload = self.price_list._kingdee_payload(self.env["sn.wsd.kingdee.client"])
        self.assertNotIn("FID", payload)

    def test_payload_carries_the_entry_id_of_an_existing_row(self):
        """Existing rows are sent with FEntryID so the account updates them in place.

        Without the id the account deletes the existing row and creates a new one,
        which is refused for a row already pushed down to a price adjustment.
        """
        client_model = type(self.env["sn.wsd.kingdee.client"])
        view_payload = {
            "Result": {
                "ResponseStatus": {"IsSuccess": True},
                "Result": {
                    "Id": 42,
                    "Number": self.price_list.kingdee_number,
                    "PriceListEntry": [
                        {
                            "Id": 120483,
                            "MaterialId": {"Number": "ZZ-TEST-MAT"},
                            "UnitId": {"Number": "001"},
                            "FROMQTY": 0.0,
                            "EffectiveDate": "2026-01-01T00:00:00",
                        },
                        {
                            "Id": 120484,
                            "MaterialId": {"Number": "ZZ-OTHER"},
                            "UnitId": {"Number": "001"},
                            "FROMQTY": 0.0,
                            "EffectiveDate": "2026-01-01T00:00:00",
                        },
                    ],
                },
            },
        }
        with patch.object(client_model, "is_enabled", return_value=True), \
                patch.object(client_model, "view", return_value=view_payload) as view_mock:
            payload = self.price_list._kingdee_payload(
                self.env["sn.wsd.kingdee.client"])
        self.assertTrue(view_mock.called)
        self.assertEqual(payload["FPriceListEntry"][0]["FEntryID"], 120483)
        # A row the account does not hold yet stays a new row.
        self.price_list.line_ids.with_context(sn_approval_write=True).write({
            "date_start": "2027-01-01",
        })
        with patch.object(client_model, "is_enabled", return_value=True), \
                patch.object(client_model, "view", return_value=view_payload):
            payload = self.price_list._kingdee_payload(
                self.env["sn.wsd.kingdee.client"])
        self.assertNotIn("FEntryID", payload["FPriceListEntry"][0])

    def test_push_reads_the_internal_id_of_a_mirror(self):
        """A list imported without its FID gets it from the account before Save."""
        price_list = self.price_list.copy({
            "name": "ZZ Mirror Without Id",
            "kingdee_number": "CGJM-TEST-ID",
            "kingdee_master_id": False,
        })
        client_model = type(self.env["sn.wsd.kingdee.client"])
        with patch.object(client_model, "is_enabled", return_value=True), \
                patch.object(client_model, "iter_bill_query",
                             return_value=[{"FID": 424027, "FNumber": "CGJM-TEST-ID"}]), \
                patch.object(client_model, "view", return_value={}):
            self.assertEqual(price_list._kingdee_ensure_master_id(), "424027")
        self.assertEqual(price_list.kingdee_master_id, "424027")
        self.assertEqual(
            price_list._kingdee_payload(self.env["sn.wsd.kingdee.client"])["FID"],
            424027)

    def test_entry_carries_the_material_specification(self):
        """The row keeps the specification so the lists can show and search it."""
        self.product.material_specification = "63% 熔制 强力牌"
        entry = self.price_list.line_ids
        entry.invalidate_recordset(["sn_material_specification"])
        self.assertEqual(entry.sn_material_specification, "63% 熔制 强力牌")
        self.assertEqual(
            self.env["product.supplierinfo"].search_count(
                [("sn_material_specification", "ilike", "熔制")]), 1)

    def test_price_list_payload_fills_the_band_the_account_requires(self):
        """Both bounds are mandatory there, and a zero counts as "not filled"."""
        payload = self.price_list._kingdee_payload(self.env["sn.wsd.kingdee.client"])
        entry = payload["FPriceListEntry"][0]
        self.assertAlmostEqual(entry["FUpPrice"], 10.0)
        self.assertAlmostEqual(entry["FDownPrice"], round(10.0 * 0.81, 6))
        # A band the user fills in wins over the default.
        self.price_list.line_ids.write({"sn_up_price": 12.0, "sn_down_price": 9.0})
        entry = self.price_list._kingdee_payload(
            self.env["sn.wsd.kingdee.client"])["FPriceListEntry"][0]
        self.assertAlmostEqual(entry["FUpPrice"], 12.0)
        self.assertAlmostEqual(entry["FDownPrice"], 9.0)

    def test_entry_autofills_tax_and_price_band(self):
        """A new entry derives its tax rate, tax excluded price and price band."""
        country = self.env["res.country"].search([], limit=1)
        tax_group = self.env["account.tax.group"].create({
            "name": "ZZ Tax Group",
            "country_id": country.id,
        })
        purchase_tax = self.env["account.tax"].create({
            "name": "ZZ Purchase 13%",
            "amount": 13.0,
            "amount_type": "percent",
            "type_tax_use": "purchase",
            "tax_group_id": tax_group.id,
            "country_id": country.id,
        })
        product = self.env["product.template"].create({
            "name": "ZZ Taxed Material",
            "uom_id": self.uom.id,
            "supplier_taxes_id": [(6, 0, purchase_tax.ids)],
        })
        entry = self.env["product.supplierinfo"].with_context(
            sn_kingdee_no_auto_push=True, sn_kingdee_syncing=True,
        ).create({
            "partner_id": self.supplier.id,
            "product_tmpl_id": product.id,
            "product_uom_id": self.uom.id,
            "price": 1.15,
        })
        self.assertAlmostEqual(entry.sn_tax_rate, 13.0)
        self.assertAlmostEqual(entry.sn_price_exclude_tax, 1.017699)
        self.assertAlmostEqual(entry.sn_up_price, 1.15)
        self.assertAlmostEqual(entry.sn_down_price, round(1.15 * 0.81, 6))
        entry.write({"price": 2.26})
        self.assertAlmostEqual(entry.sn_price_exclude_tax, 2.0, places=6)
        self.assertAlmostEqual(entry.sn_up_price, 2.26)
        self.assertAlmostEqual(entry.sn_down_price, round(2.26 * 0.81, 6))

    def test_entry_keeps_explicit_kingdee_values(self):
        """Values read from the account (even zeroes) are not overwritten."""
        entry = self.env["product.supplierinfo"].with_context(
            sn_kingdee_no_auto_push=True, sn_kingdee_syncing=True,
        ).create({
            "partner_id": self.supplier.id,
            "product_tmpl_id": self.product.id,
            "product_uom_id": self.uom.id,
            "price": 1.15,
            "sn_tax_rate": 0.0,
            "sn_price_exclude_tax": 0.0,
            "sn_up_price": 1.15,
            "sn_down_price": 1.0925,
        })
        self.assertEqual(entry.sn_tax_rate, 0.0)
        self.assertEqual(entry.sn_price_exclude_tax, 0.0)
        self.assertAlmostEqual(entry.sn_up_price, 1.15)
        self.assertAlmostEqual(entry.sn_down_price, 1.0925)

    def test_price_list_payload_sends_a_long_term_expiry(self):
        """An entry without an end date is sent as the long term date, not empty."""
        self.price_list.line_ids.write({"date_end": False})
        payload = self.price_list._kingdee_payload(self.env["sn.wsd.kingdee.client"])
        self.assertEqual(
            payload["FPriceListEntry"][0]["FEntryExpiryDate"], "2100-01-01")

    def test_adjustment_payload(self):
        adjust = self._adjustment()
        payload = adjust._kingdee_payload(self.env["sn.wsd.kingdee.client"])
        self.assertEqual(payload["FBillNo"], adjust.name)
        self.assertEqual(payload["FPaReason"], {"FNumber": "TJYY03_SYS"})
        entry = payload["FPUR_PATENTRY"][0]
        self.assertEqual(entry["FPriceListId"],
                         {"FNumber": self.price_list.kingdee_number})
        self.assertEqual(entry["FAdjustType"], "A")
        self.assertAlmostEqual(entry["FAfterPrice"], round(12.0 / 1.13, 6))
        self.assertAlmostEqual(entry["FAfterTaxPrice"], 12.0)
        self.assertEqual(entry["FEffectiveDate"], "2026-06-01")

    def test_price_list_refuses_an_entry_without_a_kingdee_unit(self):
        """A unit the account does not know is reported before the call."""
        self.uom.kingdee_number = False
        with self.assertRaises(Exception):
            self.price_list._kingdee_check_ready()

    def test_price_list_refuses_an_entry_without_a_price(self):
        """A zero price gives a zero mandatory band in Kingdee: refuse it here."""
        self.price_list.line_ids.with_context(sn_approval_write=True).write({
            "price": 0.0,
        })
        with self.assertRaises(Exception) as caught:
            self.price_list._kingdee_check_ready()
        self.assertIn("have no price", str(caught.exception))

    def test_price_list_pushes_the_supplier_missing_its_number_first(self):
        """A contact used as vendor gets its supplier number and is saved first."""
        partner = self.env["res.partner"].create({
            "name": "ZZ Auto Supplier",
            "ref": "ZZ-AUTO-001",
        })
        price_list = self.env["sn.purchase.price.list"].create({
            "name": "ZZ Auto List",
            "partner_id": partner.id,
            "currency_id": self.currency.id,
            "line_ids": [(0, 0, {
                "product_tmpl_id": self.product.id,
                "product_uom_id": self.uom.id,
                "price": 10.0,
                "sn_tax_price": 10.0,
                "sn_price_exclude_tax": 8.849558,
                "sn_tax_rate": 13.0,
                "date_start": "2026-01-01",
            })],
        })
        price_list.line_ids.with_context(sn_approval_write=True).write({
            "sn_approved": True,
        })
        calls = []
        patches = self._stub_client(calls)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
            price_list.action_kingdee_save()
        self.assertEqual(partner.kingdee_supplier_number, "ZZ-AUTO-001")
        self.assertEqual(calls[0][0], "save")
        self.assertEqual(calls[0][1], "BD_Supplier")
        list_calls = [call for call in calls if call[1] == LIST_FORM_ID]
        self.assertTrue(list_calls)
        self.assertEqual(list_calls[0][0], "save")
        self.assertGreater(
            calls.index(list_calls[0]), 0,
            "the supplier must be saved before the price list")
        self.assertEqual(price_list.kingdee_sync_state, "audited")

    def test_price_list_reports_a_supplier_that_cannot_be_numbered(self):
        """A vendor with no group and no number is refused with its reason."""
        partner = self.env["res.partner"].create({"name": "ZZ No Number Supplier"})
        price_list = self.env["sn.purchase.price.list"].create({
            "name": "ZZ No Number List",
            "partner_id": partner.id,
            "currency_id": self.currency.id,
            "line_ids": [(0, 0, {
                "product_tmpl_id": self.product.id,
                "product_uom_id": self.uom.id,
                "price": 10.0,
                "date_start": "2026-01-01",
            })],
        })
        price_list.line_ids.with_context(sn_approval_write=True).write({
            "sn_approved": True,
        })
        partner_class = type(partner)
        patches = self._stub_client([])
        with patches[3], \
                patch.object(partner_class, "_kingdee_ensure_supplier_code", return_value=False):
            with self.assertRaises(Exception) as caught:
                price_list.action_kingdee_save()
        self.assertIn("no Kingdee supplier number", str(caught.exception))

    def test_adjustment_refuses_a_price_list_not_in_kingdee(self):
        """A locally numbered list that never reached Kingdee cannot be referenced."""
        unsynced = self.price_list.copy({
            "name": "ZZ Unsynced List",
            "kingdee_number": "ZZ-UNSYNCED",
            "kingdee_sync_state": "not_synced",
            "kingdee_master_id": False,
        })
        adjust = self.env["sn.purchase.price.adjust"].create({
            "description": "ZZ Unsynced Adjustment",
            "reason": "TJYY03_SYS",
            "line_ids": [(0, 0, {
                "price_entry_id": unsynced.line_ids[:1].id,
                "adjust_type": "A",
                "after_price": 12.0,
                "after_tax_price": round(12.0 / 1.13, 6),
                "after_tax_rate": 13.0,
                "date_start": "2026-06-01",
            })],
        })
        with self.assertRaises(Exception) as caught:
            adjust._kingdee_check_ready()
        self.assertIn("not in Kingdee yet", str(caught.exception))

    def test_apply_refuses_when_the_price_list_cannot_synchronize(self):
        """No local effective state when the referenced list stays out of Kingdee."""
        unsynced = self.price_list.copy({
            "name": "ZZ Unsynced List 2",
            "kingdee_number": "ZZ-UNSYNCED-2",
            "kingdee_sync_state": "not_synced",
            "kingdee_master_id": False,
        })
        adjust = self.env["sn.purchase.price.adjust"].create({
            "description": "ZZ Unsynced Adjustment 2",
            "reason": "TJYY03_SYS",
            "line_ids": [(0, 0, {
                "price_entry_id": unsynced.line_ids[:1].id,
                "adjust_type": "A",
                "after_price": 12.0,
                "after_tax_price": round(12.0 / 1.13, 6),
                "after_tax_rate": 13.0,
                "date_start": "2026-06-01",
            })],
        })
        client_model = type(self.env["sn.wsd.kingdee.client"])
        list_class = type(self.env["sn.purchase.price.list"])
        with patch.object(client_model, "is_enabled", return_value=True), \
                patch.object(list_class, "action_kingdee_save", return_value=None):
            with self.assertRaises(Exception) as caught:
                adjust.action_apply()
        self.assertIn("not in Kingdee yet", str(caught.exception))
        self.assertEqual(adjust.state, "draft")

    def test_adjustment_push_ensures_its_price_list_first(self):
        """The adjustment saves its referenced list before itself."""
        unsynced = self.price_list.copy({
            "name": "ZZ Unsynced List 3",
            "kingdee_number": "ZZ-UNSYNCED-3",
            "kingdee_sync_state": "not_synced",
            "kingdee_master_id": False,
        })
        unsynced.line_ids.with_context(sn_approval_write=True).write({
            "sn_approved": True,
        })
        adjust = self.env["sn.purchase.price.adjust"].create({
            "description": "ZZ Unsynced Adjustment 3",
            "reason": "TJYY03_SYS",
            "line_ids": [(0, 0, {
                "price_entry_id": unsynced.line_ids[:1].id,
                "adjust_type": "A",
                "after_price": 12.0,
                "after_tax_price": round(12.0 / 1.13, 6),
                "after_tax_rate": 13.0,
                "date_start": "2026-06-01",
            })],
        })
        calls = []
        patches = self._stub_client(calls)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
            adjust.action_kingdee_push()
        self.assertEqual(
            [(call[0], call[1]) for call in calls[:3]],
            [("save", LIST_FORM_ID), ("Submit", LIST_FORM_ID), ("Audit", LIST_FORM_ID)])
        self.assertEqual(
            [call[0] for call in calls[3:]],
            ["save", "Submit", "Audit", "Effectitve"])
        self.assertEqual(unsynced.kingdee_sync_state, "audited")
        self.assertEqual(adjust.kingdee_sync_state, "audited")
        self.assertEqual(adjust.kingdee_master_id, "42")

    def test_refresh_refuses_a_price_list_never_saved_to_kingdee(self):
        """Refresh checks the account instead of asking View for a local number."""
        price_list = self.env["sn.purchase.price.list"].create({
            "name": "ZZ Never Pushed",
            "partner_id": self.supplier.id,
            "currency_id": self.currency.id,
        })
        client_model = type(self.env["sn.wsd.kingdee.client"])
        with patch.object(client_model, "document_status", return_value=""), \
                patch.object(client_model, "view") as view_mock:
            price_list.action_kingdee_pull()
        self.assertFalse(view_mock.called)
        self.assertEqual(price_list.kingdee_sync_state, "error")
        self.assertIn("has not been saved to Kingdee yet", price_list.kingdee_sync_message)

    def test_adjustment_refresh_reads_status_and_effective_flag(self):
        """The outbound-only adjustment reads its own status back by FBillNo."""
        adjust = self._adjustment()
        client_model = type(self.env["sn.wsd.kingdee.client"])
        rows = {"Result": [{
            "FBillNo": adjust.name,
            "FDocumentStatus": "C",
            "FEffectiveStatus": "A",
        }]}
        with patch.object(client_model, "bill_query", return_value=rows):
            adjust.action_kingdee_pull()
        self.assertEqual(adjust.kingdee_sync_state, "audited")
        self.assertTrue(adjust.is_effective)

    def test_adjustment_refresh_refuses_a_document_not_in_kingdee(self):
        """Refreshing a local adjustment reports it instead of failing in View."""
        adjust = self._adjustment()
        client_model = type(self.env["sn.wsd.kingdee.client"])
        with patch.object(client_model, "bill_query", return_value={"Result": []}):
            adjust.action_kingdee_pull()
        self.assertEqual(adjust.kingdee_sync_state, "error")
        self.assertIn("has not been saved to Kingdee yet", adjust.kingdee_sync_message)

    def test_kingdee_hints_follow_the_error_message(self):
        """Code 4/8 hints explain the actual situation, not the wrong cause."""
        client = type(self.env["sn.wsd.kingdee.client"])
        self.assertTrue(client.msg_code_hint("4", "请选择价目表"))
        self.assertTrue(client.msg_code_hint("8", "传递的编码值不存在"))
        self.assertNotEqual(
            client.msg_code_hint("4", "请选择价目表"),
            client.msg_code_hint("4", "a different failure"))
        self.assertNotEqual(
            client.msg_code_hint("8", "传递的编码值不存在"),
            client.msg_code_hint("8", "FName"))
        self.assertTrue(client.msg_code_hint("8", "FName"))

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def test_price_list_push_saves_then_audits(self):
        """A list is saved, then submitted and audited: a draft prices nothing."""
        calls = []
        patches = self._stub_client(calls)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
            self.price_list.action_kingdee_save()
        self.assertEqual([call[0] for call in calls],
                         ["save", "Submit", "Audit"])
        self.assertEqual(calls[0][1], LIST_FORM_ID)
        self.assertEqual(self.price_list.kingdee_sync_state, "audited")

    def test_adjustment_push_drives_the_four_steps(self):
        """Save, Submit, Audit, then the operation the account calls Effectitve."""
        adjust = self._adjustment()
        calls = []
        patches = self._stub_client(calls)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
            adjust.action_kingdee_push()
        self.assertEqual([call[0] for call in calls],
                         ["save", "Submit", "Audit", "Effectitve"])
        self.assertEqual(calls[0][1], ADJUST_FORM_ID)
        self.assertEqual(calls[3][2], [adjust.name])
        self.assertEqual(adjust.kingdee_sync_state, "audited")
        self.assertTrue(adjust.is_effective)

    def test_failed_push_is_flagged_and_does_not_raise(self):
        """A refusal of the account leaves the document usable and marked."""
        adjust = self._adjustment()
        calls = []
        patches = self._stub_client(calls, save_error=ValueError("account refused"))
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
            adjust.action_kingdee_push()
        self.assertEqual(adjust.kingdee_sync_state, "error")
        self.assertIn("account refused", adjust.kingdee_sync_message)

    # ------------------------------------------------------------------
    # Applying a price
    # ------------------------------------------------------------------
    def test_picking_a_vendor_price_fills_the_line(self):
        """One pick carries the list, the material, the unit and the price before."""
        line = self.env["sn.purchase.price.adjust.line"].new({
            "price_entry_id": self.price_list.line_ids.id})
        line._onchange_price_entry()
        self.assertEqual(line.price_list_id, self.price_list)
        self.assertEqual(line.product_tmpl_id, self.product)
        self.assertEqual(line.product_uom_id, self.uom)
        self.assertAlmostEqual(line.before_price, 10.0)
        self.assertAlmostEqual(line.before_tax_price, 8.849558)
        self.assertAlmostEqual(line.after_price, 10.0)
        self.assertEqual(line.date_start, fields.Date.context_today(line))
        self.assertEqual(line.date_end, fields.Date.to_date("2100-01-01"))

    def test_the_two_prices_follow_each_other(self):
        """Typing one price fills the other at the rate of the line."""
        line = self.env["sn.purchase.price.adjust.line"].new({
            "price_entry_id": self.price_list.line_ids.id})
        line._onchange_price_entry()
        line.after_price = 113.0
        line._onchange_after_price()
        self.assertAlmostEqual(line.after_tax_price, 100.0)
        line.after_tax_price = 200.0
        line._onchange_after_tax_price()
        self.assertAlmostEqual(line.after_price, 226.0)
        line.after_tax_rate = 0.0
        line.after_price = 50.0
        line._onchange_after_tax_rate()
        self.assertAlmostEqual(line.after_tax_price, 50.0)

    def test_added_price_opens_a_version_and_closes_the_previous(self):
        adjust = self._adjustment(adjust_type="A", after_price=15.0,
                                  date_start="2027-01-01")
        adjust.line_ids._apply()
        versions = self.price_list.line_ids.sorted("date_start")
        self.assertEqual(len(versions), 2)
        self.assertAlmostEqual(versions[0].price, 10.0)
        self.assertEqual(versions[0].date_end, fields.Date.to_date("2027-01-01"))
        self.assertAlmostEqual(versions[1].price, 15.0)
        self.assertEqual(versions[1].date_start, fields.Date.to_date("2027-01-01"))

    def test_modified_price_rewrites_the_version_in_force(self):
        adjust = self._adjustment(adjust_type="B", after_price=12.0,
                                  date_start="2026-01-01")
        adjust.line_ids._apply()
        self.assertEqual(len(self.price_list.line_ids), 1)
        self.assertAlmostEqual(self.price_list.line_ids.price, 12.0)

    def test_deleted_price_ends_the_version_without_removing_it(self):
        adjust = self._adjustment(adjust_type="D", after_price=0.0,
                                  date_start="2026-06-01")
        adjust.line_ids._apply()
        self.assertEqual(len(self.price_list.line_ids), 1)
        self.assertEqual(self.price_list.line_ids.date_end,
                         fields.Date.to_date("2026-06-01"))

    def test_applied_price_is_what_a_purchase_order_reads(self):
        """The price of the date the order asks for, through the standard flow."""
        variant = self.product.product_variant_id
        self.assertAlmostEqual(
            variant._select_seller(partner_id=self.supplier, quantity=1.0,
                                   date=fields.Date.to_date("2026-07-01")).price,
            10.0)
        self._adjustment(adjust_type="A", after_price=15.0,
                         date_start="2027-01-01").line_ids._apply()
        self.assertAlmostEqual(
            variant._select_seller(partner_id=self.supplier, quantity=1.0,
                                   date=fields.Date.to_date("2027-07-01")).price,
            15.0)

    def test_an_effective_adjustment_cannot_be_deleted(self):
        adjust = self._adjustment()
        adjust.line_ids._apply()
        adjust.write({"state": "effective"})
        with self.assertRaises(Exception):
            adjust.unlink()

    def test_deleting_a_price_list_leaves_the_account_alone(self):
        """A list read from the account is a mirror: removing it must not touch it."""
        price_list = self.price_list.copy({"name": "ZZ Test Copy", "kingdee_number": "ZZ-TEST-MIRROR"})
        calls = []
        client_model = type(self.env["sn.wsd.kingdee.client"])

        def fake_bill_action(*args, **kwargs):
            calls.append(args)

        def fake_bill_numbers(*args, **kwargs):
            calls.append(args)
            return ["ZZ-TEST-MIRROR"]

        with patch.object(client_model, "bill_action", side_effect=fake_bill_action), \
                patch.object(client_model, "bill_numbers", side_effect=fake_bill_numbers), \
                patch.object(client_model, "is_enabled", return_value=True):
            price_list.unlink()
        self.assertFalse(calls, "the account must not be called: %s" % calls)
        self.assertFalse(self.env["sn.purchase.price.list"].search(
            [("kingdee_number", "=", "ZZ-TEST-MIRROR")]))

    # ------------------------------------------------------------------
    # Import
    # ------------------------------------------------------------------
    def _account_rows(self):
        header = {
            "FNumber": "ZZ-TEST-PL",
            "FName": "ZZ Test Price List",
            "FSupplierID.FNumber": "ZZ-TEST-001",
            "FCurrencyID.FNumber": "PRE001",
            "FPriceType": "2",
            "FPriceObject": "A",
            "FIsIncludedTax": "true",
            "FIsPriceExcludeTax": "true",
            "FDefPriceListId": "false",
            "FDescription": "",
            "FDocumentStatus": "C",
            "FForbidStatus": "A",
        }
        rows = []
        for start, end, price, tax in (
                ("2023-05-22T00:00:00", "2023-12-06T00:00:00", "148.5", "167.805"),
                ("2023-12-06T00:00:00", "2100-01-01T00:00:00", "129.2", "145.996")):
            row = dict(header)
            row.update({
                "FMaterialId.FNumber": "ZZ-TEST-MAT",
                "FMaterialId.FName": "ZZ Test Material",
                "FUnitID.FNumber": "001",
                "FPrice": price,
                "FTaxPrice": tax,
                "FTaxRate": "13.0",
                "FUpPrice": "0.0",
                "FDownPrice": "0.0",
                "FFROMQTY": "0.0",
                "FToQty": "0.0",
                "FEntryEffectiveDate": start,
                "FEntryExpiryDate": end,
                "FDisableStatus": "B",
                "FNote": "",
                "FPriceCoefficient": "1.0",
            })
            rows.append(row)
        return rows

    def test_import_creates_the_list_and_its_dated_versions(self):
        model = self.env["sn.purchase.price.list"]
        self.assertEqual(model._kingdee_import_price_list("ZZ-TEST-PL",
                                                          self._account_rows()),
                         "created")
        imported = model.search([("kingdee_number", "=", "ZZ-TEST-PL")], limit=1)
        self.assertEqual(imported.partner_id, self.supplier)
        self.assertEqual(imported.kingdee_sync_state, "audited")
        self.assertEqual(len(imported.line_ids), 2)
        self.assertEqual(
            imported.line_ids.mapped("date_start"),
            [fields.Date.to_date("2023-05-22"),
             fields.Date.to_date("2023-12-06")])

    def test_import_adopts_a_price_entered_by_hand(self):
        """A hand made price of the same key is linked and updated, not doubled."""
        manual = self.env["product.supplierinfo"].create({
            "partner_id": self.supplier.id,
            "product_tmpl_id": self.product.id,
            "product_uom_id": self.uom.id,
            "min_qty": 0.0,
            "price": 99.0,
        })
        # A legacy row, entered before the lists were synchronized.
        manual.write({"sn_price_list_id": False})
        self.env["sn.purchase.price.list"]._kingdee_import_price_list(
            "ZZ-TEST-PL", self._account_rows())
        imported = self.env["sn.purchase.price.list"].search(
            [("kingdee_number", "=", "ZZ-TEST-PL")], limit=1)
        self.assertIn(manual, imported.line_ids)
        self.assertAlmostEqual(manual.price, 167.805)
        self.assertEqual(len(imported.line_ids), 2)

    def test_import_is_idempotent(self):
        """A second run updates the entries instead of duplicating them."""
        model = self.env["sn.purchase.price.list"]
        model._kingdee_import_price_list("ZZ-TEST-PL", self._account_rows())
        self.assertEqual(model._kingdee_import_price_list("ZZ-TEST-PL",
                                                          self._account_rows()),
                         "updated")
        imported = model.search([("kingdee_number", "=", "ZZ-TEST-PL")], limit=1)
        self.assertEqual(len(imported.line_ids), 2)

    def test_import_links_an_archived_supplier(self):
        """A supplier archived here still gets its price lists imported."""
        self.supplier.active = False
        self.env["sn.purchase.price.list"]._kingdee_import_price_list(
            "ZZ-TEST-PL", self._account_rows())
        imported = self.env["sn.purchase.price.list"].search(
            [("kingdee_number", "=", "ZZ-TEST-PL")], limit=1)
        self.assertEqual(imported.partner_id, self.supplier)

    def test_import_refuses_a_supplier_the_catalogue_does_not_hold(self):
        rows = self._account_rows()
        for row in rows:
            row["FSupplierID.FNumber"] = "ZZ-NOT-IN-ODOO"
        with self.assertRaises(Exception):
            self.env["sn.purchase.price.list"]._kingdee_import_price_list(
                "ZZ-TEST-PL", rows)
