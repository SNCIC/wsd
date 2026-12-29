# -*- coding: utf-8 -*-
"""Material defaults pushed to Kingdee: warehouse, bin, batch flag and workshop.

They live on the material (``BD_MATERIAL`` ``SubHeadEntity1``/``SubHeadEntity5``)
and Kingdee fills the documents from them. A new material must carry them; an
existing material sends back what it holds while its batch flag stays with the
account.
"""

from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestMaterialDefaults(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Client = type(cls.env["sn.wsd.kingdee.client"])
        cls.Product = type(cls.env["product.template"])

    def setUp(self):
        super().setUp()
        self._material_seq = 0

    def _create_material(self, **values):
        self._material_seq += 1
        code = values.pop("default_code", "ZZ-DEF-%03d" % self._material_seq)
        vals = {
            "name": "ZZ Default Material",
            "default_code": code,
        }
        vals.update(values)
        with patch.object(self.Product, "_kingdee_auto_push_enabled", return_value=False):
            product = self.env["product.template"].with_context(
                sn_kingdee_syncing=True).create(vals)
        return self.env["product.template"].browse(product.id)

    def _make_synced(self, product, state="audited", master_id="4242"):
        product.with_context(sn_kingdee_syncing=True).write({
            "kingdee_number": product.default_code,
            "kingdee_sync_state": state,
            "kingdee_master_id": master_id,
        })
        return product

    def _client_patches(self, warehouse=None, place_rows=None):
        warehouse = warehouse or {
            "Id": 326202,
            "Number": "02.01",
            "IsOpenLocation": True,
            "F_QNBG_Flex_Id": 106971,
        }
        place_rows = place_rows if place_rows is not None else [
            {"FID": 106971, "FF100012.FNumber": "A000"},
        ]

        def fake_view(client, form_id, **kwargs):
            return {"Result": {"ResponseStatus": {"IsSuccess": True},
                               "Result": warehouse}}

        def fake_get_response_data(client, payload):
            return payload["Result"]["Result"]

        def fake_iter(client, form_id, field_keys, **kwargs):
            return place_rows

        return [
            patch.object(self.Client, "get_default_org", return_value="100"),
            patch.object(self.Client, "get_setting", return_value=""),
            patch.object(self.Client, "get_unit_number", return_value="001"),
            patch.object(self.Client, "view", new=fake_view),
            patch.object(self.Client, "get_response_data", new=fake_get_response_data),
            patch.object(self.Client, "iter_bill_query", new=fake_iter),
        ]

    def _payload(self, product, **kwargs):
        from contextlib import ExitStack
        with ExitStack() as stack:
            for item in self._client_patches(**kwargs):
                stack.enter_context(item)
            return product._kingdee_payload(self.env["sn.wsd.kingdee.client"])

    def test_new_material_pushes_warehouse_bin_batch_and_workshop(self):
        workshop = self.env["sn.mrp.workshop"].create({
            "name": "ZZ Workshop",
            "code": "ZZMD",
            "company_id": self.env.company.id,
            "kingdee_department_number": "ZN0304",
        })
        product = self._create_material(
            tracking="lot",
            kingdee_stock_number="02.01",
            kingdee_workshop_number=False,
        )
        self.env["mrp.bom"].create({
            "product_tmpl_id": product.id,
            "x_workshop_id": workshop.id,
            "product_qty": 1.0,
        })
        payload = self._payload(product)
        stock = payload["SubHeadEntity1"]
        self.assertEqual(stock["FStockId"], {"FNumber": "02.01"})
        self.assertEqual(
            stock["FSTOCKPLACEID__FF100012"], {"FNumber": "A000"})
        self.assertIs(stock["FIsBatchManage"], True)
        self.assertEqual(
            payload["SubHeadEntity5"]["FWorkShopId"], {"FNumber": "ZN0304"})
        self.assertLess(
            list(stock).index("FStockId"),
            list(stock).index("FSTOCKPLACEID__FF100012"),
        )

    def test_new_material_without_tracking_does_not_enable_batches(self):
        # 20.0: untracked is tracking False (the 'none' value is gone).
        product = self._create_material(
            tracking=False, kingdee_stock_number="02.01")
        stock = self._payload(product)["SubHeadEntity1"]
        self.assertIs(stock["FIsBatchManage"], False)

    def test_new_material_in_a_warehouse_without_bins_has_no_bin(self):
        product = self._create_material(
            tracking="lot", kingdee_stock_number="03.02")
        warehouse = {
            "Id": 1, "Number": "03.02", "IsOpenLocation": False,
        }
        stock = self._payload(product, warehouse=warehouse)["SubHeadEntity1"]
        self.assertEqual(stock["FStockId"], {"FNumber": "03.02"})
        self.assertFalse(
            [key for key in stock if key.startswith("FSTOCKPLACEID__")])

    def test_warehouse_falls_back_to_placeholder_bin(self):
        product = self._create_material(
            tracking="lot", kingdee_stock_number="02.04")
        warehouse = {
            "Id": 1, "Number": "02.04", "IsOpenLocation": True,
            "StockFlexItem": [{
                "FlexId": {"Id": 100009},
                "StockFlexDetail": [{
                    "FlexEntryId": {"Number": "A4-2-1"}},
                    {"FlexEntryId": {"Number": "A000"}},
                ],
            }],
        }
        stock = self._payload(
            product, warehouse=warehouse, place_rows=[])["SubHeadEntity1"]
        self.assertEqual(
            stock["FSTOCKPLACEID__FF100009"], {"FNumber": "A000"})

    def test_new_material_requires_kingdee_warehouse(self):
        product = self._create_material(tracking="lot")
        with self.assertRaises(UserError):
            product._kingdee_check_ready()
        product.with_context(sn_kingdee_syncing=True).write({
            "kingdee_stock_number": "02.01",
        })
        product._kingdee_check_ready()

    def test_existing_material_keeps_the_batch_flag_of_the_account(self):
        product = self._create_material(
            tracking="lot", kingdee_stock_number="02.01")
        self._make_synced(product)
        product.with_context(sn_kingdee_syncing=True).write({
            "kingdee_stock_place_id": "106971",
            "kingdee_workshop_number": "ZN0304",
        })
        payload = self._payload(product)
        stock = payload["SubHeadEntity1"]
        self.assertEqual(stock["FStockId"], {"FNumber": "02.01"})
        self.assertEqual(
            stock["FSTOCKPLACEID__FF100012"], {"FNumber": "A000"})
        self.assertNotIn("FIsBatchManage", stock)
        self.assertEqual(
            payload["SubHeadEntity5"]["FWorkShopId"], {"FNumber": "ZN0304"})

    def test_existing_material_without_defaults_sends_none(self):
        product = self._create_material(tracking="lot")
        self._make_synced(product)
        with patch.object(self.Client, "get_default_org", return_value="100"), \
                patch.object(self.Client, "get_setting", return_value=""), \
                patch.object(self.Client, "get_unit_number", return_value="001"):
            payload = product._kingdee_payload(self.env["sn.wsd.kingdee.client"])
        stock = payload.get("SubHeadEntity1") or {}
        self.assertNotIn("FStockId", stock)
        self.assertFalse(
            [key for key in stock if key.startswith("FSTOCKPLACEID__")])
        self.assertNotIn("FIsBatchManage", stock)
        self.assertNotIn("FWorkShopId", payload.get("SubHeadEntity5") or {})

    def test_changing_the_warehouse_clears_the_bin(self):
        product = self._create_material(
            tracking="lot", kingdee_stock_number="02.01")
        product.with_context(sn_kingdee_syncing=True).write({
            "kingdee_stock_place_id": "106971",
        })
        product.with_context(sn_kingdee_syncing=True).write({
            "kingdee_stock_number": "02.03",
        })
        self.assertFalse(product.kingdee_stock_place_id)

    def test_import_reads_the_material_defaults(self):
        product = self._create_material()
        self._make_synced(product)
        product.with_context(sn_kingdee_syncing=True)._kingdee_import_row(
            {
                "FNumber": product.default_code,
                "FName": "ZZ Default Material",
                "FDocumentStatus": "C",
                "FForbidStatus": "A",
                "FStockId.FNumber": "02.04",
                "FStockId.FName": "板表零部件仓",
                "FStockPlaceId": 106974,
                "FIsBatchManage": True,
                "FWorkShopId.FNumber": "ZN0304",
                "FWorkShopId.FName": "生产部—智能仪表一车间",
            },
            update_existing=True, create_missing=False,
        )
        self.assertEqual(product.kingdee_stock_number, "02.04")
        self.assertEqual(product.kingdee_stock_name, "板表零部件仓")
        self.assertEqual(product.kingdee_stock_place_id, "106974")
        self.assertTrue(product.kingdee_batch_managed)
        self.assertEqual(product.kingdee_workshop_number, "ZN0304")
        self.assertEqual(product.kingdee_workshop_name, "生产部—智能仪表一车间")
