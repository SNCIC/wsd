from odoo import _, api, fields, models
from odoo.exceptions import UserError


class ProductCategory(models.Model):
    """Reel material categories of the issue material labels.

    Electronic reel materials move whole reels on issues and returns; the
    other materials move the exact demand quantity. The category flag is
    read on the category tree (the descendants of a flagged category
    included), keeping the warehouse documents free of per-product
    switches.
    """

    _inherit = 'product.category'

    x_is_reel_material = fields.Boolean(
        string='Reel Material',
        help='Electronic reel materials: products under this category '
             '(children included) are issued and returned as whole reels '
             '(the current lot balance at the source location) instead of '
             'the exact demand quantity.',
    )

    @api.model
    def _reel_material_category_ids(self):
        """Ids of every category flagged as a reel material category, the
        flagged categories and their descendants included."""
        marked = self.search([('x_is_reel_material', '=', True)])
        if not marked:
            return set()
        return set(self.search([('id', 'child_of', marked.ids)]).ids)


class ProductProduct(models.Model):
    """Expose the quality hold actions on the variant form as well.

    The product form is shared by the template and its variants: the buttons on
    it are called on ``product.product`` when the record opened is a variant,
    and the delegation that gives the variant the template fields does not
    proxy the template methods.
    """

    _inherit = 'product.product'

    def _is_reel_material(self):
        """True for electronic reel materials: the product belongs to a
        category (or one of its descendants) flagged as a reel material
        category. Only these move whole reels on material issues and
        returns; every other material moves the exact demand quantity."""
        self.ensure_one()
        reel_category_ids = self.env[
            'product.category']._reel_material_category_ids()
        return bool(reel_category_ids) and self.categ_id.id in reel_category_ids

    def action_sn_open_hold(self):
        """Open a quality hold form prefilled with this variant."""
        self.ensure_one()
        if self.product_tmpl_id.sn_hold_state == 'disabled':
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
                'default_product_id': self.id,
            },
        }

    def action_sn_release_hold(self):
        """Release the active hold of the material of this variant."""
        self.ensure_one()
        return self.product_tmpl_id.action_sn_release_hold()
