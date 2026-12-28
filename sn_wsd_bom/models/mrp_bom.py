from odoo import api, fields, models

from .bom_change_log import (
    log_bom_created,
    log_bom_deleted,
    log_bom_updated,
    prepare_bom_delete,
    prepare_bom_update,
)


class MrpBom(models.Model):
    _inherit = 'mrp.bom'

    # BOM type labels shown on the form, list and PLM lists: the standard labels
    # do not say what the type does in the account, so they name the behaviour.
    type = fields.Selection(selection_add=[
        ('phantom', 'Kit (Skip Level)'),
        ('subcontract', 'Subcontracting (Outsourced)'),
    ])

    change_log_ids = fields.One2many(
        'sn.bom.change.log',
        'bom_id',
        string='BOM Change Logs',
        readonly=True,
    )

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

    archive_state = fields.Selection(
        selection=[
            ('active', 'Active'),
            ('archived', 'Archived'),
        ],
        string='Archive Status',
        compute='_compute_archive_state',
        store=True,
        readonly=True,
        help='Whether the bill of materials is archived, shown as a column '
             'of the list so an archived bill can be told apart.',
    )

    @api.depends('active')
    def _compute_archive_state(self):
        for bom in self:
            bom.archive_state = 'active' if bom.active else 'archived'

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

    @api.model_create_multi
    def create(self, vals_list):
        boms = super().create(vals_list)
        log_bom_created(boms)
        return boms

    def write(self, vals):
        prepared = prepare_bom_update(self, vals)
        result = super().write(vals)
        log_bom_updated(self, prepared)
        return result

    def unlink(self):
        snapshots = prepare_bom_delete(self)
        env = self.env
        result = super(
            MrpBom, self.with_context(sn_bom_change_log_skip=True)).unlink()
        log_bom_deleted(env, snapshots)
        return result

    def copy(self, default=None):
        """Keep the waste by-product linked to the copied source component.

        The source component field is not copied by itself: the copied
        by-products start without a source, then take the matching line of the
        new bill. The records of the copied one2many keep the order of the
        originals, the same way the standard copy maps operations.
        """
        new_boms = super().copy(default)
        for old_bom, new_bom in zip(self, new_boms):
            line_mapping = {
                old_line.id: new_line.id
                for old_line, new_line in zip(
                    old_bom.bom_line_ids, new_bom.bom_line_ids)
            }
            for old_byproduct, new_byproduct in zip(
                    old_bom.byproduct_ids, new_bom.byproduct_ids):
                source = old_byproduct.source_bom_line_id
                new_byproduct.source_bom_line_id = (
                    line_mapping.get(source.id) if source else False)
        return new_boms
