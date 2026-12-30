# -*- coding: utf-8 -*-
"""Server-side default for the NOT NULL order-type column.

``sale.order.sn_order_type`` is required with ORM default 'standard', but
the database column carries NOT NULL without a server default. Any INSERT
that does not know the column then fails — most notably test processes
with a partial registry (``--test-tags /module`` loads modules in
dependency order, so modules loading before ``sn_wsd_toll`` cannot see the
field). Mirror the ORM default at the database level; business semantics
are unchanged.
"""


def migrate(cr, version):
    cr.execute(
        "ALTER TABLE sale_order "
        "ALTER COLUMN sn_order_type SET DEFAULT 'standard'")
