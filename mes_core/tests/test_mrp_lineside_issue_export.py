# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Lineside issue export of a manufacturing order (Excel).

Covers the row selection (which component lines belong to the lineside
issue) and the workbook content of the export: a mixed supply (part
warehouse picking, part lineside own stock) must appear with one row and
one quantity column per supply segment.
"""

import io

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.models.mrp_lineside_issue_export import (
    build_lineside_issue_xlsx,
    lineside_issue_filename,
)


def _read_xlsx(data):
    from openpyxl import load_workbook
    workbook = load_workbook(io.BytesIO(data))
    return workbook.active


@tagged('post_install', '-at_install')
class TestMrpLinesideIssueExport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # manufacture_steps (pbm_sam) is guarded by the advanced locations group
        cls.env.user.group_ids += cls.env.ref('stock.group_adv_location')
        cls.warehouse = cls.env['stock.warehouse'].search([], limit=1)
        cls.warehouse.manufacture_steps = 'pbm_sam'
        # "WH: Pre-Production -> Production": take from lineside stock first,
        # trigger the warehouse picking (Pick Components) for the gap.
        cls.mtso_rule = cls.env['stock.rule'].search([
            ('picking_type_id', '=', cls.warehouse.manu_type_id.id),
            ('location_src_id', '=', cls.warehouse.pbm_loc_id.id),
        ], limit=1)
        cls.mtso_rule.procure_method = 'mts_else_mto'

    def _make_mo(self, lineside_qty, demand=10.0):
        """One-component MO (1 pc per unit) with the given lineside stock."""
        idx = len(self.env['mrp.production'].search([])) + 1
        component = self.env['product.product'].create({
            'name': f'Lineside Component {idx}',
            'default_code': f'LS-{idx:04d}',
            'type': 'consu',
            'is_storable': True,
        })
        finished = self.env['product.product'].create({
            'name': f'Lineside Finished {idx}',
            'type': 'consu',
            'is_storable': True,
        })
        bom = self.env['mrp.bom'].create({
            'product_tmpl_id': finished.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [fields.Command.create({
                'product_id': component.id,
                'product_qty': 1.0,
            })],
        })
        quants = [{'product_id': component.id,
                   'location_id': self.warehouse.lot_stock_id.id,
                   'quantity': 1000.0}]
        if lineside_qty > 0:
            quants.append({'product_id': component.id,
                           'location_id': self.warehouse.pbm_loc_id.id,
                           'quantity': lineside_qty})
        self.env['stock.quant'].create(quants)
        mo = self.env['mrp.production'].create({
            'product_id': finished.id,
            'bom_id': bom.id,
            'product_qty': demand,
        'date_start': fields.Datetime.now(),
        })
        return mo, component

    def test_lineside_moves_selection(self):
        """Only components with a positive lineside share are exported."""
        mo, component = self._make_mo(lineside_qty=4.0)
        mo.action_confirm()
        mo.action_pick_components()
        self.assertEqual(mo._mes_lineside_issue_moves(), mo.move_raw_ids)

    def test_mixed_supply_row_is_exported(self):
        """Demand 500 / lineside 100 / warehouse 400: the line is exported."""
        mo, component = self._make_mo(lineside_qty=100.0, demand=500.0)
        mo.action_confirm()
        mo.action_pick_components()
        move = mo.move_raw_ids
        self.assertEqual(move.mes_supply_status, 'mixed')
        self.assertEqual(move.mes_lineside_qty, 100.0)
        self.assertEqual(move.mes_warehouse_supply_qty, 400.0)
        exported = mo._mes_lineside_issue_moves()
        self.assertEqual(exported, move, 'a mixed supply line must export')

    def test_pure_warehouse_line_is_not_exported(self):
        """An empty lineside leaves nothing to export."""
        mo, component = self._make_mo(lineside_qty=0.0)
        mo.action_confirm()
        mo.action_pick_components()
        self.assertFalse(mo._mes_lineside_issue_moves())
        with self.assertRaises(UserError):
            mo.action_export_lineside_issue()

    def test_action_returns_download_url(self):
        mo, component = self._make_mo(lineside_qty=15.0)
        mo.action_confirm()
        mo.action_pick_components()
        action = mo.action_export_lineside_issue()
        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertEqual(
            action['url'],
            '/mes_core/lineside_issue/%s/lineside_issue.xlsx' % mo.id)

    def test_workbook_content(self):
        """The workbook holds the MO, one row per lineside component, and the
        four quantity columns of the three-segment supply split."""
        mo, component = self._make_mo(lineside_qty=100.0, demand=500.0)
        mo.action_confirm()
        mo.action_pick_components()
        data = build_lineside_issue_xlsx(mo, self.env)
        sheet = _read_xlsx(data)
        header = [cell.value for cell in sheet[3]]
        # the three supply segments have their own column
        self.assertIn('Lineside Supply Qty', header)
        self.assertIn('Warehouse Supply Qty', header)
        self.assertIn('Demand', header)
        data_row = [cell.value for cell in sheet[4]]
        # 1-based columns in openpyxl: D=unit, F..I = the four quantities
        self.assertEqual(data_row[5], 500.0)   # demand
        self.assertEqual(data_row[6], 100.0)   # lineside
        self.assertEqual(data_row[7], 400.0)   # warehouse
        total_row = [cell.value for cell in sheet[5]]
        self.assertEqual(total_row[6], 100.0)
        self.assertEqual(lineside_issue_filename(mo),
                         'lineside_issue_%s.xlsx' % mo.name)
