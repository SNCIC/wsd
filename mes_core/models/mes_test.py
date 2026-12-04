# Part of Odoo. See LICENSE file for full copyright and licensing details.

import json
import math

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MesTestRecord(models.Model):
    _name = 'mes.test.record'
    _description = 'MES Equipment Test Record'
    _order = 'start_time desc, id desc'
    _check_company_auto = True

    pass_log_id = fields.Many2one(
        'mes.pass.log',
        string='Pass Log',
        ondelete='set null',
        index='btree_not_null',
    )
    unit_id = fields.Many2one(
        'mes.unit',
        string='Unit',
        required=True,
        index=True,
        ondelete='cascade',
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        related='unit_id.mo_id',
        store=True,
        index=True,
    )
    node_id = fields.Many2one(
        'mes.route.node',
        string='Test Node',
        required=True,
        index=True,
    )
    equipment_code = fields.Char(string='Equipment Code', index='btree_not_null')
    channel_no = fields.Char(string='Channel / Slot No.', index='btree_not_null')
    result = fields.Selection(
        [
            ('pass', 'PASS'),
            ('fail', 'FAIL'),
        ],
        string='Test Result',
        required=True,
        index=True,
    )
    start_time = fields.Datetime(string='Start Time', default=fields.Datetime.now, required=True)
    end_time = fields.Datetime(string='End Time', default=fields.Datetime.now)
    duration_sec = fields.Float(
        string='Duration (sec)',
        compute='_compute_duration_sec',
        store=True,
    )
    raw_json = fields.Text(string='Raw Equipment Payload')
    item_ids = fields.One2many('mes.test.item', 'test_record_id', string='Test Items')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.depends('start_time', 'end_time')
    def _compute_duration_sec(self):
        for rec in self:
            if rec.start_time and rec.end_time:
                rec.duration_sec = max(0.0, (rec.end_time - rec.start_time).total_seconds())
            else:
                rec.duration_sec = 0.0

    @api.model
    def create_from_pass(self, pass_log, items=None, equipment_code=False, channel_no=False, raw_payload=None):
        """Create a structured test record and its test items from a pass log."""
        if items is not None and not isinstance(items, list):
            raise UserError(_('Test items must be a list.'))
        item_commands = []
        for idx, item in enumerate(items or []):
            if not isinstance(item, dict):
                raise UserError(_('Each test item must be an object (index %s).', idx))
            item_result = item.get('result', item.get('item_result', 'pass'))
            if item_result is None:
                item_result = 'pass'
            if not isinstance(item_result, str) or item_result.strip().lower() not in ('pass', 'fail'):
                raise UserError(_('Invalid item result at index %s.', idx))
            numeric_vals = {}
            for field_name, keys in (
                ('standard_val', ('standard_val',)),
                ('lower_limit', ('lower', 'lower_limit')),
                ('upper_limit', ('upper', 'upper_limit')),
                ('measured_val', ('value', 'measured_val')),
            ):
                raw_num = next((item[k] for k in keys if k in item and item[k] is not None), 0.0)
                if isinstance(raw_num, bool) or not isinstance(raw_num, (int, float)) or not math.isfinite(raw_num):
                    raise UserError(_('Invalid numeric value for %s at index %s.', field_name, idx))
                numeric_vals[field_name] = float(raw_num)
            item_code = item.get('code') or item.get('item_code') or 'ITEM'
            item_name = item.get('name') or item.get('item_name') or ''
            uom = item.get('uom') or ''
            measured_text = item.get('measured_text') or False
            if not isinstance(item_code, str) or not isinstance(item_name, str) or not isinstance(uom, str):
                raise UserError(_('Invalid string field in test item at index %s.', idx))
            if measured_text is not False and not isinstance(measured_text, str):
                raise UserError(_('Invalid measured_text in test item at index %s.', idx))
            item_commands.append(fields.Command.create({
                'item_code': item_code,
                'item_name': item_name,
                'standard_val': numeric_vals['standard_val'],
                'lower_limit': numeric_vals['lower_limit'],
                'upper_limit': numeric_vals['upper_limit'],
                'measured_val': numeric_vals['measured_val'],
                'measured_text': measured_text,
                'uom': uom,
                'item_result': item_result.strip().lower(),
            }))
        return self.create({
            'pass_log_id': pass_log.id,
            'unit_id': pass_log.unit_id.id,
            'node_id': pass_log.node_id.id,
            'equipment_code': equipment_code or pass_log.workcenter_id.station_code or pass_log.workcenter_id.name,
            'channel_no': channel_no or False,
            'result': pass_log.result,
            'start_time': pass_log.pass_time,
            'end_time': pass_log.pass_time,
            'raw_json': json.dumps(raw_payload, ensure_ascii=False) if raw_payload else False,
            'item_ids': item_commands,
            'company_id': pass_log.company_id.id,
        })


class MesTestItem(models.Model):
    _name = 'mes.test.item'
    _description = 'MES Test Measurement Item'
    _order = 'id'

    test_record_id = fields.Many2one(
        'mes.test.record',
        string='Test Record',
        required=True,
        ondelete='cascade',
        index=True,
    )
    item_code = fields.Char(string='Item Code', required=True, index=True)
    item_name = fields.Char(string='Item Name')
    standard_val = fields.Float(string='Standard Value', digits=(16, 4))
    lower_limit = fields.Float(string='Lower Limit', digits=(16, 4))
    upper_limit = fields.Float(string='Upper Limit', digits=(16, 4))
    measured_val = fields.Float(string='Measured Value', digits=(16, 4))
    measured_text = fields.Char(string='Measured Text')
    uom = fields.Char(string='Unit')
    item_result = fields.Selection(
        [
            ('pass', 'PASS'),
            ('fail', 'FAIL'),
        ],
        string='Result',
        default='pass',
        required=True,
    )
