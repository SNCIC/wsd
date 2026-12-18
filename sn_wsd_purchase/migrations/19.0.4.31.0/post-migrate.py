from odoo import SUPERUSER_ID, api

BATCH_SIZE = 500


def migrate(cr, version):
    """Recompute the quantities that now follow the final storage.

    The received quantity of a purchase order line and of its purchase request
    lines now counts the goods finally stored in the warehouse stock location
    instead of the goods received at the input location, net of the returns
    leaving the stock location. The stored values are recomputed here, batch
    by batch, so the existing documents agree with the new rule.
    """
    if not version:
        return
    base_env = api.Environment(cr, SUPERUSER_ID, {})
    env = base_env(
        context=dict(base_env.context, sn_skip_qty_received_tracking=True))
    lines = env['purchase.order.line']
    offset = 0
    while True:
        batch = lines.search([], offset=offset, limit=BATCH_SIZE)
        if not batch:
            break
        batch.invalidate_recordset(['qty_received'])
        batch._compute_qty_received()
        batch._compute_qty_invoiced()
        env.flush_all()
        offset += BATCH_SIZE
    request_lines = env['purchase.request.line']
    offset = 0
    while True:
        batch = request_lines.search([], offset=offset, limit=BATCH_SIZE)
        if not batch:
            break
        batch.invalidate_recordset([
            'qty_done',
            'qty_in_progress',
            'receipt_status',
            'purchase_state',
            'qty_to_buy',
            'pending_qty_to_receive',
        ])
        batch._compute_qty()
        batch._compute_qty_to_buy()
        batch._compute_receipt_status()
        batch._compute_purchase_state()
        env.flush_all()
        offset += BATCH_SIZE
