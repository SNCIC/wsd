from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .stock_picking import NOTICE_VALIDATION_CONTEXT

# Item rows of the consolidated sheet: a band of the 135 mm form carries six
# materials, the count of the sales delivery sheet the notice consolidates.
SN_NOTICE_PRN_ROWS = 6

# Item rows of the consolidated sheet of a delivery notice: a band of the form
# carries seven materials, the seal of the physical issue is stamped over the
# lower right corner of every band.
SN_DELIVERY_NOTICE_PRN_ROWS = 7

# Item rows of the sales billing sheet: the two total rows (quantity and
# amount) and the terms under them take the place of the sixth material.
SN_SALES_SHEET_ROWS = 5



class SnNoticeMixin(models.AbstractModel):
    """Common flow of the notices the sales staff sends to the warehouse.

    A notice lists the lines a warehouse keeper has to prepare. The sales
    staff selects the lines of the order details, the keeper opens the notice,
    adjusts the quantities and validates it: the transfers behind the lines
    are set to those quantities and validated, and the lines the notice does
    not carry stay on their transfer, moved to a backorder. The notice is then
    printed as one consolidated dot-matrix sheet.

    The model carries the state machine, the numbering, the keeper, the
    activity and the validation of the transfers; the notices only describe
    their lines and how the transfers are found.
    """

    _name = 'sn.notice.mixin'
    _description = 'Warehouse Notice'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'sn.prn.mixin']
    _order = 'create_date desc, id desc'
    _check_company_auto = True

    # Sequence code of the document number, set by the notice.
    _sn_sequence_code = False
    # Route handing the ESC/P stream of the consolidated sheet to the bridge.
    _sn_print_route = False

    name = fields.Char(
        string='Document No.',
        default='/',
        copy=False,
        readonly=True,
        index=True,
    )
    state = fields.Selection(
        selection=[
            ('draft', 'Draft'),
            ('confirmed', 'Sent to Warehouse'),
            ('validated', 'Validated'),
            ('cancel', 'Cancelled'),
        ],
        string='Status',
        default='draft',
        required=True,
        copy=False,
        tracking=True,
        index=True,
    )
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )
    warehouse_id = fields.Many2one(
        comodel_name='stock.warehouse',
        string='Warehouse',
        check_company=True,
        help='Warehouse the keeper of the notice works in.',
    )
    keeper_user_id = fields.Many2one(
        comodel_name='res.users',
        string='Warehouse Keeper',
        required=True,
        tracking=True,
        default=lambda self: (self.env.company.sn_notice_keeper_id
                              or self.env.user),
        help='User the warehouse validation of the notice is assigned to.',
    )
    note = fields.Text(string='Remark')
    validated_by_id = fields.Many2one(
        comodel_name='res.users',
        string='Validated by',
        readonly=True,
        copy=False,
    )
    validated_date = fields.Datetime(
        string='Validation Date',
        readonly=True,
        copy=False,
    )

    # ------------------------------------------------------------------
    # Creation
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code(
                    self._sn_sequence_code) or '/'
        return super().create(vals_list)

    # ------------------------------------------------------------------
    # Hooks of the notices
    # ------------------------------------------------------------------
    def _sn_get_notice_lines(self):
        """Lines of the notice, implemented by the notice through line_ids."""
        self.ensure_one()
        return self.line_ids

    def _sn_confirm(self):
        """Prepare the transfers behind the notice, if it creates them."""
        self.ensure_one()

    def _sn_cancel(self):
        """Undo what the confirmation prepared."""
        self.ensure_one()

    def _sn_check_before_confirm(self):
        """Refuse to send a notice the warehouse cannot prepare."""
        self.ensure_one()
        if not self._sn_get_notice_lines():
            raise UserError(_(
                'The notice %(name)s has no line to send to the warehouse.',
                name=self.name,
            ))

    def _sn_check_validate(self):
        """Refuse to validate a notice without a quantity to transfer."""
        self.ensure_one()
        lines = self._sn_get_notice_lines()
        if not lines:
            raise UserError(_(
                'The notice %(name)s has no line to validate.',
                name=self.name,
            ))
        if not any(line.quantity > 0 for line in lines):
            raise UserError(_(
                'Set a quantity on at least one line of the notice %(name)s.',
                name=self.name,
            ))
        for line in lines:
            if line.quantity < 0:
                raise UserError(_(
                    'Line %(line)s of the notice %(name)s has a negative '
                    'quantity.',
                    line=line.product_id.display_name,
                    name=self.name,
                ))

    # ------------------------------------------------------------------
    # Transfers behind the notice
    # ------------------------------------------------------------------
    def _sn_get_pickings(self):
        """Transfers the notice validates, read on its lines."""
        self.ensure_one()
        return self._sn_get_notice_lines().picking_id

    def _sn_apply_line_quantities(self, pickings):
        """Put the notice quantities on the moves of the transfers.

        Only the moves of the notice are picked: the other moves of the same
        transfer keep their demand and are moved to a backorder when the
        transfer is validated, so a notice covering a part of a transfer does
        not cancel the rest of it.
        """
        self.ensure_one()
        for picking in pickings:
            lines = self._sn_get_notice_lines().filtered(
                lambda line: line.picking_id == picking
                and line.quantity > 0)
            notice_moves = lines.move_id
            (picking.move_ids - notice_moves).write({'picked': False})
            for line in lines:
                move = line.move_id
                if not move or move.state in ('done', 'cancel'):
                    continue
                # The quantity is written before the pick: the pick is stored
                # on the move lines the quantity creates.
                move.quantity = line.quantity
                move.picked = True

    def _sn_validate_pickings(self, pickings):
        """Validate the transfers at the notice quantities.

        ``skip_backorder`` keeps the standard backorder wizard out of the
        validation: the keeper validates from the notice, and the demand the
        notice does not carry stays on a backorder transfer.
        """
        self.ensure_one()
        pickings = pickings.filtered(
            lambda picking: picking.state not in ('done', 'cancel'))
        if not pickings:
            raise UserError(_(
                'The transfers of the notice %(name)s are already done or '
                'cancelled.',
                name=self.name,
            ))
        # One transfer at a time: the validation hooks of the warehouse
        # modules read the state of the transfer they validate, and a batch
        # would hand them every transfer of the notice at once.
        for picking in pickings:
            picking.with_context(
                skip_backorder=True,
                **{NOTICE_VALIDATION_CONTEXT: True},
            ).button_validate()

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def action_confirm(self):
        """Send the notice to the warehouse keeper."""
        for notice in self:
            if notice.state != 'draft':
                raise UserError(_(
                    'Only a draft notice can be sent to the warehouse: '
                    '%(name)s is %(state)s.',
                    name=notice.name,
                    state=dict(notice._fields['state'].selection).get(
                        notice.state),
                ))
            notice._sn_check_before_confirm()
            notice._sn_confirm()
        self.write({'state': 'confirmed'})
        for notice in self:
            notice._sn_schedule_keeper_activity()
            notice.message_post(body=_(
                'Sent to the warehouse keeper %(keeper)s.',
                keeper=notice.keeper_user_id.display_name,
            ))
        return True

    def action_validate(self):
        """Validate the transfers at the quantities of the notice."""
        if not self.env.user.has_group('stock.group_stock_user'):
            raise UserError(_(
                'Only a warehouse user can validate a notice: the validation '
                'books the transfers it carries.'))
        for notice in self:
            if notice.state != 'confirmed':
                raise UserError(_(
                    'Only a notice sent to the warehouse can be validated: '
                    '%(name)s is %(state)s.',
                    name=notice.name,
                    state=dict(notice._fields['state'].selection).get(
                        notice.state),
                ))
            notice._sn_check_validate()
            pickings = notice._sn_get_pickings()
            if not pickings:
                raise UserError(_(
                    'The notice %(name)s is not linked to a transfer.',
                    name=notice.name,
                ))
            notice._sn_apply_line_quantities(pickings)
            notice._sn_validate_pickings(pickings)
            notice._sn_mark_validated()
        return self.action_print()

    def action_cancel(self):
        """Cancel the notice, and the transfers it has not validated yet."""
        notices = self.filtered(
            lambda notice: notice.state in ('draft', 'confirmed'))
        for notice in self - notices:
            if notice.state == 'validated':
                raise UserError(_(
                    'The validated notice %(name)s cannot be cancelled.',
                    name=notice.name,
                ))
        for notice in notices:
            notice._sn_cancel()
        notices.write({'state': 'cancel'})
        notices.activity_unlink(['mail.mail_activity_data_todo'])
        for notice in notices:
            notice.message_post(body=_('Notice cancelled.'))
        return True

    def action_print(self):
        """Download the consolidated ESC/P sheet for the print bridge."""
        return self._sn_prn_action(self._sn_print_route)

    def action_open_pickings(self):
        """Open the transfers the notice validates."""
        self.ensure_one()
        pickings = self._sn_get_pickings()
        action = self.env['ir.actions.act_window']._for_xml_id(
            'stock.action_picking_tree_all')
        if len(pickings) == 1:
            action.update({
                'res_id': pickings.id,
                'view_mode': 'form',
                'views': [(False, 'form')],
            })
        action['domain'] = [('id', 'in', pickings.ids)]
        action['context'] = {'create': False}
        return action

    # ------------------------------------------------------------------
    # Data of the sheet and of the keeper
    # ------------------------------------------------------------------
    def _sn_get_keeper_name(self):
        """Name printed on the keeper line of the sheet."""
        self.ensure_one()
        return self.sn_prn_keeper_id.name or self.keeper_user_id.name or ''

    def _sn_get_remark(self):
        """Remark printed on the sheet."""
        self.ensure_one()
        return self.sn_prn_note or self.note or ''

    def _sn_get_prn_rows(self):
        """Item rows of the consolidated sheet, implemented by the notice."""
        self.ensure_one()
        raise NotImplementedError()

    # Item rows of the consolidated sheet: the notices that carry a seal set
    # their own count.
    _sn_prn_rows = SN_NOTICE_PRN_ROWS

    def _sn_get_prn_pages(self):
        """Split the item rows into the bands of the continuous form."""
        self.ensure_one()
        rows = self._sn_get_prn_rows()
        rows_per_band = self._sn_prn_rows
        start = range(0, max(len(rows), 1), rows_per_band)
        return [rows[index:index + rows_per_band] for index in start]

    def _sn_schedule_keeper_activity(self):
        """Ask the keeper to validate the notice from their activity list."""
        for notice in self:
            if not notice.keeper_user_id:
                continue
            notice.activity_schedule(
                'mail.mail_activity_data_todo',
                user_id=notice.keeper_user_id.id,
                summary=_('Validate the notice %(name)s', name=notice.name),
                note=_(
                    'The notice %(name)s waits for the warehouse validation.',
                    name=notice.name,
                ),
            )

    def _sn_mark_validated(self):
        """Close the notice once its transfers are done."""
        self.write({
            'state': 'validated',
            'validated_by_id': self.env.user.id,
            'validated_date': fields.Datetime.now(),
        })
        self.activity_unlink(['mail.mail_activity_data_todo'])
        self.message_post(body=_(
            'Validated by %(user)s: the transfers of the notice are done.',
            user=self.env.user.display_name,
        ))
