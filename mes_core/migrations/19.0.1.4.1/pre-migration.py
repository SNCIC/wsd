# Part of Odoo. See LICENSE file for full copyright and licensing details.


def migrate(cr, version):
    """Collapse the inline-retest switch into the limit counter.

    allow_inline_retest is gone; inline_retest_limit alone now controls same-node
    retests (0 = disabled, N = allow N retests on top of the first test). Nodes that
    never enabled the switch keep the old column default of 2 in the database and
    must be reset to 0, otherwise deleting the switch silently turns retest on for
    every node. Nodes that did enable it with limit 0 (old "unlimited" meaning)
    get a high bound instead of being switched off.
    """
    cr.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'mes_route_node' AND column_name = 'allow_inline_retest'"
    )
    if not cr.fetchone():
        # Column never existed in this database (the switch was added and
        # removed within the same upgrade gap); nothing to collapse.
        return
    cr.execute("""
        UPDATE mes_route_node
        SET inline_retest_limit = 0
        WHERE allow_inline_retest IS NOT TRUE
          AND inline_retest_limit > 0
    """)
    cr.execute("""
        UPDATE mes_route_node
        SET inline_retest_limit = 99
        WHERE allow_inline_retest IS TRUE
          AND inline_retest_limit <= 0
    """)
