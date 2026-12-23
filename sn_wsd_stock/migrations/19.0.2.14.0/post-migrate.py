from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Create and link the production return operation of every warehouse."""
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    PickingType = env['stock.picking.type'].with_context(active_test=False)
    warehouses = env['stock.warehouse'].with_context(active_test=False).search([])
    for warehouse in warehouses:
        if warehouse.sn_production_return_type_id:
            continue
        picking_type = PickingType.search([
            ('sequence_code', '=', 'PRT'),
            ('warehouse_id', '=', warehouse.id),
        ], limit=1)
        if picking_type:
            warehouse.sn_production_return_type_id = picking_type.id
    if 'restrict_put_in_pack' not in env['stock.picking.type']._fields:
        return
    for warehouse in warehouses:
        values = warehouse._create_or_update_sequences_and_picking_types()
        if values:
            warehouse.write(values)
