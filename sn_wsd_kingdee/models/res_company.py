# -*- coding: utf-8 -*-
"""Company switches of the purchase order change order workflow."""

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    sn_po_change_enabled = fields.Boolean(
        string="Purchase Order Change Orders",
        default=False,
        help="When enabled, the fields Kingdee lets change only through a change "
             "order can no longer be edited directly on a confirmed purchase order "
             "that exists in Kingdee: the buyer requests a change and makes it "
             "effective through a change order, which is synchronized to Kingdee "
             "as PUR_POXChange.",
    )
    sn_po_change_manual_effect = fields.Boolean(
        string="Make Purchase Order Changes Effective Manually",
        default=False,
        help="When enabled, an approved purchase order change waits in the Approved "
             "state until a purchase manager makes it effective. Off reproduces "
             "the account default: approval makes the change effective directly.",
    )
