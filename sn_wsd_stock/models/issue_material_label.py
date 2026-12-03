from odoo import _, api, fields, models
from odoo.exceptions import UserError


class StockPicking(models.Model):
    """Issue material labels (领料标签) on every stock document.

    Receipts label whole internal batches (one label per lot, quantity =
    lot.initial_quantity). The goods moved by an operation are however issued
    or transferred by an exact quantity, so what actually moves needs a label
    describing it: those labels are printed from the operation lines, whose
    quantity is the moved quantity, and they reuse the incoming layout on a
    stock.move.line bound template.

    Every document offers the print button -- receipts, storage and quality
    control transfers, the MES material issue / return / over-pick, the
    outsourcing issue, deliveries and plain internal transfers alike -- and so
    does every operation detail, manufacturing components included. Only a
    cancelled document hides it; which lines can be printed is decided by the
    line predicate.
    """

    _inherit = 'stock.picking'

    can_print_issue_material_labels = fields.Boolean(
        string='Can Print Issue Material Labels',
        compute='_compute_can_print_issue_material_labels',
    )
    x_issue_label_available = fields.Boolean(
        string='Issue Material Labels Available',
        compute='_compute_x_issue_label_available',
        help='Every stock document offers the print button; only a cancelled '
             'document hides it.',
    )

    def _is_issue_material_label_picking(self):
        """Whether this document may print issue labels: every document but a
        cancelled one."""
        self.ensure_one()
        return bool(self.picking_type_id) and self.state != 'cancel'

    def _issue_material_label_lines(self):
        """Operation lines an issue label can be printed for (whole document)."""
        self.ensure_one()
        if not self._is_issue_material_label_picking():
            return self.env['stock.move.line']
        # done operations keep their lines on the picking; fall back to the
        # moves for the states where the picking level one2many is empty
        lines = self.move_line_ids or self.move_ids.move_line_ids
        return lines.filtered(
            lambda line: line._is_issue_material_label_candidate())

    @api.depends('picking_type_id', 'state',
                 'move_line_ids.quantity', 'move_line_ids.lot_id',
                 'move_line_ids.product_id')
    def _compute_can_print_issue_material_labels(self):
        for picking in self:
            picking.can_print_issue_material_labels = bool(
                picking._issue_material_label_lines())

    @api.depends('picking_type_id', 'state')
    def _compute_x_issue_label_available(self):
        for picking in self:
            picking.x_issue_label_available = (
                picking._is_issue_material_label_picking())

    def action_print_issue_material_labels(self):
        """Print one label per eligible operation line of the whole document."""
        self.ensure_one()
        lines = self._issue_material_label_lines()
        if not lines:
            raise UserError(_(
                'Nothing to print: this document has no tracked material line '
                'with a moved quantity.'))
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

    @api.depends('quantity', 'lot_id', 'product_id', 'state',
                 'picking_id.picking_type_id', 'picking_id.state')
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
        """An issue label describes goods actually moved: a tracked (lot)
        material with a moved quantity.

        The label is printed from the operation line, so it carries the
        quantity actually moved and the destination of the operation, on every
        document and every operation detail. Untracked materials and lines
        with nothing moved have nothing to label.
        """
        self.ensure_one()
        if (
            self.state == 'cancel'
            or self.quantity <= 0
            or self.product_id.tracking != 'lot'
            or not self.lot_id
        ):
            return False
        picking = self.picking_id or self.move_id.picking_id
        return not picking or picking._is_issue_material_label_picking()

    def action_print_issue_material_label(self):
        """Print the label of a single operation line."""
        self.ensure_one()
        if not self._is_issue_material_label_candidate():
            raise UserError(_(
                'An issue material label can only be printed for a tracked '
                'material line with a moved quantity.'))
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
        string='Issue Material Labels Available',
        compute='_compute_x_issue_label_available',
        help='Gates the print button of the operation detail: every operation '
             'offers it, a cancelled one does not. Operations outside a stock '
             'document (manufacturing components and finished moves) offer it '
             'as well.',
    )

    @api.depends('picking_id.x_issue_label_available', 'state')
    def _compute_x_issue_label_available(self):
        for move in self:
            picking = move.picking_id
            move.x_issue_label_available = (
                picking.x_issue_label_available if picking
                else move.state != 'cancel'
            )

    def _issue_material_label_lines(self):
        """Eligible lines of this move (same predicate as the document)."""
        self.ensure_one()
        picking = self.picking_id
        if picking:
            if not picking._is_issue_material_label_picking():
                return self.env['stock.move.line']
        elif self.state == 'cancel':
            return self.env['stock.move.line']
        return self.move_line_ids.filtered(
            lambda line: line._is_issue_material_label_candidate())

    def action_print_issue_material_labels(self):
        self.ensure_one()
        lines = self._issue_material_label_lines()
        if not lines:
            raise UserError(_(
                'Nothing to print: this operation has no tracked material line '
                'with a moved quantity.'))
        action = self.env.ref(
            'sn_wsd_stock.action_report_issue_material_label_zpl'
        ).report_action(lines, config=False)
        action['close_on_report_download'] = True
        return action
