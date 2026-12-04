"""Piece rates become versions valid for a period.

Before this version a rate was one row per (company, product, operation) with
a unique constraint enforcing it. A rate is now a version carrying its own
period: the existing rows keep their price and become a version open-ended
since 2000-01-01, so every historical business date still resolves them.

The old unique constraint is dropped here because removing a ``models.Constraint``
from the model does not remove it from the database: the ORM only creates and
updates declared constraints. The new unique (company, product, operation,
date_start) is added by the schema update after this script.
"""


def migrate(cr, version):
    if not version:
        return
    cr.execute("""
        ALTER TABLE sn_wsd_piece_rate
        ADD COLUMN IF NOT EXISTS date_start date
    """)
    cr.execute("""
        ALTER TABLE sn_wsd_piece_rate
        ADD COLUMN IF NOT EXISTS date_end date
    """)
    cr.execute("""
        UPDATE sn_wsd_piece_rate
           SET date_start = DATE '2000-01-01'
         WHERE date_start IS NULL
    """)
    cr.execute("""
        ALTER TABLE sn_wsd_piece_rate
        DROP CONSTRAINT IF EXISTS sn_wsd_piece_rate_sn_wsd_piece_rate_uniq
    """)
