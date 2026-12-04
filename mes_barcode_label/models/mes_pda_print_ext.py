# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, models


class MrpProduction(models.Model):
    _inherit = 'mrp.production'
    _description = 'MRP Production PDA Label Print Bridge'

    def action_open_pda_label_print(self):
        """Open the PDA Quick Print screen pre-filled for MO completion labels.

        The finished product, the producing lot and the MO quantity feed the
        标签数量 / barcode inputs of the standalone screen so the operator can
        directly one-tap Bluetooth print or edit the qty for a partial
        reel/box label.
        """
        self.ensure_one()
        lot = self.lot_producing_ids[:1]
        return {
            'type': 'ir.actions.client',
            'name': _('Print Label'),
            'tag': 'mes_barcode_label.pda_print_screen',
            'params': {
                'mode': 'mo',
                'scene': 'traveler',
                'mo_id': self.id,
                'product_id': self.product_id.id,
                'product_code': self.product_id.default_code or '',
                'product_name': self.product_id.name or '',
                'material_specification': self.product_id.material_specification or '',
                'lot_id': lot.id or False,
                'barcode': lot.name or self.name,
                'qty': self.qty_producing or self.product_qty,
            },
        }


class MesWorkReport(models.Model):
    _inherit = 'mes.work.report'
    _description = 'MES Work Report PDA Label Print Bridge'

    def action_open_pda_label_print(self):
        """Open the PDA Quick Print screen pre-filled from this work report.

        Completion flow labels carry the reported good quantity of the
        reported MO, its finished lot and the MO product.
        """
        self.ensure_one()
        mo = self.mo_id
        lot = self.lot_id or mo.lot_producing_ids[:1]
        return {
            'type': 'ir.actions.client',
            'name': _('Print Label'),
            'tag': 'mes_barcode_label.pda_print_screen',
            'params': {
                'mode': 'mo',
                'scene': 'traveler',
                'mo_id': mo.id,
                'product_id': mo.product_id.id,
                'product_code': mo.product_id.default_code or '',
                'product_name': mo.product_id.name or '',
                'material_specification': mo.product_id.material_specification or '',
                'lot_id': lot.id or False,
                'barcode': lot.name or mo.name,
                'qty': self.qty_good,
                'origin': 'work_report',
            },
        }


class StockPicking(models.Model):
    _inherit = 'stock.picking'
    _description = 'Stock Picking PDA Label Print Bridge'

    def _get_pda_label_print_line(self):
        """First move line carrying a lot, else the first move, for pre-fill."""
        self.ensure_one()
        for line in self.move_line_ids:
            if line.lot_id:
                return line
        return self.move_line_ids[:1] or self.move_ids[:1]

    def action_open_pda_label_print(self):
        """Open the PDA Quick Print screen pre-filled for this transfer.

        The first line with a lot (or the first move) provides the product,
        lot and quantity; the operator can still switch item on the screen.
        """
        self.ensure_one()
        line = self._get_pda_label_print_line()
        if not line:
            return {
                'type': 'ir.actions.client',
                'name': _('Print Label'),
                'tag': 'mes_barcode_label.pda_print_screen',
                'params': {'mode': 'material', 'scene': 'lot'},
            }
        lot = getattr(line, 'lot_id', False)
        qty = getattr(line, 'quantity', False) or getattr(line, 'product_uom_qty', 0.0)
        product = line.product_id
        return {
            'type': 'ir.actions.client',
            'name': _('Print Label'),
            'tag': 'mes_barcode_label.pda_print_screen',
            'params': {
                'mode': 'material',
                'scene': 'lot',
                'product_id': product.id,
                'product_code': product.default_code or '',
                'product_name': product.name or '',
                'material_specification': product.material_specification or '',
                'lot_id': lot.id if lot else False,
                'barcode': lot.name if lot else (product.default_code or ''),
                'qty': qty,
                'origin': 'picking',
            },
        }
