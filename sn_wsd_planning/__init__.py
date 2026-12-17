from . import models
from . import wizard


def _post_init_refresh(env):
    companies = env['res.company'].sudo().search([])
    env['ir.sequence']._sn_ensure_company_sequences(companies)
    env['sn.replenishment.demand']._refresh_demands(companies)
