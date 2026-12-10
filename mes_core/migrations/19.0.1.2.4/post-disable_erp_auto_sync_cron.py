import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# The auto ERP sync cron is declared with ``noupdate="1"``: the data file now
# says it is off, but an existing database keeps the value it already holds, so
# the switch would only reach a fresh install. The ERP posting is a manual
# finished-goods receipt now, so the cron is turned off here as well.
CRON_XMLID = 'mes_core.ir_cron_mes_erp_auto_sync'


def migrate(cr, version):
    """Turn off the auto ERP sync cron on an existing database."""
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    cron = env.ref(CRON_XMLID, raise_if_not_found=False)
    if cron and cron.active:
        cron.active = False
        _logger.info("mes_core: auto ERP sync cron disabled")
