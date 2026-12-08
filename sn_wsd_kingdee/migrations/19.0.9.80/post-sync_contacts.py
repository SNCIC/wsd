# -*- coding: utf-8 -*-
"""Turn the automatic push on for the two contact roles.

The console rows of ``data/kingdee_sync_targets.xml`` are ``noupdate``: an upgrade
does not rewrite the switch an administrator may have set, so flipping it there
would never reach an installed database. The contacts are the master data the
users maintain in Odoo from now on, so the switch is opened here.

The fallback supplier group is filled too: a supplier created without a group
cannot be numbered, and every account of the database keeps the ``99`` group the
supplier numbering was built with.
"""


def migrate(cr, version):
    if not version:
        return
    cr.execute("""
        UPDATE sn_wsd_kingdee_sync_target
           SET auto_push = true
         WHERE direction = 'out'
           AND form_id IN ('BD_Customer', 'BD_Supplier')
    """)
    cr.execute("""
        SELECT id FROM sn_wsd_supplier_group WHERE code = '99' LIMIT 1
    """)
    row = cr.fetchone()
    if not row:
        return
    cr.execute("""
        UPDATE sn_wsd_kingdee_account
           SET default_supplier_group_id = %s
         WHERE default_supplier_group_id IS NULL
    """, (row[0],))
