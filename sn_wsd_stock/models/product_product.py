from odoo import _, api, fields, models
from odoo.exceptions import UserError


class ProductCategory(models.Model):
    """Reel material categories of the issue material labels.

    Electronic reel materials move whole reels on issues and returns; the
    other materials move the exact demand quantity. The category flag is
    read on the category tree (the descendants of a flagged category
    included), and a product-level override can force or exclude a specific
    material.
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

    def _reel_material_flags(self):
        """Return ``{product_id: bool}`` for the records of the recordset.

        The product override takes precedence over the category flag:
        ``exclude`` never moves whole reels and ``force`` always does, while
        ``follow`` falls back to the reel material category tree.
        """
        reel_category_ids = self.env[
            'product.category']._reel_material_category_ids()
        flags = {}
        for product in self:
            mode = product.product_tmpl_id.x_reel_material_override or 'follow'
            if mode == 'exclude':
                flags[product.id] = False
            elif mode == 'force':
                flags[product.id] = True
            else:
                flags[product.id] = bool(
                    reel_category_ids and product.categ_id.id in reel_category_ids)
        return flags

    def _is_reel_material(self):
        """True for electronic reel materials moving whole reels on issues
        and returns; every other material moves the exact demand quantity."""
        self.ensure_one()
        return self._reel_material_flags()[self.id]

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
