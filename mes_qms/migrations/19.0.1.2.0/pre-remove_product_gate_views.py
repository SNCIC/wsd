import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# The product and the product category levels of the FG quality gate are gone
# from the model, so their inherited views must go too. Odoo never removes a
# data record the files no longer mention, and dropping the external identifier
# alone leaves the view itself in place: it keeps asking for a field the model
# does not have, which invalidates the product form of every existing database.
# The records are matched by model and name so the cleanup also reaches the
# copies whose external identifier is already gone.
RETIRED_VIEWS = (
    ('product.template', 'product.template.form.inherit.mes.qms'),
    ('product.category', 'product.category.form.inherit.mes.qms'),
)


def migrate(cr, version):
    """Remove the retired product / category FG quality gate views."""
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
