"""Retire the legacy MES modules before the lean MES data is migrated.

The lean MES rewrite removes the sixteen legacy modules from the addons tree,
so Odoo can no longer load them: the uninstall has to go through the module
list instead of the UI (``button_immediate_uninstall`` reloads the registry and
fails on a module that is not loadable).

Two steps, run with the merged code deployed:

    # 1. mark the modules for removal (their models are not loaded any more)
    python3 odoo-bin shell -c /etc/odoo19.conf -d odoo19 --no-http \
        < myaddons/tools/retire_legacy_mes_modules.py

    # 2. let the module loader drop the module records
    python3 odoo-bin -c /etc/odoo19.conf -d odoo19 --stop-after-init -u base

Their tables are left in the database: they are the read-only source of
``tools/migrate_lean_mes.py``. Drop them once the migrated data is verified.
"""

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
marked = []
for name in RETIRED:
    module = Module.search([('name', '=', name)], limit=1)
    if not module:
        print('missing:', name)
        continue
    if module.state == 'uninstalled':
        print('already uninstalled:', name)
        continue
    module.write({'state': 'to remove'})
    marked.append(name)

env.cr.commit()  # noqa: F821
print('marked %d module(s) for removal: %s' % (len(marked), ', '.join(marked)))
print('now run: odoo-bin -c <config> -d <db> --stop-after-init -u base')
