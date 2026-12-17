from odoo import SUPERUSER_ID, api

BATCH_SIZE = 500


def migrate(cr, version):
    """Recompute the stored purchase status of the request lines.

    A request line can be split over several purchase orders. Its purchase
    status used to become 'done' as soon as one linked order line was fully
    received, which blocked the remaining quantity from being purchased again
    (PR00049, line 114). The status now follows the completion of the request
    line itself, so the stored values are recomputed here, batch by batch.
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    lines = env['purchase.request.line']
    offset = 0
    while True:
        batch = lines.search([], offset=offset, limit=BATCH_SIZE)
        if not batch:
            break
        batch._compute_purchase_state()
        env.flush_all()
        offset += BATCH_SIZE
