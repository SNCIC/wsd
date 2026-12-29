from odoo.tools.sql import column_exists


def migrate(cr, version):
    """Keep the organization code used by M_DATA_AUTH: 19 stored it on the
    company partner (res.partner.company_registry); 20.0 dropped that
    field, sn_wsd_api now keeps it on res.company."""
    if not column_exists(cr, 'res_partner', 'company_registry'):
        return
    cr.execute("""
        UPDATE res_company c
           SET company_registry = p.company_registry
          FROM res_partner p
         WHERE p.id = c.partner_id
           AND c.company_registry IS NULL
           AND p.company_registry IS NOT NULL
    """)
