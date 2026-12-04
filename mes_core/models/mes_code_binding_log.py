# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, fields, models
from odoo.exceptions import UserError


class MesCodeBindingLog(models.Model):
    _name = 'mes.code.binding.log'
    _description = 'MES 3-Code Binding & Unbinding Audit Log'
    _order = 'event_time desc, id desc'
    _check_company_auto = True

    action = fields.Selection(
        [
            ('bind_nameplate', 'Bind Nameplate SN'),
            ('unbind_nameplate', 'Unbind Nameplate SN'),
            ('bind_package', 'Pack into Box'),
            ('unbind_package', 'Unpack from Box'),
            ('reopen_package', 'Reopen Sealed Package'),
        ],
        string='Action',
        required=True,
        readonly=True,
        index=True,
    )
    unit_id = fields.Many2one(
        'mes.unit',
        string='Unit (Internal SN)',
        index='btree_not_null',
        ondelete='restrict',
        readonly=True,
        check_company=True,
    )
    package_id = fields.Many2one(
        'mes.package',
        string='Package (Box / Pallet)',
        index='btree_not_null',
        ondelete='restrict',
        readonly=True,
        check_company=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        index='btree_not_null',
        readonly=True,
        check_company=True,
    )
    old_value = fields.Char(string='Old Code / Value', readonly=True, index='btree_not_null')
    new_value = fields.Char(string='New Code / Value', readonly=True, index='btree_not_null')
    disposition = fields.Selection(
        [
            ('release', 'Release for Reuse'),
            ('void', 'Void / Destroy'),
        ],
        string='Old Code Disposition',
        readonly=True,
        index='btree_not_null',
    )
    reason = fields.Char(string='Reason / Remarks', readonly=True)
    node_id = fields.Many2one('mes.route.node', string='Process Node', readonly=True)
    workcenter_id = fields.Many2one('mrp.workcenter', string='Work Center', readonly=True)
    operator_id = fields.Many2one(
        'res.users',
        string='Operator',
        default=lambda self: self.env.user,
        required=True,
        readonly=True,
    )
    event_time = fields.Datetime(
        string='Event Time',
        default=fields.Datetime.now,
        required=True,
        readonly=True,
        index=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        required=True,
        readonly=True,
        index=True,
    )

    def write(self, vals):
        raise UserError(_('3-Code binding audit logs are immutable and cannot be modified.'))

    def unlink(self):
        raise UserError(_('3-Code binding audit logs are immutable and cannot be deleted.'))
