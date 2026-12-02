from odoo import _, api, fields, models
from odoo.exceptions import UserError

# Operation types an issue label can be printed for: the documents taking
# material out of the warehouse -- deliveries, the MES material issue / return
# / over-pick operations and the outsourcing issue. Those internal types
# cannot be told apart from receipts, storage or quality control by their
# code alone (they all share 'internal'), so the dedicated operation types are
# listed by sequence code. Receipts keep their own flow (one label per
# internal batch at goods-in).
ISSUE_LABEL_PICKING_TYPE_CODES = ('outgoing',)
ISSUE_LABEL_PICKING_TYPE_SEQUENCE_CODES = (
    'OUT',
    'RES',
    'sn.wsd.mes.picking.issue',
    'sn.wsd.mes.picking.return',
    'sn.wsd.mes.picking.over',
)

# Operations bringing goods back to stock: the MES material return has its own
# operation type, while the standard return wizard keeps the operation type of
# the returned document and only sets ``return_id``. Both label the returned
# goods from the operation line, reels included.
MATERIAL_RETURN_SEQUENCE_CODES = ('sn.wsd.mes.picking.return',)


class StockPicking(models.Model):
    """Issue material labels (领料标签) on the operations moving goods out.

    Receipts label whole internal batches (one label per lot, quantity =
    lot.initial_quantity). Non-reel materials are however issued / transferred
    by an exact quantity, so the goods leaving a location need a label
    describing what actually leaves: those labels are printed from the
    operation lines, whose quantity is the issued quantity, and they reuse the
    incoming layout on a stock.move.line bound template.

    Returns come back to stock on another rack, so they label their goods from
    the operation line too; electronic reels included, whose goods-in label
    would describe neither the return rack nor a partial returned quantity.

    Scope: internal transfers (including the MES material issue, return and
    over-pick operations) and outgoing deliveries.
    """

    _inherit = 'stock.picking'

    can_print_issue_material_labels = fields.Boolean(
        string='Can Print Issue Material Labels',
        compute='_compute_can_print_issue_material_labels',
    )
    x_issue_label_available = fields.Boolean(
        string='Issue Material Labels Available',
        compute='_compute_x_issue_label_available',
        help='Operation type taking material out of the warehouse: the '
             'deliveries, the MES material issue / return / over-pick and the '
             'outsourcing issue. Gates the print button of the operation '
             'detail and of the form header.',
    )

    def _is_issue_material_label_picking(self):
        """Whether this operation may print issue labels."""
        self.ensure_one()
        picking_type = self.picking_type_id
        if self.state == 'cancel' or not picking_type:
            return False
        return (
            picking_type.code in ISSUE_LABEL_PICKING_TYPE_CODES
            or (picking_type.sequence_code or '')
            in ISSUE_LABEL_PICKING_TYPE_SEQUENCE_CODES
        )

    def _is_material_return(self):
        """Whether this operation brings goods back to stock.

        A standard return copies the operation type of the returned document
        (an issue return keeps the issue type), so the ``return_id`` left by
        the return wizard is the marker. The MES material return has its own
        operation type and no return link. Vendor and customer returns are
        not internal returns: they do not come back to a stock location.
        """
        self.ensure_one()
        picking_type = self.picking_type_id
        if not picking_type:
            return False
        if (picking_type.sequence_code or '') in MATERIAL_RETURN_SEQUENCE_CODES:
            return True
        return bool(self.return_id) and picking_type.code == 'internal'

    def _issue_material_label_lines(self):
        """Operations an issue label can be printed for (whole operation).

        Electronic reel materials issued to the line side are excluded: a reel
        leaves the warehouse as the whole reel, so its receipt label already
        describes it and there is nothing to reprint. A return brings the reel
        back to another rack and labels it from the operation line like every
        other material, its quantity being the returned quantity.
        """
        self.ensure_one()
        if not self._is_issue_material_label_picking():
            return self.env['stock.move.line']
        # done operations keep their lines on the picking; fall back to the
        # moves for the states where the picking level one2many is empty
        lines = self.move_line_ids or self.move_ids.move_line_ids
        return lines.filtered(
            lambda line: line._is_issue_material_label_candidate())

    @api.depends('picking_type_id', 'state', 'return_id',
                 'move_line_ids.quantity', 'move_line_ids.lot_id',
                 'move_line_ids.product_id')
    def _compute_can_print_issue_material_labels(self):
        for picking in self:
            picking.can_print_issue_material_labels = bool(
                picking._issue_material_label_lines())

    @api.depends('picking_type_id', 'picking_type_id.code',
                 'picking_type_id.sequence_code', 'state')
    def _compute_x_issue_label_available(self):
        for picking in self:
            picking.x_issue_label_available = (
                picking._is_issue_material_label_picking())

    def action_print_issue_material_labels(self):
        """Print one label per eligible operation line of the whole picking."""
        self.ensure_one()
        lines = self._issue_material_label_lines()
        if not lines:
            raise UserError(_(
                'Nothing to print: this operation has no tracked material '
                'line with an issued quantity (electronic reels print on '
                'returns only).'))
        action = self.env.ref(
            'sn_wsd_stock.action_report_issue_material_label_zpl'
        ).report_action(lines, config=False)
        action['close_on_report_download'] = True
        return action


class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    x_can_print_issue_material_label = fields.Boolean(
        string='Can Print Issue Material Label',
        compute='_compute_x_can_print_issue_material_label',
    )
    material_label_location = fields.Char(
        string='Material Label Location',
        compute='_compute_material_label_location',
        help='Location printed on the material label: the final path segment '
             'of the operation destination (the line side for an issue, the '
             'rack for a receipt).',
    )

    @api.depends('quantity', 'lot_id', 'product_id',
                 'picking_id.picking_type_id', 'picking_id.state',
                 'picking_id.return_id')
    def _compute_x_can_print_issue_material_label(self):
        for line in self:
            line.x_can_print_issue_material_label = (
                line._is_issue_material_label_candidate())

    @api.depends('location_dest_id.complete_name')
    def _compute_material_label_location(self):
        for line in self:
            location_name = line.location_dest_id.complete_name or ''
            line.material_label_location = (
                location_name.rsplit('/', 1)[-1].strip()
                if location_name else False
            )

    def _is_issue_material_label_candidate(self):
        """An issue label describes goods actually leaving the warehouse:
        a tracked (lot) material with an issued quantity.

        Electronic reels are skipped on issues and deliveries only: coming
        back to stock they are put away on another rack, and a partial reel
        return changes the reel quantity, so a return labels its reels from
        the operation line instead of keeping the goods-in label.
        """
        self.ensure_one()
        picking = self.picking_id or self.move_id.picking_id
        if (not picking or not picking._is_issue_material_label_picking()
                or self.quantity <= 0
                or self.product_id.tracking != 'lot'
                or not self.lot_id):
            return False
        return (
            picking._is_material_return()
            or not self.product_id._is_reel_material()
        )

    def action_print_issue_material_label(self):
        """Print the label of a single operation line."""
        self.ensure_one()
        if not self._is_issue_material_label_candidate():
            raise UserError(_(
                'An issue material label can only be printed for a tracked '
                'material line with an issued quantity (electronic reels '
                'print on returns only).'))
        action = self.env.ref(
            'sn_wsd_stock.action_report_issue_material_label_zpl'
        ).report_action(self, config=False)
        action['close_on_report_download'] = True
        return action


class StockMove(models.Model):
    """Operation detail dialog entry point: print the labels of the whole
    operation detail (every eligible line of the move) in one go."""

    _inherit = 'stock.move'

    x_issue_label_available = fields.Boolean(
        related='picking_id.x_issue_label_available',
        string='Issue Material Labels Available',
        help='Gates the print button of the operation detail.',
    )

    def _issue_material_label_lines(self):
        """Eligible lines of this move (same predicate as the picking)."""
        self.ensure_one()
        picking = self.picking_id
        if not picking or not picking._is_issue_material_label_picking():
            return self.env['stock.move.line']
        return self.move_line_ids.filtered(
            lambda line: line._is_issue_material_label_candidate())

    def action_print_issue_material_labels(self):
        self.ensure_one()
        lines = self._issue_material_label_lines()
        if not lines:
            raise UserError(_(
                'Nothing to print: this operation has no tracked material '
                'line with an issued quantity (electronic reels print on '
                'returns only).'))
        action = self.env.ref(
            'sn_wsd_stock.action_report_issue_material_label_zpl'
        ).report_action(lines, config=False)
        action['close_on_report_download'] = True
        return action
