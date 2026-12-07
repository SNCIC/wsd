# -*- coding: utf-8 -*-
"""The operation type that manufactures the materials of a workshop.

The account states the production workshop of a material (``BD_MATERIAL``, the
production tab, ``FWorkShopId``: a ``BD_Department`` such as ``ZN0305``). The MES
needs that workshop on the bill of materials: the operation type of a bill is
what a manufacturing order built on it runs with, and which location its
components are taken from.

The workshop is mapped **here**, on the operation type, because an operation type
manufactures for one workshop: it carries the account workshop numbers it serves,
and a company names the one used by a workshop that has no type of its own. Two
companies are two accounts with their own departments and their own operation
types, so every lookup is scoped to the company of the product.
"""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class StockPickingType(models.Model):
    _inherit = "stock.picking.type"

    kingdee_workshop_numbers = fields.Char(
        string="Kingdee Workshops",
        copy=False,
        help="Production workshops of the account this operation type manufactures "
             "for, as the BD_Department numbers a material carries on FWorkShopId, "
             "separated by commas (e.g. ZN0305,ZN0306).",
    )
    kingdee_workshop_default = fields.Boolean(
        string="Default for a Kingdee Workshop",
        copy=False,
        help="Operation type of a material whose workshop is not listed on another "
             "operation type of the company.",
    )

    @api.constrains("kingdee_workshop_default", "company_id")
    def _check_kingdee_workshop_default(self):
        for picking_type in self.filtered("kingdee_workshop_default"):
            other = self.search([
                ("id", "!=", picking_type.id),
                ("company_id", "=", picking_type.company_id.id),
                ("kingdee_workshop_default", "=", True),
            ], limit=1)
            if other:
                raise ValidationError(_(
                    "%(name)s already is the default operation type of the Kingdee "
                    "workshops of %(company)s.",
                    name=other.display_name,
                    company=other.company_id.display_name))

    @api.model
    def _kingdee_workshop_numbers(self, picking_type):
        """Workshop numbers an operation type serves, as a set."""
        return {
            number.strip() for number in (picking_type.kingdee_workshop_numbers or "")
            .replace(";", ",").split(",")
            if number.strip()}

    @api.model
    def _kingdee_for_workshop(self, workshop_number, company=None):
        """Operation type manufacturing for that workshop, empty when none is mapped.

        A workshop listed on an operation type of the company wins; otherwise the
        company's default type is used, which is what "everything else" means. A
        product without a workshop has no operation type to derive: the bills keep
        the one they already carry.
        """
        number = (workshop_number or "").strip()
        company = company or self.env.company
        if not number:
            return self.browse()
        candidates = self.sudo().search(
            [("company_id", "=", company.id)], order="id")
        for picking_type in candidates:
            if number in self._kingdee_workshop_numbers(picking_type):
                return picking_type
        return candidates.filtered("kingdee_workshop_default")[:1]
