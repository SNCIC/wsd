from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})

    cr.execute("""
        UPDATE sn_mrp_plan p
           SET company_id = r.company_id
          FROM sn_mrp_run r
         WHERE p.run_id = r.id
           AND p.company_id IS DISTINCT FROM r.company_id
    """)
    cr.execute("""
        UPDATE sn_mrp_plan_line l
           SET company_id = p.company_id
          FROM sn_mrp_plan p
         WHERE l.plan_id = p.id
           AND l.company_id IS DISTINCT FROM p.company_id
    """)
    cr.execute("""
        UPDATE sn_stock_build_line l
           SET company_id = o.company_id
          FROM sn_stock_build_order o
         WHERE l.order_id = o.id
           AND l.company_id IS DISTINCT FROM o.company_id
    """)

    env['ir.sequence']._sn_ensure_company_sequences()
    env['sn.replenishment.demand'].sudo().search([]).unlink()

    params = env['ir.config_parameter'].sudo()
    params.search([
        '|', ('key', '=', 'sn_wsd_planning.demand_stale'),
        ('key', 'like', 'sn_wsd_planning.demand_stale.%'),
    ]).unlink()
