# -*- coding: utf-8 -*-
"""Kingdee <-> MES core integration: install and ENG_Route mapping.

The module must install and run on the lean MES core alone: the legacy
``sn_wsd_mrp`` / ``sn_wsd_piece_rate`` stack (``sn.wsd.process.route``,
``sn.wsd.piece.rate``, ...) is neither a dependency nor an expectation. The
route of the account is mirrored onto ``mes.route``: its operation lines become
``mes.route.node`` chained by ``mes.route.edge``, the piece unit price is
written directly on ``piece_unit_price`` and the material binding lands on
``mes.route.product_ids``. The material default route mirrors the account's
``BD_MATERIAL.FDefaultRouting`` (not the route's ``FMATERIALID``).
"""

import ast
import os

from odoo.tests import TransactionCase, tagged

from odoo.modules.module import get_module_path


@tagged("post_install", "-at_install")
class TestKingdeeMesCore(TransactionCase):

    # ------------------------------------------------------------------
    # Decoupling from the legacy wsd stack
    # ------------------------------------------------------------------
    def _manifest(self):
        path = os.path.join(get_module_path("sn_wsd_kingdee"), "__manifest__.py")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        for node in tree.body:
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Dict):
                return ast.literal_eval(node.value)
        return {}

    def test_module_decoupled_from_legacy_wsd(self):
        """The module carries the MES core and nothing of the old wsd MES."""
        depends = self._manifest().get("depends", [])
        self.assertIn("mes_core", depends)
        self.assertNotIn("sn_wsd_mrp", depends)
        self.assertNotIn("sn_wsd_piece_rate", depends)
        # The legacy models the old integration wrote to are not installed with
        # it: this database only carries the lean MES core.
        for legacy in (
                "sn.wsd.process.route",
                "sn.wsd.process.route.drawing",
                "sn.wsd.process.route.version",
                "sn.wsd.piece.rate",
                "sn.wsd.mes.order",
                "sn.wsd.operation"):
            self.assertNotIn(legacy, self.env)
        # The models the integration now targets, with the sync state of the
        # shared mixin on them.
        for model_name in ("mes.route", "mes.operation.template"):
            self.assertIn(model_name, self.env)
            self.assertIn("kingdee_sync_state", self.env[model_name]._fields)
        self.assertIn("mes.route.node", self.env)
        self.assertIn("piece_unit_price", self.env["mes.route.node"]._fields)
        self.assertTrue(hasattr(self.env["mes.route.node"],
                                "_kingdee_import_piece_rates"))
        self.assertIn("mes_default_route_id", self.env["product.product"]._fields)

    def test_console_dispatch_targets_mes_core(self):
        """The console dispatches the route objects onto the MES core models."""
        from odoo.addons.sn_wsd_kingdee.models.kingdee_sync_target import SYNC_METHODS
        self.assertEqual(
            SYNC_METHODS[("in", "ENG_Route", "mes.route")],
            "_kingdee_import_routes")
        self.assertEqual(
            SYNC_METHODS[("out", "ENG_Route", "mes.route")],
            "_kingdee_push_routes")
        self.assertEqual(
            SYNC_METHODS[("in", "ENG_Route", "mes.route.node")],
            "_kingdee_import_piece_rates")
        for key in SYNC_METHODS:
            # The module's own models share the prefix of the retired wsd stack
            # (``sn.wsd.kingdee.settle.type``, ``sn.wsd.kingdee.pay.condition``):
            # what this test guards is that no **legacy** wsd or mrp model is used.
            if key[2].startswith("sn.wsd.kingdee."):
                continue
            self.assertNotIn("sn.wsd.", key[2])
            self.assertNotIn("sn.mrp.", key[2])
        # The methods are really exposed by the models they name.
        for (direction, form_id, model_name), method in SYNC_METHODS.items():
            self.assertTrue(hasattr(self.env[model_name], method),
                            "%s exposes %s" % (model_name, method))

    # ------------------------------------------------------------------
    # Route control code (FOptCtrlCodeId) configuration
    # ------------------------------------------------------------------
    def test_route_control_code_setting(self):
        """The pushed route line control code is configurable and defaults to
        OCC000003 (Inspection Exempt + Report + Rework)."""
        from odoo.addons.sn_wsd_kingdee.models.kingdee_client import (
            ACCOUNT_SETTINGS, DEFAULTS, ROUTE_OPT_CTRL_CODE_SELECTION)
        self.assertEqual(DEFAULTS["route_opt_ctrl_code"], "OCC000003")
        self.assertEqual(ACCOUNT_SETTINGS["route_opt_ctrl_code"],
                         "default_route_opt_ctrl_code")
        self.assertEqual(
            [code for code, _label in ROUTE_OPT_CTRL_CODE_SELECTION],
            ["OCC000001", "OCC000002", "OCC000003"])
        account_fields = self.env["sn.wsd.kingdee.account"]._fields
        self.assertIn("default_route_opt_ctrl_code", account_fields)
        self.assertIn("kingdee_route_opt_ctrl_code",
                      self.env["res.config.settings"]._fields)
        self.assertIn("kingdee_opt_ctrl_code",
                      self.env["mes.route.node"]._fields)

        class FakeClient:
            def __init__(self, explicit, default):
                self.explicit = explicit
                self.default = default

            def get_configured_setting(self, key):
                return self.explicit

            def get_setting(self, key):
                return self.default

        Route = self.env["mes.route"]
        # New line: OCC000003 when neither the account nor Settings overrides it.
        self.assertEqual(
            Route._kingdee_expected_control_code(
                FakeClient("", "OCC000003"), ""),
            "OCC000003")
        # Existing Kingdee line: its code is kept while no explicit value is set.
        self.assertEqual(
            Route._kingdee_expected_control_code(
                FakeClient("", "OCC000003"), "OCC000001"),
            "OCC000001")
        # Explicit account/Settings value overrides existing lines too.
        self.assertEqual(
            Route._kingdee_expected_control_code(
                FakeClient("OCC000003", "OCC000002"), "OCC000001"),
            "OCC000003")

        class FakeNode:
            def __init__(self, code):
                self.kingdee_opt_ctrl_code = code

        # A code set on the operation node wins over account/Settings and the
        # code Kingdee currently holds.
        self.assertEqual(
            Route._kingdee_expected_control_code(
                FakeClient("OCC000003", "OCC000003"),
                "OCC000002", FakeNode("OCC000001")),
            "OCC000001")
        self.assertEqual(
            Route._kingdee_expected_control_code(
                FakeClient("OCC000003", "OCC000003"),
                "OCC000002", FakeNode("account")),
            "OCC000003")
        # The inbound route line parser reads the control code of the account.
        lines = Route._kingdee_route_lines(self._rows(
            {"FOptCtrlCodeId.FNumber": "OCC000003"},
            {"FOperNumber": "20", "FProcessId.FNumber": "PRC000002",
             "FProcessId.FName": "Reflow", "F_GYGX_Price": "0.08",
             "FOptCtrlCodeId.FNumber": "OCC000001"},
        ))
        self.assertEqual([line["control_code"] for line in lines],
                         ["OCC000003", "OCC000001"])

    # ------------------------------------------------------------------
    # ENG_Route -> mes.route mapping
    # ------------------------------------------------------------------
    def _header(self, **overrides):
        header = {
            "FNumber": "RT000001",
            "FName": "SMT Route",
            "FMATERIALID.FNumber": "DWG-KD-001",
            "FProcessType": "M",
            "FDocumentStatus": "C",
            "FForbidStatus": "A",
            "FID": "100001",
        }
        header.update(overrides)
        return header

    def _rows(self, *lines):
        return [dict(
            {"FNumber": "RT000001", "FSeqType": "M", "FSeqNumber": "0",
             "FOperNumber": "10", "FProcessId.FNumber": "PRC000001",
             "FProcessId.FName": "Solder Paste", "FOperDescription": "",
             "F_GYGX_Price": "0.12"},
            **line) for line in lines]

    def _mirror(self, header, rows, product):
        """Run the mapping part of the route import: rows to a mirrored route."""
        Route = self.env["mes.route"]
        lines = Route._kingdee_route_lines(rows)
        operations = Route._kingdee_route_operations(lines, {"operations": 0},
                                                     dry_run=False)
        route, created = Route._kingdee_route_write(
            header, lines, operations, product, self.env.company, dry_run=False)
        Route._kingdee_route_bind(route, product, {"errors": []},
                                  header["FNumber"])
        return route, created

    def _nodes(self, route):
        return route.node_ids.sorted(key=lambda node: (node.sequence, node.id))

    def test_eng_route_maps_to_mes_route(self):
        product = self.env["product.product"].create({
            "name": "Kingdee Mirror Product",
            "default_code": "DWG-KD-001",
        })
        # The material declares RT000001 as its default route in the account.
        product.product_tmpl_id.with_context(sn_kingdee_syncing=True).write({
            "kingdee_default_route_number": "RT000001",
        })
        rows = self._rows(
            {},
            {"FOperNumber": "20", "FProcessId.FNumber": "PRC000002",
             "FProcessId.FName": "Reflow", "F_GYGX_Price": "0.08"},
            # Not the main sequence: the MES runs the linear flow only.
            {"FSeqType": "A", "FOperNumber": "30",
             "FProcessId.FNumber": "PRC000003", "F_GYGX_Price": "9.99"},
        )
        Route = self.env["mes.route"]
        lines = Route._kingdee_route_lines(rows)
        self.assertEqual([line["code"] for line in lines],
                         ["PRC000001", "PRC000002"])
        self.assertEqual([line["price"] for line in lines], [0.12, 0.08])

        # The operations the account numbers are mirrored as templates, created
        # with the account number as their code.
        summary = {"operations": 0}
        operations = Route._kingdee_route_operations(lines, summary, dry_run=False)
        self.assertEqual(summary["operations"], 2)
        self.assertEqual([operation.kingdee_number for operation in operations],
                         ["PRC000001", "PRC000002"])

        # An audited account route becomes an active mirror.
        route, created = self._mirror(self._header(), rows, product)
        self.assertTrue(created)
        self.assertEqual(route.code, "RT000001")
        self.assertEqual(route.state, "active")
        self.assertEqual(route.kingdee_sync_state, "audited")
        nodes = self._nodes(route)
        self.assertEqual(nodes.mapped("template_id.code"),
                         ["PRC000001", "PRC000002"])
        # The piece unit price of the account line, written on the node.
        self.assertEqual([node.piece_unit_price for node in nodes], [0.12, 0.08])
        # The linear main sequence, as pass edges.
        self.assertEqual(len(route.edge_ids), 1)
        self.assertEqual(route.edge_ids[0].condition_type, "pass")
        self.assertEqual(route.edge_ids[0].from_node_id, nodes[0])
        self.assertEqual(route.edge_ids[0].to_node_id, nodes[1])
        # The material binding of the MES core.
        self.assertEqual(route.product_ids, product)
        self.assertEqual(product.mes_default_route_id, route)

        # A second run with a new price updates the nodes in place: no second
        # route, no second version.
        rows = self._rows(
            {"F_GYGX_Price": "0.15"},
            {"FOperNumber": "20", "FProcessId.FNumber": "PRC000002",
             "FProcessId.FName": "Reflow", "F_GYGX_Price": "0.08"},
        )
        route2, created2 = self._mirror(self._header(), rows, product)
        self.assertFalse(created2)
        self.assertEqual(route2, route)
        self.assertEqual([node.piece_unit_price for node in self._nodes(route)],
                         [0.15, 0.08])

        # A structural change never edits a live route: a new version is
        # published, activated, and the product follows it.
        rows = self._rows(
            {},
            {"FOperNumber": "20", "FProcessId.FNumber": "PRC000002",
             "FProcessId.FName": "Reflow", "F_GYGX_Price": "0.08"},
            {"FOperNumber": "30", "FProcessId.FNumber": "PRC000004",
             "FProcessId.FName": "AOI", "F_GYGX_Price": "0.05"},
        )
        route3, created3 = self._mirror(self._header(), rows, product)
        self.assertFalse(created3)
        self.assertNotEqual(route3, route)
        self.assertEqual(route3.code, route.code)
        self.assertEqual(route3.state, "active")
        self.assertEqual(len(route3.node_ids), 3)
        self.assertEqual(
            [node.piece_unit_price for node in self._nodes(route3)],
            [0.12, 0.08, 0.05])
        self.assertEqual(route.state, "obsolete")
        self.assertEqual(product.mes_default_route_id, route3)
        self.assertIn(product, route3.product_ids)

    def test_material_default_route_follows_kingdee_material(self):
        """The material default route comes from FDefaultRouting, not FMATERIALID."""
        Route = self.env["mes.route"]
        route = Route.create({
            "name": "Kingdee Default Route",
            "code": "RT-DEF-001",
            "state": "active",
            "company_id": self.env.company.id,
        })
        product = self.env["product.product"].create({
            "name": "Kingdee Mirror Product",
            "default_code": "DWG-KD-001",
        })
        # A route with this material only makes the product applicable; it does
        # not become its default route.
        other_product = self.env["product.product"].create({
            "name": "Kingdee Other Material",
            "default_code": "DWG-KD-002",
        })
        rows = self._rows(
            {},
            {"FOperNumber": "20", "FProcessId.FNumber": "PRC000002",
             "FProcessId.FName": "Reflow", "F_GYGX_Price": "0.08"},
        )
        mirror_route, _created = self._mirror(
            self._header(FNumber="RT-DEF-002",
                         **{"FMATERIALID.FNumber": "DWG-KD-002"}),
            rows, other_product)
        self.assertIn(other_product, mirror_route.product_ids)
        self.assertFalse(other_product.mes_default_route_id)

        Material = self.env["product.template"].with_context(sn_kingdee_syncing=True)
        row = {
            "FNumber": "DWG-KD-001",
            "FName": "Kingdee Mirror Product",
            "FDocumentStatus": "C",
            "FForbidStatus": "A",
            "FDefaultRouting.FNumber": "RT-DEF-001",
        }
        outcome = Material._kingdee_import_row(
            row, update_existing=True, create_missing=False,
        )
        self.assertEqual(outcome, "updated")
        self.assertEqual(product.mes_default_route_id, route)
        self.assertEqual(
            product.product_tmpl_id.kingdee_default_route_number, "RT-DEF-001")

        # Creating a new material from the account resolves the same way.
        created = Material._kingdee_import_row(
            dict(row, FNumber="DWG-KD-NEW", FName="Kingdee New Material"),
            update_existing=False, create_missing=True,
        )
        self.assertEqual(created, "created")
        new_product = Material.search([
            ("default_code", "=", "DWG-KD-NEW"),
        ], limit=1)
        self.assertTrue(new_product)
        self.assertEqual(new_product.mes_default_route_id, route)
        self.assertEqual(new_product.kingdee_default_route_number, "RT-DEF-001")

        # The View answer resolves through MaterialProduce.DefaultRouting.Number.
        flat = Material._kingdee_data_from_view({
            "Number": "DWG-KD-001",
            "Name": "Kingdee Mirror Product",
            "DocumentStatus": "C",
            "ForbidStatus": "A",
            "MaterialProduce": [{"DefaultRouting": {"Number": "RT-DEF-001"}}],
        }, form_id="BD_MATERIAL")
        self.assertEqual(flat.get("FDefaultRouting.FNumber"), "RT-DEF-001")

        # Clearing the field in the account clears the Odoo default too.
        Material._kingdee_import_row(
            dict(row, **{"FDefaultRouting.FNumber": ""}),
            update_existing=True, create_missing=False,
        )
        self.assertFalse(product.mes_default_route_id)
        self.assertFalse(product.product_tmpl_id.kingdee_default_route_number)

        # A route number not mirrored here is kept for traceability and does not
        # leave an unrelated default route behind.
        Material._kingdee_import_row(
            dict(row, **{"FDefaultRouting.FNumber": "RT-NOT-MIRRORED"}),
            update_existing=True, create_missing=False,
        )
        self.assertFalse(product.mes_default_route_id)
        self.assertEqual(
            product.product_tmpl_id.kingdee_default_route_number,
            "RT-NOT-MIRRORED")

    def test_eng_route_price_node_matching(self):
        """The price import finds the node of a route operation, suffix included."""
        Node = self.env["mes.route.node"]
        Route = self.env["mes.route"]
        product = self.env["product.product"].create({
            "name": "Kingdee Mirror Product",
            "default_code": "DWG-KD-001",
        })
        rows = self._rows(
            {},
            {"FOperNumber": "20", "FProcessId.FNumber": "PRC000001",
             "F_GYGX_Price": "0.30"},
        )
        lines = Route._kingdee_route_lines(rows)
        # A repeated operation: the account runs it twice, so the second node
        # gets a suffixed code (PRC000001-2).
        summary = {"operations": 0}
        operations = Route._kingdee_route_operations(lines, summary, dry_run=False)
        self.assertEqual(summary["operations"], 1)
        self.assertEqual([operation.code for operation in operations],
                         ["PRC000001", "PRC000001"])
        route, _created = self._mirror(self._header(), rows, product)
        nodes = self._nodes(route)
        self.assertEqual(nodes.mapped("code"), ["PRC000001", "PRC000001-2"])
        # The node of an operation is found on the template the import linked.
        self.assertEqual(Node._kingdee_price_node(route, "PRC000001"), nodes[0])
        self.assertFalse(Node._kingdee_price_node(route, "PRC000999"))

    def test_material_columns_survive_unbind(self):
        """The route keeps its drawing number after the binding is deleted
        from the product: the console columns and the search fall back on
        the persisted record."""
        product = self.env["product.product"].create({
            "name": "Kingdee Mirror Product",
            "default_code": "DWG-KD-009",
        })
        rows = self._rows(
            {},
            {"FOperNumber": "20", "FProcessId.FNumber": "PRC000002",
             "FProcessId.FName": "Reflow", "F_GYGX_Price": "0.08"},
        )
        route, _created = self._mirror(self._header(), rows, product)
        self.assertEqual(route.kingdee_material_code, "DWG-KD-009")

        # The route is deleted from the product: the record is stamped, kept,
        # and still feeds the material columns and the search.
        product.write({"mes_route_ids": [(3, route.id)],
                       "mes_default_route_id": False})
        self.assertNotIn(product, route.product_ids)
        self.assertEqual(len(route.product_record_ids), 1)
        self.assertTrue(route.product_record_ids.unbound_on)
        self.assertEqual(route.kingdee_material_code, "DWG-KD-009")
        self.assertEqual(
            self.env["mes.route"].search(
                [("kingdee_material_code", "=", "DWG-KD-009")]), route)

    def test_stock_in_bin_follows_warehouse(self):
        """The Save row writes FStockLocId after FStockId."""
        picking = self.env["stock.picking"]
        row = picking._kingdee_location_after_warehouse({
            "FEntryID": 129697,
            "FStockLocId": {"FSTOCKLOCID__FF100012": {"FNumber": "A000"}},
            "FStockId": {"FNumber": "02.01"},
        })
        keys = list(row)
        self.assertGreater(keys.index("FStockLocId"), keys.index("FStockId"))

    def test_narrow_save_keeps_mapping_interaction_options(self):
        """Creator/approver backfill Save keeps the mapping interaction flags."""
        options = self.env["sale.order"]._kingdee_merge_narrow_save_options(
            {"InterationFlags": "SAL_CHECKPRICESOURCEFB;SAL_DOWNPRICECHECK",
             "IgnoreInterationFlag": "true"},
            ["FApproverId"],
        )
        self.assertEqual(options["InterationFlags"],
                         "SAL_CHECKPRICESOURCEFB;SAL_DOWNPRICECHECK")
        self.assertEqual(options["IgnoreInterationFlag"], "true")
        self.assertFalse(options["IsDeleteEntry"])
        self.assertEqual(options["NeedUpDateFields"], ["FApproverId"])
