# -*- coding: utf-8 -*-
"""Server-side default for the NOT NULL reel-material column.

``product.template.x_reel_material_override`` (19.0.2.x) is required with
ORM default 'follow', but the database column carries NOT NULL without a
server default. Any INSERT that does not know the column then fails — most
notably test processes with a partial registry (``--test-tags /module``
loads modules in dependency order, so modules loading before
``sn_wsd_stock`` cannot see the field). Mirror the ORM default at the
database level; business semantics are unchanged.
"""


def migrate(cr, version):
    cr.execute(
        "ALTER TABLE product_template "
        "ALTER COLUMN x_reel_material_override SET DEFAULT 'follow'")
