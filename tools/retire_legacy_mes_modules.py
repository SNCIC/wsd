"""Retire the legacy MES modules before the lean MES data is migrated.

The lean MES rewrite removes the sixteen legacy modules from the addons tree,
so Odoo can no longer load them: the uninstall has to go through the module
list instead of the UI (``button_immediate_uninstall`` reloads the registry and
fails on a module that is not loadable).

Two ways, run with the merged code deployed and the service stopped:

    # A. direct uninstall (what was verified on the shopfloor databases).
    #    ``module_uninstall`` drops the module records and their data without
    #    reloading the registry, so the views of the standard modules are not
    #    re-validated against the retired models on the way out.
    MES_RETIRE_DIRECT=1 python3 odoo-bin shell -c /etc/odoo19.conf -d odoo19 \
        --no-http < myaddons/tools/retire_legacy_mes_modules.py

    # B. mark and let the loader do it. A ``-u base`` reloads every installed
    #    module and validates the stored views first, which fails when a
    #    surviving module still shows a field or a button of a retired one;
    #    keep it for a database that has no such leftover view.
    python3 odoo-bin shell -c /etc/odoo19.conf -d odoo19 --no-http \
        < myaddons/tools/retire_legacy_mes_modules.py
    python3 odoo-bin -c /etc/odoo19.conf -d odoo19 --stop-after-init -u base

Their tables are left in the database: they are the read-only source of
``tools/migrate_lean_mes.py``. Drop them once the migrated data is verified.
"""

import os

RETIRED = [
    'sn_wsd_mrp',
    'sn_wsd_quality',
    'sn_wsd_device',
    'sn_wsd_smt',
    'sn_wsd_exception',
    'sn_wsd_piece_rate',
    'sn_wsd_piece_time',
    'sn_wsd_workorder',
    'sn_wsd_repair',
    'sn_wsd_drawing_material',
    'sn_wsd_msd',
    'sn_wsd_tooling',
    'sn_wsd_consumable',
    'sn_wsd_scrap',
    'sn_wsd_route_graph',
    'sn_wsd_wip',
]

Module = env['ir.module.module'].sudo()  # noqa: F821 - provided by the shell
DIRECT = os.environ.get('MES_RETIRE_DIRECT') == '1'
modules = Module.search([('name', 'in', RETIRED), ('state', '!=', 'uninstalled')])
if DIRECT:
    print('uninstalling %d module(s): %s'
          % (len(modules), ', '.join(modules.mapped('name'))))
    modules.module_uninstall()
    env.cr.commit()  # noqa: F821
    print('uninstalled; their tables are kept for the data migration')
else:
    marked = []
    for module in modules:
        if not module:
            continue
        module.write({'state': 'to remove'})
        marked.append(module.name)
    env.cr.commit()  # noqa: F821
    print('marked %d module(s) for removal: %s'
          % (len(marked), ', '.join(marked)))
    print('now run: odoo-bin -c <config> -d <db> --stop-after-init -u base')
