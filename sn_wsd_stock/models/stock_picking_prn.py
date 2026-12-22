from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .stock_move import SN_PRINT_MAX_DOCUMENTS

# Item rows of the other receipt and the other delivery sheets: a band of the
# 135 mm form carries six materials, the same count as ITEM_ROWS of
# report/other_operation_prn.py.
SN_OTHER_OPERATION_ROWS = 6

# Item rows of the material issue sheet and of its detailed form: a band of the
# same 135 mm continuous form carries six materials, eight on the detailed one,
# the same counts as the layouts of report/mes_issue_prn.py.
SN_MES_MATERIAL_ROWS = 6
SN_MES_MATERIAL_DETAIL_ROWS = 8


class StockPicking(models.Model):
    """Data of the dot-matrix warehouse sheets.

    The other receipt and other delivery sheets are printed from the transfers
    of the other warehouse operation types; the picking already carries the
    department, the employee and the operation type the sheets print, so only
    the rows of the item table and the print actions live here.

    The material issue sheet is printed from the material issue document of a
    manufacturing order, which is the pick components picking of the current
    flow (see ``StockPicking._sn_is_material_issue``): the detailed sheet lists
    the materials with the quantity asked for next to the quantity issued, the
    order the material is issued for and the product line. The short sheet is
    kept for the print bridge and the legacy routes.
    """

    _name = 'stock.picking'
    _inherit = ['stock.picking', 'sn.prn.mixin']

    sn_prn_other_receipt = fields.Boolean(
        string='Other Receipt Sheet',
        compute='_compute_sn_prn_other_operation',
        store=True,
        help='The transfer is an other receipt: it is printed on the other '
             'receipt sheet.',
    )
    sn_prn_other_delivery = fields.Boolean(
        string='Other Delivery Sheet',
        compute='_compute_sn_prn_other_operation',
        store=True,
        help='The transfer is an other delivery: it is printed on the other '
             'delivery sheet.',
    )
    sn_prn_mes_issue = fields.Boolean(
        string='Material Issue',
        compute='_compute_sn_prn_mes_issue',
        store=True,
        help='The transfer issues material to a workshop: it is printed on '
             'the material issue sheet.',
    )

    @api.depends('sn_other_operation')
    def _compute_sn_prn_other_operation(self):
        for picking in self:
            picking.sn_prn_other_receipt = (
                picking.sn_other_operation == 'other_in')
            picking.sn_prn_other_delivery = (
                picking.sn_other_operation == 'other_out')

    def _sn_get_other_operation_prn_moves(self):
        """Moves reported on the sheet, in the order of the paper form."""
        self.ensure_one()
        return self.move_ids.filtered(
            lambda move: move.state != 'cancel' and move.product_id
        ).sorted(lambda move: (move.sequence, move.id))

    def _sn_get_other_operation_prn_lines(self):
        """Rows of the item table, one per received or delivered material."""
        self.ensure_one()
        # The remark of the sheet belongs to the document, not to a line: it is
        # written on the first row of the table, as the paper form does.
        note = self.sn_prn_note or self.note or ''
        rows = []
        for index, move in enumerate(
                self._sn_get_other_operation_prn_moves(), start=1):
            rows.append({
                'sequence': index,
                'product_code': move.product_id.default_code or '',
                'product_name': move.product_id.name or '',
                'material_specification':
                    move.product_id.material_specification or '',
                'uom': move.product_uom.name or '',
                'quantity': self._sn_prn_number(move.quantity),
                'note': note if index == 1 else '',
            })
        return rows

    def _sn_get_other_operation_prn_pages(self):
        """Split the item rows into the bands of the continuous form."""
        self.ensure_one()
        rows = self._sn_get_other_operation_prn_lines()
        start = range(0, max(len(rows), 1), SN_OTHER_OPERATION_ROWS)
        return [rows[index:index + SN_OTHER_OPERATION_ROWS] for index in start]

    def _sn_get_other_operation_prn_total(self):
        """Total quantity of the transfer, printed in the total row."""
        self.ensure_one()
        total = sum(self._sn_get_other_operation_prn_moves().mapped('quantity'))
        return self._sn_prn_number(total, 6)

    def action_print_other_receipt_prn(self):
        """Download the ESC/P stream of the other receipt for the bridge."""
        return self._sn_prn_action('/sn_wsd_stock/other_receipt/prn')

    def action_print_other_delivery_prn(self):
        """Download the ESC/P stream of the other delivery for the bridge."""
        return self._sn_prn_action('/sn_wsd_stock/other_delivery/prn')

    @api.depends('picking_type_id',
                 'picking_type_id.warehouse_id.pbm_type_id',
                 'picking_type_id.sequence_code')
    def _compute_sn_prn_mes_issue(self):
        for picking in self:
            picking.sn_prn_mes_issue = picking._sn_is_material_issue()

    def _sn_get_mes_material_moves(self):
        """Moves reported on the sheet, in the order of the paper form."""
        self.ensure_one()
        return self.move_ids.filtered(
            lambda move: move.state != 'cancel' and move.product_id
        ).sorted(lambda move: (move.sequence, move.id))

    def _sn_get_mes_material_order(self):
        """Manufacturing order the material is issued for.

        The issue document of the pick components picking carries the order in
        its origin; the material issue of the retired requisitions linked it on
        the picking. Both are read by the compatibility bridge.
        """
        self.ensure_one()
        return self.x_mes_order_id

    def _sn_get_mes_material_department(self):
        """Workshop the material is issued to.

        The workshop of the manufacturing order, read from the bill of
        materials through ``sn_workshop_id`` on the transfer.
        """
        self.ensure_one()
        return self.sn_workshop_id.name or ''

    def _sn_get_mes_issue_prn_approved_by(self):
        """Validator of the transfer, printed on the approval line."""
        self.ensure_one()
        validator = self.env['res.users']
        if 'sn_prn_validated_by_id' in self._fields:
            validator = self.sn_prn_validated_by_id
        if not validator and 'sn_iqc_validated_by_id' in self._fields:
            validator = self.sn_iqc_validated_by_id
        return validator.name or ''

    def _sn_get_mes_issue_prn_prepared_by(self):
        """Confirmer of the manufacturing order, printed as the maker."""
        self.ensure_one()
        order = self._sn_get_mes_material_order()
        if 'mes_confirmed_by_id' not in order._fields:
            return ''
        return order.mes_confirmed_by_id.name or ''

    def _sn_get_mes_material_product(self):
        """Finished product the material is issued for."""
        self.ensure_one()
        return self._sn_get_mes_material_order().product_id

    def _sn_get_mes_issue_prn_lines(self):
        """Rows of the material issue sheet, one per issued material."""
        self.ensure_one()
        rows = []
        for index, move in enumerate(self._sn_get_mes_material_moves(),
                                     start=1):
            rows.append({
                'sequence': index,
                'product_code': move.product_id.default_code or '',
                'product_name': move.product_id.name or '',
                'material_specification':
                    move.product_id.material_specification or '',
                'uom': move.product_uom.name or '',
                'quantity': self._sn_prn_number(move.quantity),
            })
        return rows

    def _sn_get_mes_issue_prn_pages(self):
        """Split the rows of the issue sheet into the bands of the form."""
        self.ensure_one()
        rows = self._sn_get_mes_issue_prn_lines()
        start = range(0, max(len(rows), 1), SN_MES_MATERIAL_ROWS)
        return [rows[index:index + SN_MES_MATERIAL_ROWS] for index in start]

    def _sn_get_mes_issue_prn_detail_lines(self):
        """Rows of the detailed issue sheet, with demand and issued quantity.

        The detailed sheet is printed when the workshop needs the quantity
        asked for next to the quantity delivered and the product the material
        is issued for.
        """
        self.ensure_one()
        rows = []
        for index, move in enumerate(self._sn_get_mes_material_moves(),
                                     start=1):
            rows.append({
                'sequence': index,
                'product_code': move.product_id.default_code or '',
                'product_name': move.product_id.name or '',
                'material_specification':
                    move.product_id.material_specification or '',
                'uom': move.product_uom.name or '',
                'demand_quantity': self._sn_prn_number(move.product_uom_qty),
                'quantity': self._sn_prn_number(move.quantity),
            })
        return rows

    def _sn_get_mes_issue_prn_detail_pages(self):
        """Split the detailed rows into the bands of the form."""
        self.ensure_one()
        rows = self._sn_get_mes_issue_prn_detail_lines()
        start = range(0, max(len(rows), 1), SN_MES_MATERIAL_DETAIL_ROWS)
        return [rows[index:index + SN_MES_MATERIAL_DETAIL_ROWS]
                for index in start]

    def _sn_get_mes_material_prn_total(self):
        """Total quantity of the picking, printed in the total row."""
        self.ensure_one()
        total = sum(self._sn_get_mes_material_moves().mapped('quantity'))
        return self._sn_prn_number(total, 4)

    def action_print_mes_issue_prn(self):
        """Download the ESC/P stream of the material issue sheet."""
        return self._sn_prn_action('/sn_wsd_stock/mes_issue/prn')

    def action_print_mes_issue_detail_prn(self):
        """Download the ESC/P stream of the detailed material issue sheet."""
        return self._sn_prn_action('/sn_wsd_stock/mes_issue_detail/prn')

    def _sn_get_mes_issue_prn_pickings(self):
        """Material issue documents of a selection for the print bridge.

        The transfer list holds every operation type: the selection is
        reduced to the material issue documents that are not cancelled, as the
        print button is hidden on a cancelled transfer. A print job takes at
        most ``SN_PRINT_MAX_DOCUMENTS`` documents, the limit of the print
        controllers of ``sn_wsd_prn``.
        """
        pickings = self.filtered(
            lambda picking: picking.sn_prn_mes_issue
            and picking.state != 'cancel')
        if not pickings:
            raise UserError(_('Select at least one material issue document.'))
        if len(pickings) > SN_PRINT_MAX_DOCUMENTS:
            raise UserError(_(
                'One print job takes at most %(limit)s documents: the '
                'selection holds %(count)s. Split the selection.',
                limit=SN_PRINT_MAX_DOCUMENTS, count=len(pickings)))
        return pickings

    def sn_action_print_mes_issue_detail_prn(self):
        """Download the detailed sheets of the selected issue documents."""
        pickings = self._sn_get_mes_issue_prn_pickings()
        return pickings.action_print_mes_issue_detail_prn()
