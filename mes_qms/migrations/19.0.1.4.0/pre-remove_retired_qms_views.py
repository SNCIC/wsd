import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# The FG quality gate no longer has a product, a category, a company or a
# customer level, the package quality state is gone and FQC is triggered by the
# route node instead of a button on the manufacturing order. Odoo never removes
# a data record the files no longer mention, so every leftover view keeps asking
# for a field or a button the model does not have: the product, company and
# contact forms load invalid, and the manufacturing order form fails the
# validation of every other addon that inherits it. The records are matched by
# model and name so the cleanup also reaches the copies whose external
# identifier is already gone.
RETIRED_VIEWS = (
    ('product.template', 'product.template.form.inherit.mes.qms'),
    ('product.category', 'product.category.form.inherit.mes.qms'),
    ('res.company', 'res.company.form.inherit.mes.qms'),
    ('res.partner', 'res.partner.form.inherit.mes.qms'),
    ('mes.package', 'mes.package.form.inherit.mes.qms'),
    ('mes.package', 'mes.package.list.inherit.mes.qms'),
    ('mrp.production', 'mrp.production.form.inherit.mes.qms'),
)


def migrate(cr, version):
    """Remove the retired FG quality gate views of every removed level."""
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    for model_name, view_name in RETIRED_VIEWS:
        views = env['ir.ui.view'].with_context(active_test=False).search([
            ('model', '=', model_name),
            ('name', '=', view_name),
        ])
        if not views:
            continue
        views.unlink()
        _logger.info("mes_qms: retired view removed: %s (%s)", view_name, model_name)
