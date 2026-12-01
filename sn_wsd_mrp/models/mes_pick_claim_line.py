from odoo import _, api, fields, models


class SnWsdMesPickClaimLine(models.Model):
    """线边划归明细（line-side-material-claim）。

    领料单上的一类明细：把本车间线边**空闲量**（未被任何制令单占用的量）
    划归给发起领料的制令单。它不产生库存移动——料本来就在线边，只是
    「算谁用」变了；过账时按批次精确占用（建 MO 组件预留行）。

    与领入行（stock.move）并排展示、一起过账；划归明细不是 stock.move，
    因此不进库存流水、不进领料标签、不进金蝶推送。
    """

    _name = 'sn.wsd.mes.pick.claim.line'
    _description = 'MES Picking Line-side Claim Line'
    _order = 'picking_id, id'

    picking_id = fields.Many2one(
        'stock.picking', string='Picking', required=True,
        ondelete='cascade', index=True,
    )
    mes_order_id = fields.Many2one(
        'sn.wsd.mes.order', string='MES Order', required=True,
        ondelete='cascade', index=True, check_company=True,
    )
    product_id = fields.Many2one(
        'product.product', string='Component', required=True,
        check_company=True,
    )
    product_uom_id = fields.Many2one(
        'uom.uom', string='Unit of Measure', required=True,
    )
    lot_id = fields.Many2one(
        'stock.lot', string='Material SN', check_company=True,
        help='Batch the quantity is claimed from, empty for non-tracked '
             'components.',
    )
    quantity = fields.Float(
        string='Claimed Quantity', required=True, digits='Product Unit',
        help='Quantity taken from unassigned line-side stock. It does not '
             'move any stock: it only assigns it to the MES order.',
    )
    location_id = fields.Many2one(
        'stock.location', string='Line-side Location', required=True,
        help='Line-side location the quantity is claimed from.',
    )
    company_id = fields.Many2one(
        'res.company', string='Company', required=True,
        default=lambda self: self.env.company, index=True,
    )

    @api.depends('product_id', 'lot_id', 'quantity')
    def _compute_display_name(self):
        for line in self:
            parts = [line.product_id.display_name or '']
            if line.lot_id:
                parts.append('[%s]' % line.lot_id.name)
            parts.append('%g' % line.quantity)
            line.display_name = ' '.join(p for p in parts if p)

    def _mes_claim_reserve(self):
        """把划归量记到所属制令单名下（占用），料不动。

        记名方式与既有 MO 级预留一致：在 MO 组件需求壳上建未过账
        move line（picked=False），原生会把该批次量占进 quant.reserved_quantity，
        他单因此看不到这部分量。
        """
        for line in self:
            if line.quantity <= 0.0001:
                continue
            line.mes_order_id._mes_reserve_line_side(
                line.product_id, line.lot_id, line.quantity, line.location_id)
