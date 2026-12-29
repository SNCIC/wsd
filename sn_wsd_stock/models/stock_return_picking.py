from odoo import _, models
from odoo.exceptions import UserError


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    def _sn_can_return(self):
        """Whether the transfer can be returned.

        Only completed transfers can be returned, and never the history
        transfers a reversed validation keeps.
        """
        self.ensure_one()
        return self.state == 'done' and not self.sn_reversal_source_id

    def action_return(self):
        for picking in self:
            if not picking._sn_can_return():
                raise UserError(_("You may only return Done pickings."))
        return super().action_return()

    def _sn_is_skipped_return_move(self, move):
        """Whether a move of the returned transfer stays out of the return.

        The moves ending on an ``inventory`` usage location (inventory
        adjustments) are not returned, except the moves of the other
        deliveries: their goods leave for the virtual location of their other
        operation type and stay returnable.
        """
        return (move.location_dest_usage == 'inventory'
                and not move._sn_is_returnable_other_operation_move())

    def _create_return(self):
        """Leave the non returnable moves out of the return."""
        new_picking = super()._create_return()
        new_picking.move_ids.filtered(
            lambda move: move.origin_returned_move_id
            and self._sn_is_skipped_return_move(move.origin_returned_move_id)
        ).unlink()
        return new_picking

    def _prepare_return_picking_default_values(self):
        """Send received goods back to the vendor through a single operation.

        The default return operation of a receipt is the delivery operation,
        which requires an existing lot. With a multi-step reception the goods
        returned from the receipt, the quality control transfer or the storage
        transfer all go through the dedicated vendor return operation instead,
        from the location holding the goods to the vendor. That operation does
        not require a lot, so the goods not stored yet are returned as is,
        while the goods already stored keep their batch from the reservation.

        The returns of the other operations follow the other direction: the
        return of an other delivery is an other receipt and the return of an
        other receipt is an other delivery, carrying the operation type of the
        original document. The return of a material issue (pick components)
        becomes a production return of the manufacturing order.
        """
        picking = self
        values = super()._prepare_return_picking_default_values()
        return_type = picking._get_unstored_return_picking_type()
        if return_type:
            values.update({
                'picking_type_id': return_type.id,
                'location_dest_id': picking._get_vendor_return_location().id,
            })
            return values
        warehouse = picking.picking_type_id.warehouse_id
        if not warehouse:
            return values
        if picking._sn_is_material_issue():
            return_type = warehouse._ensure_production_return_type()
            if return_type:
                production = picking._sn_linked_productions().get(
                    picking.id, self.env['mrp.production'])[:1]
                values.update({
                    'picking_type_id': return_type.id,
                    'location_id': picking.location_dest_id.id,
                    'location_dest_id': picking.location_id.id,
                    'sn_return_production_id': production.id or False,
                    'sn_return_type': '1',
                    'sn_return_employee_id': (
                        picking.sn_issue_employee_id.id
                        if picking.sn_issue_employee_id else False),
                })
                return values
        other_kind = picking._sn_get_other_operation_kind()
        if other_kind == 'other_out' and warehouse.other_in_type_id:
            values.update({
                'picking_type_id': warehouse.other_in_type_id.id,
                'location_id': picking.location_dest_id.id,
                'location_dest_id': picking.location_id.id,
                'sn_issue_type_id': False,
                'sn_receive_type_id': picking.sn_issue_type_id.id or False,
                'sn_receive_department_id': (
                    picking.sn_issue_department_id.id
                    if picking.sn_issue_department_id else False),
                'sn_receive_employee_id': (
                    picking.sn_issue_employee_id.id
                    if picking.sn_issue_employee_id else False),
            })
        elif other_kind == 'other_in' and warehouse.other_out_type_id:
            values.update({
                'picking_type_id': warehouse.other_out_type_id.id,
                'location_id': picking.location_dest_id.id,
                'location_dest_id': picking.location_id.id,
                'sn_issue_type_id': picking.sn_receive_type_id.id or False,
                'sn_receive_type_id': False,
                'sn_issue_department_id': (
                    picking.sn_receive_department_id.id
                    if picking.sn_receive_department_id else False),
                'sn_issue_employee_id': (
                    picking.sn_receive_employee_id.id
                    if picking.sn_receive_employee_id else False),
            })
        return values
