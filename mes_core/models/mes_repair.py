# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MesDefectCode(models.Model):
    _name = 'mes.defect.code'
    _description = 'MES Defect Code'
    _order = 'code, id'

    _code_uniq = models.Constraint(
        'unique (code)',
        'Defect code must be unique.',
    )

    code = fields.Char(string='Defect Code', required=True, index=True)
    name = fields.Char(string='Defect Name', required=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        index=True,
        help='Leave empty to share across all companies.',
    )
    category = fields.Selection(
        [
            ('smt', 'SMT'),
            ('dip', 'DIP / Wave Solder'),
            ('fct', 'FCT / Electrical Test'),
            ('assy', 'Final Assembly'),
            ('calib', 'Calibration / Verification'),
            ('cosmetic', 'Cosmetic'),
            ('other', 'Other'),
        ],
        string='Category',
        default='smt',
        required=True,
    )
    active = fields.Boolean(default=True)


class MesRepairOrder(models.Model):
    _name = 'mes.repair.order'
    _description = 'MES Repair Order (Single SN / Batch Dual Mode)'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(
        string='Repair Reference',
        required=True,
        copy=False,
        default=lambda self: _('New'),
        index=True,
    )
    repair_mode = fields.Selection(
        [
            ('single_sn', 'Single Unit SN'),
            ('batch', 'Batch Quantity'),
        ],
        string='Repair Mode',
        default='single_sn',
        required=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        required=True,
        index=True,
        check_company=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        required=True,
        check_company=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    unit_id = fields.Many2one(
        'mes.unit',
        string='Unit SN',
        index='btree_not_null',
        check_company=True,
    )
    released_unit_ids = fields.Many2many(
        'mes.unit',
        'mes_repair_order_released_unit_rel',
        'repair_id',
        'unit_id',
        string='Released Units',
        help='SN units circled by a rework release and sent back to the return '
             'node; voucher of the batch they belong to.',
    )
    trigger_node_id = fields.Many2one(
        'mes.route.node',
        string='Trigger NG Node',
        required=True,
    )
    return_node_id = fields.Many2one(
        'mes.route.node',
        string='Mandatory Return Node',
        help='Node the unit must re-test at after repair completes.',
    )
    defect_code_id = fields.Many2one('mes.defect.code', string='Defect Code')
    designator = fields.Char(string='Fault Designator', help='PCB reference designator, e.g. U1, R12, C5.')
    root_cause = fields.Text(string='Root Cause Analysis')
    action_taken = fields.Text(string='Repair Action Taken')
    replaced_lot_id = fields.Many2one('stock.lot', string='Replacement Component Lot / Reel')
    qty_ng = fields.Float(string='Batch NG Qty', default=1.0)
    qty_repaired = fields.Float(string='Batch Repaired Good Qty', default=0.0)
    qty_scrapped = fields.Float(string='Batch Scrapped Qty', default=0.0)
    technician_id = fields.Many2one('res.users', string='Repair Technician', default=lambda self: self.env.user)
    started_at = fields.Datetime(string='Started At')
    completed_at = fields.Datetime(string='Completed At')
    state = fields.Selection(
        [
            ('draft', 'Waiting Repair'),
            ('in_repair', 'In Repair'),
            ('done', 'Repaired & Returned'),
            ('scrapped', 'Scrapped'),
        ],
        string='Status',
        default='draft',
        required=True,
        tracking=True,
        index=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals['name'] == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('mes.repair.order') or _('New')
        return super().create(vals_list)

    def action_start_repair(self):
        now = fields.Datetime.now()
        for order in self:
            if order.state != 'draft':
                continue
            order.write({
                'state': 'in_repair',
                'started_at': now,
                'technician_id': self.env.user.id,
            })
            if order.unit_id:
                order.unit_id.write({'state': 'in_repair'})

    def action_complete_repair(self):
        now = fields.Datetime.now()
        for order in self:
            if order.state not in ('draft', 'in_repair'):
                raise UserError(_('Repair order %s is already closed.', order.name))
            if order.repair_mode == 'single_sn':
                if not order.unit_id:
                    raise UserError(_('Single-SN repair order %s requires a Unit SN.', order.name))
                max_rework = order.trigger_node_id.max_rework_count
                new_repair_count = order.unit_id.repair_count + 1
                if max_rework and new_repair_count >= max_rework:
                    raise UserError(_(
                        'Unit %(sn)s has reached the maximum rework limit (%(limit)s). '
                        'It cannot return to the line and must be scrapped.',
                        sn=order.unit_id.sn,
                        limit=max_rework,
                    ))
                return_node = order.return_node_id or order.unit_id.return_node_id or order.trigger_node_id
                order.unit_id.write({
                    'state': 'in_progress',
                    'repair_count': new_repair_count,
                    'return_node_id': return_node.id,
                    'allowed_next_node_ids': [fields.Command.set([return_node.id])],
                })
                order.write({
                    'state': 'done',
                    'return_node_id': return_node.id,
                    'completed_at': now,
                    'qty_repaired': 1.0,
                })
            else:
                if order.qty_repaired + order.qty_scrapped <= 0:
                    raise UserError(_('Please enter repaired or scrapped quantity for batch repair %s.', order.name))
                if order.qty_repaired + order.qty_scrapped > order.qty_ng:
                    raise UserError(_(
                        'Repaired + scrapped qty (%(total)s) exceeds batch NG qty (%(ng)s).',
                        total=order.qty_repaired + order.qty_scrapped,
                        ng=order.qty_ng,
                    ))
                return_node = order.return_node_id or (order.unit_id.return_node_id if order.unit_id else False) or order.trigger_node_id
                if order.unit_id:
                    if abs((order.qty_repaired + order.qty_scrapped) - order.unit_id.qty) > 1e-6:
                        raise UserError(_(
                            'For lot repair %(rep)s, repaired (%(repaired)s) + scrapped (%(scrapped)s) '
                            'must equal the lot quantity (%(qty)s).',
                            rep=order.name,
                            repaired=order.qty_repaired,
                            scrapped=order.qty_scrapped,
                            qty=order.unit_id.qty,
                        ))
                    if order.qty_repaired > 0:
                        max_rework = order.trigger_node_id.max_rework_count
                        new_repair_count = order.unit_id.repair_count + 1
                        if max_rework and new_repair_count >= max_rework:
                            raise UserError(_(
                                'Lot %(sn)s has reached the maximum rework limit (%(limit)s). '
                                'It cannot return to the line and must be scrapped.',
                                sn=order.unit_id.sn,
                                limit=max_rework,
                            ))
                        if order.qty_scrapped > 0 and order.qty_scrapped < order.unit_id.qty - 1e-6:
                            scrap_lot = order.unit_id.action_split(order.qty_scrapped)
                            scrap_lot.write({
                                'state': 'scrapped',
                                'allowed_next_node_ids': [fields.Command.clear()],
                            })
                        order.unit_id.write({
                            'state': 'in_progress',
                            'repair_count': new_repair_count,
                            'return_node_id': return_node.id,
                            'allowed_next_node_ids': [fields.Command.set([return_node.id])],
                        })
                    else:
                        order.unit_id.write({
                            'state': 'scrapped',
                            'allowed_next_node_ids': [fields.Command.clear()],
                        })
                order.write({
                    'state': 'done',
                    'return_node_id': return_node.id,
                    'completed_at': now,
                })

    def action_scrap(self):
        now = fields.Datetime.now()
        for order in self:
            if order.state in ('done', 'scrapped'):
                continue
            if order.unit_id:
                order.unit_id.write({
                    'state': 'scrapped',
                    'allowed_next_node_ids': [fields.Command.clear()],
                })
            if order.repair_mode == 'single_sn' and order.unit_id:
                order.write({
                    'state': 'scrapped',
                    'completed_at': now,
                    'qty_scrapped': 1.0,
                })
            else:
                order.write({
                    'state': 'scrapped',
                    'completed_at': now,
                    'qty_scrapped': order.qty_ng,
                })
