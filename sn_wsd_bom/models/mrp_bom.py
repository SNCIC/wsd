from odoo import api, fields, models


class MrpBom(models.Model):
    _inherit = 'mrp.bom'

    # Workshop of the BOM, formerly provided by sn_wsd_mrp: the ERP import
    # writes it and the BOM detail list shows it on the component lines.
    x_workshop_id = fields.Many2one(
        'sn.mrp.workshop',
        string='Workshop',
        check_company=True,
        index=True,
        help='Workshop executing this BOM.',
    )
    remark = fields.Char(
        string='Remark',
        help='Free-text remark of the bill of materials.',
    )
    # Parent and child codes, the way the ERP bill of materials list reads:
    # the parent is the product the bill builds, the child codes are the
    # materials of its component lines in line order.
    parent_code = fields.Char(
        string='Parent Code',
        related='product_tmpl_id.default_code',
        store=True,
        readonly=True,
    )
    child_code = fields.Char(
        string='Child Code',
        compute='_compute_child_code',
        store=True,
        readonly=True,
        help='Material codes of the components of the bill, in line order.',
    )

    @api.depends('bom_line_ids', 'bom_line_ids.product_id.default_code',
                 'bom_line_ids.sequence')
    def _compute_child_code(self):
        for bom in self:
            lines = bom.bom_line_ids.sorted(
                lambda line: (line.sequence, line.id))
            bom.child_code = ', '.join(
                line.product_id.default_code
                for line in lines
                if line.product_id.default_code
            ) or False
