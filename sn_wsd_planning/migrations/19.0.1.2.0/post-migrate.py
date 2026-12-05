from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Turn the released quantity into a stored figure.

    The computed figure summed every line of every linked document, so a
    purchase order shared by several plan orders reported its whole quantity on
    each of them. The released quantity is now kept on the plan order.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    for plan in env['sn.mrp.plan'].search([]):
        if plan.state == 'released':
            plan.released_qty = plan.confirm_qty
        elif plan.state == 'partial':
            qty = 0.0
            for line in plan.purchase_request_ids.line_ids:
                if line.product_id == plan.product_id:
                    qty += line.product_qty
            for line in plan.purchase_order_ids.order_line:
                if line.product_id == plan.product_id:
                    qty += line.product_qty
            qty += sum(plan.production_ids.mapped('product_qty'))
            for line in plan.intercompany_order_ids.order_line:
                if line.product_id == plan.product_id:
                    qty += line.product_uom_qty
            plan.released_qty = min(qty, plan.confirm_qty)
