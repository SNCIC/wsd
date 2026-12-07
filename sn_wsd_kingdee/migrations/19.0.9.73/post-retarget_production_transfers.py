import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# Operation type field of the warehouse the retired MES requisitions were read
# on, and what replaces it: the material issue of the current flow is the pick
# components picking, so its mapping row reads pbm_type_id; the over-pick and
# the return have no operation type of their own any more and are recognized on
# the sequence code of the type, which is why their row names no field at all.
REPLACED_FIELDS = {
    "picking_type_issue_id": "pbm_type_id",
    "picking_type_over_pick_id": "",
    "picking_type_return_id": "",
}


def migrate(cr, version):
    """Point the production transfer mappings at the current operation types.

    The rows are loaded with ``noupdate``: the implementation team edits them
    on the account, so the data file cannot rewrite them. The ones still naming
    a field the warehouse no longer has are migrated here.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    rows = env["sn.wsd.kingdee.bill.map"].with_context(active_test=False).search([
        ("model_name", "=", "stock.picking"),
        ("picking_type_field", "in", list(REPLACED_FIELDS)),
    ])
    if not rows:
        return
    for row in rows:
        row.picking_type_field = REPLACED_FIELDS[row.picking_type_field]
    _logger.info(
        "sn_wsd_kingdee: %s transfer mapping(s) moved to the current operation types",
        len(rows))
