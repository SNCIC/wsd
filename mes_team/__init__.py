# Part of Odoo. See LICENSE file for full copyright and licensing details.

from . import models


def post_init(env):
    """Drop the multi-company rule that mes_core used to ship for mes.team.

    The rule was loaded with noupdate=1, so removing it from mes_core's data
    file does not clean it up on upgrade; this hook retires it together with
    its stale external id so the rule shipped by mes_team does not duplicate
    it.
    """
    env.cr.execute("""
        DELETE FROM ir_rule r
        USING ir_model_data d
        WHERE d.model = 'ir.rule'
          AND d.res_id = r.id
          AND d.module = 'mes_core'
          AND d.name = 'rule_mes_team_company'
    """)
    env.cr.execute("""
        DELETE FROM ir_model_data
        WHERE module = 'mes_core'
          AND name = 'rule_mes_team_company'
          AND model = 'ir.rule'
    """)
