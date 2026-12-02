# -*- coding: utf-8 -*-
"""Give the new disable flag a value on the records that predate it.

``kingdee_forbidden`` arrived with the archive-to-disable rule. The column of an
existing table is filled with ``NULL``, not ``false``, so every query comparing it
to ``false`` silently skipped the records that were never disabled: the console
run that disables the archived bills the account still proposes saw nothing.

Post-migrate on purpose: the column is created by the module update itself, so a
run that comes from a version older than the flag would not see it before.
"""

from odoo.tools import SQL


def migrate(cr, version):
    if not version:
        return
    cr.execute("""
        SELECT table_name
          FROM information_schema.columns
         WHERE column_name = 'kingdee_forbidden'
    """)
    for (table_name,) in cr.fetchall():
        cr.execute(SQL(
            "UPDATE %s SET kingdee_forbidden = false WHERE kingdee_forbidden IS NULL",
            SQL.identifier(table_name),
        ))
