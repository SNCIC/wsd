# -*- coding: utf-8 -*-
"""Kingdee department link of a manufacturing workshop.

A process route of the account names the department it is booked under
(``FProDepartmentId``, 生产车间) and the MES keeps its own workshops. The account
number is the only stable link between the two — the names differ ("生产部—SMT车间"
against "SMT车间") — so it is stored here and filled on the workshop form.

The route import reads this field and never writes a workshop of its own: an
imported route lands on the workshop a human mapped, so a typo in the mapping
skips the route instead of inventing a second workshop.
"""

from odoo import fields, models


class SnMrpWorkshop(models.Model):
    _inherit = "sn.mrp.workshop"

    kingdee_department_number = fields.Char(
        string="Kingdee Department",
        copy=False,
        index=True,
        help="Number (FNumber) of the department the account books this workshop "
             "under, e.g. ZN0304. A process route is imported only when the "
             "production department it names is mapped to a workshop.",
    )
    kingdee_workcenter_number = fields.Char(
        string="Kingdee Work Center",
        copy=False,
        index=True,
        help="Number (FNumber) of the work center the account plans this workshop "
             "under, e.g. WC000003. A route line needs one: the account refuses a "
             "line of a normal production route without it.",
    )
