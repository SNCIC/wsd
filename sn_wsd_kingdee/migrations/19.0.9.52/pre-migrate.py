# -*- coding: utf-8 -*-
"""Drop the console rows whose record vanished with a retired model.

The synchronization targets are loaded with ``noupdate="1"``: the console is
configuration, so an upgrade never undoes the filter or the batch limit an
administrator sets. The side effect is that an external id which still exists
is never reloaded, even when its record is gone. When the legacy MES modules
were retired, the console rows pointing at their models were deleted by the
``ir.model`` cascade, but their external ids stayed: the new ``mes.route`` and
``mes.operation.template`` rows shipped by ``data/kingdee_sync_targets.xml``
were then skipped on upgrade. The account could no longer be read for routes.

A pre-migrate runs before the module data is loaded, so removing the orphan
external ids here lets the data file create the rows again in the same upgrade.
Only the external ids of this module's own console rows are touched, and only
when their record does not exist any more.
"""


def migrate(cr, version):
    if not version:
        return
    cr.execute("""
        DELETE FROM ir_model_data d
         WHERE d.module = 'sn_wsd_kingdee'
           AND d.model = 'sn.wsd.kingdee.sync.target'
           AND NOT EXISTS (
                SELECT 1
                  FROM sn_wsd_kingdee_sync_target t
                 WHERE t.id = d.res_id
           )
    """)
