from odoo import api, models


class StockPutawayRule(models.Model):
    """Target location of the putaway rules, for the operation detail reports.

    A putaway rule does not move anything by itself: the core putaway
    (``stock.location._get_putaway_strategy``) applies it when a move line is
    assigned, and the move itself keeps the arrival location as destination.
    The reception reports therefore cannot print the storage location of the
    goods from the move, and this helper reads it from the rules instead.
    """

    _inherit = 'stock.putaway.rule'

    @api.model
    def _sn_get_putaway_targets(self, products, location):
        """Return, per product, the location its putaway rules store it to.

        Only the rules of that exact arrival location are read, as the core
        putaway does when it assigns the move lines. The most specific rule
        wins: a rule on the product before a rule on its category, a rule on
        the category itself before a rule on a parent category, and rules of a
        same level keep their priority sequence. Package specific rules are
        skipped: a report line carries no package, so they never apply there.

        :param products: products of the report lines
        :param location: location the goods arrive in
        :return: dict of ``product id -> stock.location`` recordset
        """
        products = products.exists()
        if not location or not products:
            return {}
        domain = [('location_in_id', '=', location.id)]
        if location.company_id:
            domain.append(
                ('company_id', 'in', [location.company_id.id, False]))
        rules = self.search(domain).filtered(
            lambda rule: not rule.package_type_ids)
        targets = {}
        for product in products:
            categories = product.categ_id
            parent = categories.parent_id
            while parent:
                # A rule on a parent category covers the products of its
                # children, as in the core putaway strategy.
                categories |= parent
                parent = parent.parent_id
            best = rules.filtered(
                lambda rule: (not rule.product_id
                              or rule.product_id == product)
                and (not rule.category_id
                     or rule.category_id in categories)
            ).sorted(lambda rule: (
                bool(rule.product_id),
                bool(rule.category_id == product.categ_id),
                bool(rule.category_id),
            ), reverse=True)[:1]
            if best:
                targets[product.id] = best.location_out_id
        return targets
