# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class MrpWorkcenter(models.Model):
    _inherit = 'mrp.workcenter'

    _station_code_company_uniq = models.Constraint(
        'unique (station_code, company_id)',
        'The MES station code must be unique per company.',
    )

    parent_id = fields.Many2one(
        'mrp.workcenter',
        string='Parent Work Center',
        index='btree_not_null',
        ondelete='restrict',
        check_company=True,
    )
    child_ids = fields.One2many(
        'mrp.workcenter',
        'parent_id',
        string='Child Work Centers',
    )
    wc_type = fields.Selection(
        [
            ('workshop', 'Workshop'),
            ('line', 'Production Line'),
            ('station', 'Station / Machine'),
        ],
        string='MES Workcenter Type',
        default='station',
        required=True,
    )
    station_code = fields.Char(
        string='Station Code',
        copy=False,
        index='btree_not_null',
        help='Unique code used by shopfloor terminals and equipment interfaces.',
    )
    current_mo_id = fields.Many2one(
        'mrp.production',
        string='Current Manufacturing Order',
        check_company=True,
        help='Manufacturing order currently running on this line or station.',
    )
    operation_template_ids = fields.Many2many(
        'mes.operation.template',
        'mes_op_template_workcenter_rel',
        'workcenter_id',
        'template_id',
        string='Supported Operation',
        check_company=True,
        help='The single operation this station runs (one operation may run '
             'on several stations). It gates station passes and defaults '
             'report work centers; route nodes never carry business station '
             'rights.',
    )

    @api.constrains('parent_id')
    def _check_parent_id(self):
        if self._has_cycle():
            raise ValidationError(_('You cannot create recursive work center hierarchies.'))

    @api.constrains('operation_template_ids')
    def _check_single_operation(self):
        """One station, one operation: an operation may run on several
        stations, but a station configured with several operations makes
        scan-pass node resolution ambiguous (the resolver picks the first
        route-order match) and splits the station's report attribution."""
        for workcenter in self:
            if len(workcenter.operation_template_ids) > 1:
                #. odoo-python
                raise ValidationError(_(
                    'Work center %s may run only one operation (has %s). '
                    'Split the extra operations onto their own stations.',
                    workcenter.display_name,
                    ', '.join(workcenter.operation_template_ids.mapped('code'))))

    def _mes_check_execution_guards(self, mo, node, qty=1.0, mode='sn_pass', **kwargs):
        """Standard pipeline hook invoked before station pass or batch work report execution.

        Submodules (_inherit) should call super() and raise UserError on station/quality/tooling/EAM locks.
        Supported kwargs: unit, report, report_type, result, is_panel, is_panel_child, now.
        """
        self.ensure_one()
        return True

    def _mes_on_execution_completed(self, mo, node, qty_good=1.0, qty_ng=0.0, qty_scrap=0.0, mode='sn_pass', **kwargs):
        """Standard pipeline hook invoked after station pass or batch work report succeeds.

        Submodules (_inherit) should call super() to update counters, FAI progress, IPQC Andon, etc.
        Supported kwargs: unit, report, report_type, result, is_panel, is_panel_child, now.
        """
        self.ensure_one()
        return True
