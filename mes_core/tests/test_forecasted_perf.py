# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""Reproduce the slow Forecasted report on a large manufacturing order.

Production scenario (measured 2026-12-11): MO with 58 component lines in a
``pbm_sam`` + ``mts_else_mto`` warehouse, components lot-tracked, reserved
from the lineside (Pre-Production) location, with an upstream Pick
Components transfer. The Forecasted popup for such a component took ~58s
in production while a 2-component-line MO was instant.

This test builds the same shape locally and asserts the report answers in
a reasonable time, guarding the batched ``_prepare_report_line`` fix.
"""
import time

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestForecastedPerf(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref('stock.group_adv_location')
        cls.warehouse = cls.env['stock.warehouse'].search([], limit=1)
        cls.warehouse.manufacture_steps = 'pbm_sam'
        cls.mtso_rule = cls.env['stock.rule'].search([
            ('picking_type_id', '=', cls.warehouse.manu_type_id.id),
            ('location_src_id', '=', cls.warehouse.pbm_loc_id.id),
        ], limit=1)
        cls.mtso_rule.procure_method = 'mts_else_mto'

        cls.product = cls.env['product.product'].create({
            'name': 'Perf Product',
            'is_storable': True,
        })
        cls.comp_products = cls.env['product.product'].create([{
            'name': 'Comp %d' % i,
            'is_storable': True,
            'tracking': 'lot',
        } for i in range(60)])
        bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product.product_tmpl_id.id,
            'bom_line_ids': [(0, 0, {
                'product_id': p.id,
                'product_qty': 100,
            }) for p in cls.comp_products],
        })
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id,
            'bom_id': bom.id,
            'product_qty': 100,
            'date_start': fields.Datetime.now(),
        })
        cls.mo.action_confirm()
        # stock the components in the lineside location and reserve
        for p in cls.comp_products:
            self_quant = cls.env['stock.quant'].create({
                'product_id': p.id,
                'location_id': cls.mo.location_src_id.id,
                'quantity': 150,
            })
        cls.mo.action_assign()

    def test_forecast_report_on_large_mo(self):
        report = self.env['stock.forecasted_product_product']
        ctx = {
            'active_id': self.comp_products[0].id,
            'active_model': 'product.product',
            'warehouse_id': self.warehouse.id,
        }
        t0 = time.time()
        report.with_context(**ctx).get_report_values([self.comp_products[0].id])
        elapsed = time.time() - t0
        print('REPORT TIME:', round(elapsed, 2), 's')
        # guard: with the per-order caching fix, a 60-line MO must stay fast
        self.assertLess(elapsed, 5.0, 'Forecasted report is too slow')
