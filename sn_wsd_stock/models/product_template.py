from odoo import _, api, fields, models
from odoo.exceptions import UserError


class ProductTemplate(models.Model):
    """Material level quality hold.

    A material disabled for quality reasons cannot be purchased nor used until
    the hold is released; the batches already in stock keep their own hold
    state, so disabling a material does not rewrite their history.
    """

    _inherit = 'product.template'

    x_reel_material_override = fields.Selection(
        selection=[
            ('follow', 'Follow Category'),
            ('force', 'Force Reel Material'),
            ('exclude', 'Exclude from Reel Material'),
        ],
        string='Reel Material Mode',
        default='follow',
        required=True,
        tracking=True,
        help='Default follows the Reel Material flag of the product category '
             '(children included). Force Reel Material or Exclude from Reel '
             'Material overrides the category for this specific material.',
    )
    x_reel_material_effective = fields.Boolean(
        string='Effective Reel Material',
        compute='_compute_x_reel_material_effective',
        help='Computed result combining the category Reel Material flag and '
             'the material override. Whole-reel issue and return quantities '
             'apply only to lot-tracked products.',
    )

    sn_hold_state = fields.Selection(
        selection=[
            ('none', 'Normal'),
            ('disabled', 'Disabled'),
        ],
        string='Quality Hold',
        default='none',
        readonly=True,
        copy=False,
        index=True,
        tracking=True,
    )
    sn_hold_reason = fields.Text(
        string='Hold Reason', readonly=True, copy=False,
    )
    sn_hold_id = fields.Many2one(
        comodel_name='sn.wsd.stock.hold',
        string='Hold Document',
        readonly=True,
        copy=False,
        index=True,
    )
    sn_hold_date = fields.Datetime(
        string='Hold Date', readonly=True, copy=False,
    )

    @api.depends('x_reel_material_override', 'categ_id')
    def _compute_x_reel_material_effective(self):
        reel_category_ids = self.env[
            'product.category']._reel_material_category_ids()
        for template in self:
            mode = template.x_reel_material_override or 'follow'
            if mode == 'exclude':
                template.x_reel_material_effective = False
            elif mode == 'force':
                template.x_reel_material_effective = True
            else:
                template.x_reel_material_effective = bool(
                    reel_category_ids and template.categ_id.id in reel_category_ids)

    def _sn_check_usable(self):
        for template in self:
            if template.sn_hold_state != 'disabled':
                continue
            raise UserError(_(
                'Material %(product)s is disabled for quality reasons and '
                'cannot be used. Hold %(hold)s: %(reason)s',
                product=template.display_name,
                hold=template.sn_hold_id.name or '',
                reason=template.sn_hold_reason or '',
            ))

    def action_sn_open_hold(self):
        """Open a quality hold form prefilled with this material."""
        self.ensure_one()
        if self.sn_hold_state == 'disabled':
            raise UserError(_('This material is already disabled.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Quality Hold'),
            'res_model': 'sn.wsd.stock.hold',
            'view_mode': 'form',
            'target': 'current',
            'context': {
                'default_target_type': 'product',
                'default_hold_type': 'disabled',
                'default_product_id': self.product_variant_id.id,
            },
        }

    def action_sn_release_hold(self):
        holds = self.mapped('sn_hold_id').filtered(
            lambda hold: hold.state == 'active'
        )
        if not holds:
            raise UserError(_('The selected materials are not held.'))
        return holds.action_release()
