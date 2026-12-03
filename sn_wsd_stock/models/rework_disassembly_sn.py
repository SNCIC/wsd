from odoo import _, models
from odoo.exceptions import UserError, ValidationError


class StockPickingDisassemblyMaterialSn(models.Model):
    """Mint standard 5-segment material SN lots for tracked components
    recovered through a rework disassembly return picking.

    与外购拆解（mrp_unbuild）及完工入库（finished_goods_sn）同构的 5 段码：
    ``料号$公司码$退料单号$数量$序号``，序号复用来料全局序列
    ``sn.wsd.material.serial``，批次段写入 ``arrival_batch_no`` 与
    ``supplier_batch_no``，``material_sn_base`` 与 ``source_picking_id``
    对齐标签打印与来源追溯。
    """

    _inherit = 'stock.picking'

    def _disassembly_mint_component_lot(self, move, qty):
        self.ensure_one()
        product = move.product_id
        product_code = (product.default_code or '').strip()
        if not product_code:
            raise ValidationError(_(
                'Product %(product)s must have an internal reference to '
                'generate its material SN.',
                product=product.display_name,
            ))
        sequence = self.env['ir.sequence'].next_by_code(
            'sn.wsd.material.serial'
        )
        if not sequence:
            raise UserError(_('The material serial sequence is not configured.'))
        company_code = (self.company_id.partner_id.ref or '').strip()
        batch_no = (self.name or '').strip()
        qty_segment = int(round(qty))
        name = '$'.join([
            product_code, company_code, batch_no, str(qty_segment), sequence,
        ])
        if self.env['stock.lot'].search_count([
            ('name', '=', name),
            ('product_id', '=', product.id),
            '|', ('company_id', '=', False),
            ('company_id', '=', self.company_id.id),
        ]):
            raise ValidationError(
                _('The material SN already exists: %s', name)
            )
        return self.env['stock.lot'].create({
            'name': name,
            'product_id': product.id,
            'company_id': self.company_id.id,
            'arrival_batch_no': batch_no,
            'supplier_batch_no': batch_no,
            'material_sn_base': name,
            'initial_quantity': qty,
            'source_picking_id': self.id,
        })

    def _disassembly_line_lot_vals(self, lot):
        vals = super()._disassembly_line_lot_vals(lot)
        if lot and lot.supplier_batch_no:
            vals['supplier_batch_no'] = lot.supplier_batch_no
        return vals
