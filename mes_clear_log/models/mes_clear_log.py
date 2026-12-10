# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class MesClearLog(models.Model):
    """Append-only audit trail of shopfloor execution traces wiped by
    ``mes.unit.action_clear_pass_records``.

    Rows are only ever created (with ``sudo()``) by that kernel; the ACL grants
    MES Managers read-only access, so no regular user can write or delete an
    audit entry.
    """
    _name = 'mes.clear.log'
    _description = 'MES Pass Record Clear Audit Log'
    _order = 'clear_time desc, id desc'
    _check_company_auto = True

    user_id = fields.Many2one(
        'res.users',
        string='Cleared By',
        required=True,
        default=lambda self: self.env.user,
        index=True,
    )
    clear_time = fields.Datetime(
        string='Clear Time',
        default=fields.Datetime.now,
        required=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        readonly=True,
        index='btree_not_null',
        ondelete='set null',
        check_company=True,
    )
    unit_count = fields.Integer(string='Units', readonly=True, default=1)
    repair_order_count = fields.Integer(string='Repair Orders Deleted', readonly=True)
    test_record_count = fields.Integer(string='Test Records Deleted', readonly=True)
    pass_log_count = fields.Integer(string='Pass Logs Deleted', readonly=True)
    sn_snapshot = fields.Text(string='Cleared SNs', readonly=True)
    note = fields.Text(string='Note')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
