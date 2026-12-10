from odoo import SUPERUSER_ID, _, api, models
from odoo.fields import Domain


class StockWarehouseOrderpoint(models.Model):
    _inherit = 'stock.warehouse.orderpoint'

    def action_replenish(self, force_to_max=False):
        """Keep the rule of an open request while the native action unlinks.

        The action removes the rules created by the report once they are
        covered, which would detach the request line and release the shortage.
        The context flag lets ``unlink`` keep those rules.
        """
        return super(StockWarehouseOrderpoint, self.with_context(
            sn_keep_requested_orderpoints=True)).action_replenish(
                force_to_max=force_to_max)

    def unlink(self):
        if self.env.context.get('sn_keep_requested_orderpoints'):
            lines = self.env['purchase.request.line'].search([
                ('orderpoint_id', 'in', self.ids),
                ('request_id.state', 'in',
                 ('draft', 'to_approve', 'approved', 'in_progress')),
                ('purchase_state', '=', False),
            ])
            self -= lines.orderpoint_id
        return super().unlink()

    @api.autovacuum
    def _unlink_processed_orderpoints(self):
        """Keep the rules that still carry an open request line.

        The replenishment report creates its rules as superuser and removes
        them once they are processed. The request line keeps the rule to count
        the ordered quantity: deleting the rule releases the shortage and
        offers the same quantity again.
        """
        domain = Domain([
            ('create_uid', '=', SUPERUSER_ID),
            ('trigger', '=', 'manual'),
        ])
        if self.ids:
            domain &= Domain('id', 'in', self.ids)
        manual_orderpoints = self.env['stock.warehouse.orderpoint'].with_context(
            active_test=False).search(domain)
        orderpoints_to_remove = manual_orderpoints.filtered(
            lambda orderpoint: orderpoint.qty_to_order <= 0.0)
        lines = self.env['purchase.request.line'].search([
            ('orderpoint_id', 'in', orderpoints_to_remove.ids),
            ('request_id.state', 'in',
             ('draft', 'to_approve', 'approved', 'in_progress')),
            ('purchase_state', '=', False),
        ])
        orderpoints_to_remove -= lines.orderpoint_id
        orderpoints_to_remove.unlink()
        return orderpoints_to_remove

    def _quantity_in_progress(self):
        """Do not count the request lines that will never be purchased.

        The module counts every open request line as incoming quantity. A line
        that is cancelled, or business closed by the purchase flow, does not
        cover the shortage anymore: keeping it in the count hides the quantity
        from the replenishment report.
        """
        res = super()._quantity_in_progress()
        lines = self.env['purchase.request.line'].search([
            ('orderpoint_id', 'in', self.ids),
            ('request_id.state', 'in',
             ('draft', 'to_approve', 'approved', 'in_progress')),
            ('purchase_state', '=', False),
            '|',
            ('cancelled', '=', True),
            ('sn_business_closed', '=', True),
        ])
        for line in lines:
            if line.orderpoint_id.id not in res or not line.product_uom_id:
                continue
            res[line.orderpoint_id.id] -= line.product_uom_id._compute_quantity(
                line.product_qty, line.orderpoint_id.product_uom, round=False)
        return res

    def _get_replenishment_order_notification(self):
        """Link the notification of the report to the generated request."""
        self.ensure_one()
        domain = [('orderpoint_id', '=', self.id)]
        if self.env.context.get('written_after'):
            domain.append(('write_date', '>=', self.env.context['written_after']))
        line = self.env['purchase.request.line'].sudo().search(
            domain, order='id desc', limit=1)
        if not line:
            return super()._get_replenishment_order_notification()
        request = line.request_id
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('The following replenishment request has been generated'),
                'message': '%s',
                'links': [{
                    'label': request.display_name,
                    'url': f'/odoo/action-purchase_request.purchase_request_form_action/{request.id}',
                }],
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
