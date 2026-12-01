from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    """Replenish the shortage instead of the whole demand.

    Every product of the catalogue carries the MTO route and its rules supplied
    "trigger another rule", which ignores the stock on hand by definition: a
    confirmed sale order procured its whole bill of materials and left hundreds
    of manufacturing orders for products that were in stock. The rules move to
    "take from stock, if unavailable, trigger another rule", and the workshop
    store rules are derived again with the same supply method.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['stock.rule'].sn_apply_stock_first_mto()
    env['sn.mrp.workshop'].search([])._ensure_line_side_replenishment()
