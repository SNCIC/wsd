# Part of Odoo. See LICENSE file for full copyright and licensing details.

from . import models


def post_init(env):
    """Drop the multi-company rule that mes_core used to ship for mes.team.

    The rule was loaded with noupdate=1, so removing it from mes_core's data
    file does not clean it up on upgrade; this hook retires it together with
    its stale external id so the rule shipped by mes_team does not duplicate
    it.
    """
    # Since 20.0 record rules are ir.access records (ir.rule is gone); the
    # legacy rule is migrated with its external id, so retire it by xmlid.
    rule = env.ref('mes_core.rule_mes_team_company', raise_if_not_found=False)
    if rule:
        rule.unlink()
    env['ir.model.data'].search([
        ('module', '=', 'mes_core'),
        ('name', '=', 'rule_mes_team_company'),
    ]).unlink()
