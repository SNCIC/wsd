# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .mes_label_template import _format_label_qty, RAW_ENGINES


class MesLabelPrintLog(models.Model):
    _name = 'mes.label.print.log'
    _description = 'MES Label Print & Reprint Approval Log'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _rec_name = 'barcode_val'
    _check_company_auto = True

    template_id = fields.Many2one(
        'mes.label.template',
        string='Label Template',
        required=True,
        ondelete='restrict',
        index=True,
        check_company=True,
    )
    scene = fields.Selection(
        related='template_id.scene',
        store=True,
        index=True,
    )
    engine = fields.Selection(
        related='template_id.engine',
        store=True,
    )
    barcode_val = fields.Char(
        string='Barcode Value',
        required=True,
        index=True,
        copy=False,
    )
    unit_id = fields.Many2one(
        'mes.unit',
        string='Tracked Unit',
        index='btree_not_null',
        check_company=True,
    )
    package_id = fields.Many2one(
        'mes.package',
        string='Package',
        index='btree_not_null',
        check_company=True,
    )
    lot_id = fields.Many2one(
        'stock.lot',
        string='Lot / Reel',
        index='btree_not_null',
        check_company=True,
    )
    move_line_id = fields.Many2one(
        'stock.move.line',
        string='Stock Move Line',
        index='btree_not_null',
        check_company=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        index='btree_not_null',
        check_company=True,
    )
    print_qty = fields.Float(
        string='Printed Label Qty',
        readonly=True,
        help='Label quantity explicitly requested on the PDA workshop print screens '
             '(finished goods receipt / raw material reprint).',
    )
    print_seq = fields.Integer(string='Print Sequence', default=1, readonly=True)
    is_reprint = fields.Boolean(string='Is Reprint', default=False, readonly=True, index=True)
    qty = fields.Float(
        string='Label Qty',
        readonly=True,
        digits='Product Unit',
        help='Material quantity rendered on the label (the {{ qty }} template variable), '
             'e.g. the partial reel/box quantity chosen on the PDA quick print screen.',
    )
    copies = fields.Integer(
        string='Copies',
        default=1,
        readonly=True,
        help='Number of label copies printed in this print job.',
    )
    state = fields.Selection(
        [
            ('pending_approval', 'Pending Approval'),
            ('approved', 'Approved'),
            ('rejected', 'Rejected'),
            ('printed', 'Printed'),
        ],
        string='Status',
        default='pending_approval',
        required=True,
        index=True,
        tracking=True,
    )
    reprint_reason = fields.Selection(
        [
            ('damaged', 'Label Damaged'),
            ('blurry', 'Blurry / Unreadable Print'),
            ('lost', 'Label Lost'),
            ('peeled', 'Label Peeled Off'),
            ('customer_change', 'Customer Requirement Change'),
            ('other', 'Other'),
        ],
        string='Reprint Reason',
        tracking=True,
    )
    reprint_note = fields.Char(string='Reprint Remark')
    requested_by = fields.Many2one(
        'res.users',
        string='Requested By',
        default=lambda self: self.env.user,
        readonly=True,
    )
    requested_at = fields.Datetime(
        string='Requested At',
        default=fields.Datetime.now,
        readonly=True,
    )
    approved_by = fields.Many2one('res.users', string='Approved By', readonly=True, tracking=True)
    approved_at = fields.Datetime(string='Approved At', readonly=True)
    printed_by = fields.Many2one('res.users', string='Printed By', readonly=True)
    printed_at = fields.Datetime(string='Printed At', readonly=True)
    zpl_output = fields.Text(string='Rendered ZPL Output', readonly=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    _APPROVAL_STATES = ('approved', 'rejected')
    _APPROVAL_FIELDS = ('approved_by', 'approved_at')

    def _check_approval_tamper(self, vals, is_write=False):
        """Block non-managers from forging approval state/fields via direct create/write RPC.

        Internal flows that legitimately need this run as manager (action_approve /
        action_reject, guarded by _check_approver_rights) or in an explicit sudo env.
        """
        if self.env.su or self.env.user.has_group('mes_core.mes_core_group_manager'):
            return
        tampered_field = (
            any(f in vals for f in self._APPROVAL_FIELDS)
            if is_write
            else any(vals.get(f) for f in self._APPROVAL_FIELDS)
        )
        if vals.get('state') in self._APPROVAL_STATES or tampered_field:
            raise AccessError(_('Only MES Administrators / Supervisors can set approval status or approval fields.'))

    @api.model
    def _prepare_create_values(self, vals_list):
        vals_list = super()._prepare_create_values(vals_list)
        for vals in vals_list:
            self._check_approval_tamper(vals, is_write=False)
        return vals_list

    def write(self, vals):
        self._check_approval_tamper(vals, is_write=True)
        return super().write(vals)

    @api.model
    def action_request_reprint(
        self,
        template,
        barcode_val,
        reprint_reason,
        reprint_note=False,
        unit=False,
        package=False,
        lot=False,
    ):
        """Create a controlled reprint approval request for an already-printed barcode."""
        clean_barcode = (barcode_val or '').strip()
        if not clean_barcode:
            raise UserError(_('Barcode value is required for a reprint request.'))
        if not reprint_reason:
            raise UserError(_('A reprint reason is mandatory to request a label reprint.'))

        prior_count = self.search_count([
            ('barcode_val', '=', clean_barcode),
            ('scene', '=', template.scene),
            ('state', '=', 'printed'),
            ('company_id', '=', template.company_id.id),
        ])
        if prior_count == 0:
            raise UserError(_(
                'Barcode %s has not been printed yet; perform an initial print instead of a reprint request.',
                clean_barcode,
            ))

        return self.create({
            'template_id': template.id,
            'barcode_val': clean_barcode,
            'unit_id': unit.id if unit else False,
            'package_id': package.id if package else False,
            'lot_id': lot.id if lot else False,
            'print_seq': prior_count + 1,
            'is_reprint': True,
            'state': 'pending_approval',
            'reprint_reason': reprint_reason,
            'reprint_note': reprint_note or False,
            'requested_by': self.env.user.id,
            'requested_at': fields.Datetime.now(),
            'company_id': template.company_id.id,
        })

    def _check_approver_rights(self):
        if not self.env.user.has_group('mes_core.mes_core_group_manager'):
            raise AccessError(_('Only MES Administrators / Supervisors can approve or reject label reprints.'))

    def action_approve(self):
        """Supervisor approves a pending reprint request."""
        self._check_approver_rights()
        now = fields.Datetime.now()
        for log in self:
            if log.state != 'pending_approval':
                raise UserError(_('Only pending reprint requests can be approved (current state: %s).', log.state))
            if not log.reprint_reason:
                raise UserError(_('A reprint reason must be specified before approval.'))
            log.write({
                'state': 'approved',
                'approved_by': self.env.user.id,
                'approved_at': now,
            })
        return True

    def action_reject(self, note=False):
        """Supervisor rejects a pending reprint request."""
        self._check_approver_rights()
        now = fields.Datetime.now()
        for log in self:
            if log.state != 'pending_approval':
                raise UserError(_('Only pending reprint requests can be rejected (current state: %s).', log.state))
            vals = {
                'state': 'rejected',
                'approved_by': self.env.user.id,
                'approved_at': now,
            }
            if note:
                vals['reprint_note'] = note
            log.write(vals)
        return True

    def action_execute_reprint(self, values=None, qty=False, copies=1):
        """Execute a supervisor-approved reprint exactly once and record full audit trail."""
        self.ensure_one()
        if self.state != 'approved':
            raise UserError(_(
                'Reprint cannot be executed in state %(state)s. Supervisor approval is required.',
                state=self.state,
            ))

        try:
            copies_int = int(copies)
        except (TypeError, ValueError):
            copies_int = 1
        if copies_int < 1:
            raise UserError(_('The number of label copies must be a positive integer.'))

        render_values = dict(values or {})
        if qty is not False and qty is not None and 'qty' not in render_values:
            render_values['qty'] = _format_label_qty(qty)

        prior_count = self.search_count([
            ('barcode_val', '=', self.barcode_val),
            ('scene', '=', self.scene),
            ('state', '=', 'printed'),
            ('company_id', '=', self.company_id.id),
        ])

        zpl_output = False
        cpcl_json_commands = False
        if self.template_id.engine in RAW_ENGINES:
            single_output = self.template_id.render_zpl(
                values=render_values,
                unit=self.unit_id,
                package=self.package_id,
                lot=self.lot_id,
                barcode_val=self.barcode_val,
            )
            zpl_output = single_output * copies_int if copies_int > 1 else single_output
            # Vendor PrintServer CPCL-JSON payload for the PDA channel: the
            # renderer repeats the body for multi-copy jobs itself, so build
            # it from the single-copy output (copies ride on INIT when the
            # body uses the {{ copies }} placeholder).
            if self.template_id.engine == 'cpcl' and single_output:
                cpcl_json_commands = self.template_id._translate_cpcl_body_to_json(
                    single_output)

        if qty is not False and qty is not None:
            try:
                logged_qty = float(qty)
            except (TypeError, ValueError):
                logged_qty = self.qty
        else:
            logged_qty = self.qty

        self.write({
            'state': 'printed',
            'print_seq': prior_count + 1,
            'qty': logged_qty,
            'copies': copies_int,
            'printed_by': self.env.user.id,
            'printed_at': fields.Datetime.now(),
            'zpl_output': zpl_output,
        })

        report_action = False
        if self.template_id.engine == 'qweb':
            report_action = self.template_id._get_qweb_report().report_action(self)

        return {
            'log_id': self.id,
            'barcode_val': self.barcode_val,
            'print_seq': self.print_seq,
            'is_reprint': True,
            'engine': self.template_id.engine,
            'qty': self.qty,
            'copies': copies_int,
            'zpl_output': zpl_output,
            'raw_command': zpl_output,
            'cpcl_json_commands': cpcl_json_commands,
            'report_action': report_action,
            'approved_by': self.approved_by.id,
            'reprint_reason': self.reprint_reason,
        }

    def action_print_qweb_report(self):
        self.ensure_one()
        return self.template_id._get_qweb_report().report_action(self)
