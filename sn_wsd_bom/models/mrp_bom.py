from odoo import fields, models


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
