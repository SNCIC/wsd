# -*- coding: utf-8 -*-
"""Synchronization of the material specification (BD_MATERIAL.FSpecification).

The MES maintains ``product.template.material_specification``; clearing or changing
it must reach an existing material in Kingdee, and an inbound refresh must not erase
a local change that is still waiting for its push.
"""

from contextlib import ExitStack
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestMaterialSpecificationSync(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Product = type(cls.env["product.template"])
        cls.Client = type(cls.env["sn.wsd.kingdee.client"])

    def setUp(self):
        super().setUp()
        self._material_seq = 0

    def _create_material(self, specification="OLD SPEC", **values):
        self._material_seq += 1
        code = values.pop("default_code", "ZZ-SPEC-%03d" % self._material_seq)
        vals = {
            "name": "ZZ Specification Material",
            "default_code": code,
            "material_specification": specification,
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

    def _payload(self, product):
        with patch.object(self.Client, "get_default_org", return_value="100"), \
                patch.object(self.Client, "get_setting", return_value=""), \
                patch.object(self.Client, "get_unit_number", return_value="001"):
            return product._kingdee_payload(self.env["sn.wsd.kingdee.client"])

    def _client_patches(self, calls):
        def fake_save(form_id, model, res_record=None, **options):
            calls.append(model)
            return {"Result": {"ResponseStatus": {"IsSuccess": True},
                               "Id": 4242, "Result": {"Id": 4242}}}

        return [
            patch.object(self.Client, "save", side_effect=fake_save),
            patch.object(self.Client, "is_enabled", return_value=True),
            patch.object(self.Client, "get_default_org", return_value="100"),
            patch.object(self.Client, "get_setting", return_value=""),
            patch.object(self.Client, "get_unit_number", return_value="001"),
        ]

    def test_payload_sends_the_current_specification(self):
        product = self._create_material(specification="NEW SPEC")
        self._make_synced(product)
        payload = self._payload(product)
        self.assertEqual(payload["FSpecification"], "NEW SPEC")
        product.with_context(sn_kingdee_syncing=True).write({
            "material_specification": False,
        })
        payload = self._payload(product)
        self.assertEqual(payload["FSpecification"], "")

    def test_payload_keeps_blank_for_a_material_not_synced_yet(self):
        product = self._create_material(specification=False)
        payload = self._payload(product)
        self.assertNotIn("FSpecification", payload)
        # A hand-entered number without a synchronized state is still a creation.
        product.with_context(sn_kingdee_syncing=True).write({
            "kingdee_number": product.default_code,
        })
        payload = self._payload(product)
        self.assertNotIn("FSpecification", payload)

    def test_changing_the_specification_marks_and_schedules_the_push(self):
        product = self._create_material(specification="OLD SPEC")
        self._make_synced(product)
        with patch.object(self.Client, "is_enabled", return_value=True), \
                patch.object(self.Product, "_kingdee_auto_push_enabled",
                             return_value=False), \
                patch.object(self.Product, "_kingdee_defer_save",
                             return_value=True) as defer:
            product.write({"material_specification": False})
        self.assertTrue(product.kingdee_specification_pending)
        self.assertEqual(product.kingdee_sync_state, "modified")
        self.assertIn("waiting to update Kingdee", product.kingdee_sync_message)
        defer.assert_called_once()
        self.assertFalse(defer.call_args.kwargs["require_auto_push"])

    def test_an_unchanged_specification_does_not_schedule_a_push(self):
        product = self._create_material(specification="OLD SPEC")
        self._make_synced(product)
        with patch.object(self.Client, "is_enabled", return_value=True), \
                patch.object(self.Product, "_kingdee_auto_push_enabled",
                             return_value=False), \
                patch.object(self.Product, "_kingdee_defer_save",
                             return_value=True) as defer:
            product.write({"material_specification": "OLD SPEC"})
        self.assertFalse(product.kingdee_specification_pending)
        self.assertEqual(product.kingdee_sync_state, "audited")
        self.assertFalse(defer.called)

    def test_variant_form_change_reaches_the_template(self):
        product = self._create_material(specification="OLD SPEC")
        self._make_synced(product)
        variant = product.product_variant_id
        with patch.object(self.Client, "is_enabled", return_value=True), \
                patch.object(self.Product, "_kingdee_auto_push_enabled",
                             return_value=False), \
                patch.object(self.Product, "_kingdee_defer_save",
                             return_value=True) as defer:
            variant.write({"material_specification": "NEW SPEC"})
        self.assertEqual(product.material_specification, "NEW SPEC")
        self.assertTrue(product.kingdee_specification_pending)
        self.assertEqual(product.kingdee_sync_state, "modified")
        self.assertTrue(defer.called)

    def test_save_clears_the_pending_specification(self):
        product = self._create_material(specification=False)
        self._make_synced(product)
        product.with_context(sn_kingdee_syncing=True).write({
            "kingdee_specification_pending": True,
            "kingdee_sync_state": "modified",
            "kingdee_sync_message": "Changed in Odoo: waiting to update Kingdee.",
        })
        calls = []
        with ExitStack() as stack:
            for item in self._client_patches(calls):
                stack.enter_context(item)
            product.action_kingdee_save()
        self.assertTrue(calls)
        self.assertEqual(calls[0]["FSpecification"], "")
        self.assertFalse(product.kingdee_specification_pending)
        self.assertEqual(product.kingdee_sync_state, "saved")

    def test_refresh_preserves_a_pending_specification(self):
        product = self._create_material(specification=False)
        self._make_synced(product)
        product.with_context(sn_kingdee_syncing=True).write({
            "kingdee_specification_pending": True,
            "kingdee_sync_state": "modified",
        })
        product.with_context(sn_kingdee_syncing=True)._kingdee_mark_done(
            "saved", "Refreshed from Kingdee.",
            number=product.default_code, name="ZZ Specification Material")
        product.with_context(sn_kingdee_syncing=True)._kingdee_apply_readback({
            "Number": product.default_code,
            "Name": "ZZ Specification Material",
            "DocumentStatus": "C",
            "Specification": "KINGDEE OLD",
            "FSpecification": "KINGDEE OLD",
        })
        self.assertFalse(product.material_specification)
        self.assertTrue(product.kingdee_specification_pending)
        self.assertEqual(product.kingdee_sync_state, "modified")
        self.assertIn("waiting to update Kingdee", product.kingdee_sync_message)

    def test_import_preserves_a_pending_specification(self):
        product = self._create_material(specification=False)
        self._make_synced(product)
        product.with_context(sn_kingdee_syncing=True).write({
            "kingdee_specification_pending": True,
            "kingdee_sync_state": "modified",
        })
        outcome = self.env["product.template"].with_context(
            sn_kingdee_syncing=True)._kingdee_import_row(
                {
                    "FNumber": product.default_code,
                    "FName": "ZZ Specification Material",
                    "FSpecification": "KINGDEE OLD",
                    "FDocumentStatus": "C",
                    "FForbidStatus": "A",
                },
                update_existing=True, create_missing=False,
            )
        self.assertEqual(outcome, "updated")
        self.assertFalse(product.material_specification)
        self.assertTrue(product.kingdee_specification_pending)
        self.assertEqual(product.kingdee_sync_state, "modified")
        self.assertIn("waiting to update Kingdee", product.kingdee_sync_message)

    def test_defer_save_can_skip_the_console_switch(self):
        product = self._create_material(specification=False)
        self._make_synced(product)
        product.with_context(sn_kingdee_syncing=True).write({
            "kingdee_specification_pending": True,
            "kingdee_sync_state": "modified",
        })
        before = len(self.env.cr.postcommit)
        with patch.object(self.Client, "is_enabled", return_value=True), \
                patch.object(self.Product, "_kingdee_auto_push_enabled",
                             return_value=False):
            self.assertFalse(product._kingdee_defer_save(force=False))
            self.assertTrue(product._kingdee_defer_save(
                force=False, require_auto_push=False))
        self.assertEqual(len(self.env.cr.postcommit), before + 1)
