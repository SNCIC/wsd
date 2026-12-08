import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# The product and the product category levels of the FG quality gate are gone
# from the model, so their inherited views must go too. Odoo never removes a
# data record the files no longer mention: left in place, each leftover view
# still asks for a field the model does not have, which fails the validation of
# the product form (and of every view that inherits it) on an existing
# database.
RETIRED_XMLIDS = (
    'product_template_view_form_qms',
    'product_category_view_form_qms',
)


def migrate(cr, version):
    """Remove the retired product / category FG quality gate views."""
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    for xmlid in RETIRED_XMLIDS:
        data = env['ir.model.data'].search([
            ('module', '=', 'mes_qms'),
            ('name', '=', xmlid),
            ('model', '=', 'ir.ui.view'),
        ])
        if not data:
            continue
        # Removing the external identifier removes the record it points at.
        data.unlink()
        _logger.info("mes_qms: retired view removed: %s", xmlid)
