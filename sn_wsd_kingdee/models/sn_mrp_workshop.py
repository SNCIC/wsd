# -*- coding: utf-8 -*-
"""Kingdee mappings of the workshops.

A workshop line-side store is delivered from the main warehouse; the over-issued
quantity of a reel material is booked in Kingdee as a direct transfer into the
virtual warehouse of the workshop (``BD_STOCK``, e.g. ``03.04 SMT workshop``) and
against the workshop department (``BD_Department``, e.g. ``ZN0305``). Both values
are account data and are configured on the workshop.
"""

from odoo import fields, models


class SnMrpWorkshop(models.Model):
    _inherit = "sn.mrp.workshop"

    kingdee_stock_number = fields.Char(
        string="Kingdee Workshop Stock",
        help="BD_STOCK number the over-issued material is transferred to, e.g. "
             "03.04 for the SMT virtual workshop warehouse. Empty falls back to "
             "the Kingdee number of the destination location of the transfer.",
    )
    kingdee_department_number = fields.Char(
        string="Kingdee Workshop Department",
        help="BD_Department number written as the receiving department (FINDEPTID) "
             "of the surplus direct transfer, e.g. ZN0305. Empty falls back to the "
             "Kingdee workshop number of the manufactured product.",
    )
