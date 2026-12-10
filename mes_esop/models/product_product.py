# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models


class ProductProduct(models.Model):
    _inherit = 'product.product'

    mes_esop_count = fields.Integer(
        string='Active ESOP Count',
        compute='_compute_mes_esop_count',
    )

    def _compute_mes_esop_count(self):
        esop_model = self.env['mes.esop']
        for prod in self:
            prod.mes_esop_count = esop_model.search_count([
                ('state', '=', 'active'),
                '|',
                ('product_id', '=', prod.id),
                '&',
                ('product_tmpl_id', '=', prod.product_tmpl_id.id),
                ('product_id', '=', False),
            ])

    def action_view_mes_esops(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Product ESOPs'),
            'res_model': 'mes.esop',
            'view_mode': 'list,form',
            'domain': [
                '|',
                ('product_id', '=', self.id),
                '&',
                ('product_tmpl_id', '=', self.product_tmpl_id.id),
                ('product_id', '=', False),
            ],
            'context': {
                'default_product_tmpl_id': self.product_tmpl_id.id,
                'default_product_id': self.id,
            },
        }


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    mes_esop_count = fields.Integer(
        string='Active ESOP Count',
        compute='_compute_mes_esop_count',
    )

    def _compute_mes_esop_count(self):
        esop_model = self.env['mes.esop']
        for tmpl in self:
            tmpl.mes_esop_count = esop_model.search_count([
                ('product_tmpl_id', '=', tmpl.id),
                ('state', '=', 'active'),
            ])

    def action_view_mes_esops(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Product ESOPs'),
            'res_model': 'mes.esop',
            'view_mode': 'list,form',
            'domain': [('product_tmpl_id', '=', self.id)],
            'context': {'default_product_tmpl_id': self.id},
        }
