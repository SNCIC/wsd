from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Drop the scheduled rebuild of the demand rows.

    The rows are recomputed when the stock moves or the replenishment rules
    change, like the native report, instead of on a timer.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    cron = env.ref(
        'sn_wsd_planning.ir_cron_sn_replenishment_demand',
        raise_if_not_found=False)
    if cron:
        cron.unlink()
