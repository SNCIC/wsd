from odoo import SUPERUSER_ID, api

BATCH_SIZE = 500


def migrate(cr, version):
    """Repair allocations split by partial receipts and recompute request lines.

    Splitting a receipt move into a backorder created the allocation of the
    remaining quantity without its purchase order line. The request line then
    counted only the received part as ordered, and the received share was
    discounted a second time by the partial reception ratio.
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    allocations = env['purchase.request.allocation'].sudo().search([
        ('purchase_line_id', '=', False),
        ('stock_move_id', '!=', False),
        ('stock_move_id.purchase_line_id', '!=', False),
    ])
    for allocation in allocations:
        allocation.purchase_line_id = allocation.stock_move_id.purchase_line_id
    env.flush_all()
    request_lines = env['purchase.request.line'].sudo()
    offset = 0
    while True:
        batch = request_lines.search([], offset=offset, limit=BATCH_SIZE)
        if not batch:
            break
        batch.invalidate_recordset([
            'purchased_qty',
            'qty_done',
            'qty_in_progress',
            'pending_qty_to_receive',
            'approved_pending_qty',
            'purchase_state',
            'receipt_status',
            'qc_qty',
            'stocked_qty',
        ])
        batch._compute_purchased_qty()
        batch._compute_qty()
        batch._compute_qty_to_buy()
        batch._compute_approved_pending_qty()
        batch._compute_purchase_state()
        batch._compute_receipt_status()
        env.flush_all()
        offset += BATCH_SIZE
