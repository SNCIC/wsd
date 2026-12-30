# Part of Odoo. See LICENSE file for full copyright and licensing details.

import hmac
import json
import math
import secrets
from datetime import timedelta

import psycopg2

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class MesIotDevice(models.Model):
    _name = 'mes.iot.device'
    _description = 'MES IoT Edge Device / Gateway'
    _order = 'code, id'
    _check_company_auto = True

    _code_company_uniq = models.Constraint(
        'unique (code, company_id)',
        'The IoT device code must be unique per company.',
    )

    name = fields.Char(string='Device Name', required=True)
    code = fields.Char(string='Device Code', required=True, copy=False, index=True)
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center / Station',
        required=True,
        index=True,
        check_company=True,
    )
    default_node_id = fields.Many2one(
        'mes.route.node',
        string='Default Process Node',
        help='Fallback process node when the device payload omits node_code/node_id.',
    )
    protocol = fields.Selection(
        [
            ('http_rest', 'HTTP REST / Edge Agent'),
            ('file_watch', 'AOI/SPI File Watcher'),
            ('serial', 'RS232/RS485 Serial'),
            ('tcp_plc', 'TCP Socket / Modbus / OPC-UA'),
        ],
        string='Protocol',
        default='http_rest',
        required=True,
    )
    api_token = fields.Char(
        string='API Token',
        copy=False,
        groups='mes_core.mes_core_group_manager',
        default=lambda self: secrets.token_urlsafe(32),
        help='Secret bearer token for authenticating device REST API requests.',
    )
    active = fields.Boolean(string='Active', default=True)
    heartbeat_timeout_sec = fields.Integer(
        string='Heartbeat Timeout (sec)',
        default=90,
        required=True,
        help='Device is marked offline if no heartbeat arrives within this interval.',
    )
    last_heartbeat = fields.Datetime(string='Last Heartbeat', readonly=True, index=True)
    last_ip = fields.Char(string='Last IP Address', readonly=True)
    firmware_version = fields.Char(string='Firmware / Agent Version')
    state = fields.Selection(
        [
            ('offline', 'Offline'),
            ('online', 'Online'),
            ('locked', 'Locked / Hold'),
        ],
        string='Connection State',
        default='offline',
        required=True,
        index=True,
    )
    manual_lock = fields.Boolean(
        string='Manual Hardware Lock',
        default=False,
        help='When enabled, every API response returns LOCK to halt this device.',
    )
    manual_lock_reason = fields.Char(string='Manual Lock Reason')
    last_control_command = fields.Selection(
        [
            ('OK', 'OK (Proceed)'),
            ('HOLD', 'HOLD (Pause / Alert)'),
            ('LOCK', 'LOCK (Hard Stop)'),
        ],
        string='Last Control Command',
        default='OK',
        readonly=True,
    )
    api_log_ids = fields.One2many('mes.iot.api.log', 'device_id', string='API Audit Logs')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.constrains('heartbeat_timeout_sec')
    def _check_heartbeat_timeout(self):
        for rec in self:
            if rec.heartbeat_timeout_sec <= 0:
                raise ValidationError(_('Heartbeat timeout must be greater than zero seconds.'))

    def action_regenerate_token(self):
        for rec in self:
            rec.api_token = secrets.token_urlsafe(32)
        return True

    def action_set_manual_lock(self):
        self.write({
            'manual_lock': True,
            'state': 'locked',
            'last_control_command': 'LOCK',
        })
        return True

    def action_clear_manual_lock(self):
        for rec in self:
            cmd, _reason = rec._compute_control_command(ignore_manual=True)
            rec.write({
                'manual_lock': False,
                'manual_lock_reason': False,
                'last_control_command': cmd,
                'state': 'locked' if cmd == 'LOCK' else ('online' if rec.last_heartbeat else 'offline'),
            })
        return True

    @api.model
    def _authenticate_token(self, device_code, token):
        """Authenticate an IoT device by code and secret token using constant-time comparison."""
        if not device_code or not token:
            return self.browse()
        # Narrowly scoped sudo: device endpoints authenticate via device token without Odoo session.
        candidates = self.sudo().search([
            ('code', '=', str(device_code).strip()),
            ('active', '=', True),
        ])
        token_str = str(token).strip()
        for device in candidates:
            stored = device.api_token or ''
            if stored and hmac.compare_digest(stored, token_str):
                return device
        return self.browse()

    def _compute_control_command(self, pass_error=False, ignore_manual=False):
        """Determine reverse hardware control command (OK / HOLD / LOCK) for this device."""
        self.ensure_one()
        wc = self.workcenter_id
        if not ignore_manual and self.manual_lock:
            return 'LOCK', self.manual_lock_reason or _('Device manually locked.')
        if wc.locked_by_quality:
            return 'LOCK', wc.quality_lock_reason or _('Work center locked by Quality Andon.')
        if wc.fai_status == 'failed':
            return 'LOCK', _('Work center FAI failed.')
        # Narrowly scoped sudo: device endpoints have no Odoo session; the
        # window limit lives on the linked FAI order (from its SIP).
        if wc.fai_status == 'pending' and wc.fai_pass_count >= (wc.sudo().fai_inspection_id.total_qty or 3):
            return 'HOLD', _('FAI sign-off required before mass production.')
        if pass_error:
            return 'HOLD', str(pass_error)
        return 'OK', 'Proceed'

    def _check_node_company(self, node):
        """Reject nodes whose routing belongs to another company than this device."""
        self.ensure_one()
        route_company = node.sudo().route_id.company_id
        if route_company and route_company != self.company_id:
            raise UserError(_('Process node does not belong to the device company.'))
        return node

    def _resolve_node_from_payload(self, payload):
        self.ensure_one()
        node_model = self.env['mes.route.node'].sudo()
        node_id = payload.get('node_id')
        if node_id and not isinstance(node_id, bool):
            try:
                node = node_model.browse(int(node_id))
                if node.exists():
                    return self._check_node_company(node)
            except (TypeError, ValueError, OverflowError):
                pass
        node_code = payload.get('node_code')
        node_code = node_code.strip() if isinstance(node_code, str) else ''
        if node_code:
            allowed = node_model.search([
                ('code', '=', node_code),
                ('route_id.company_id', 'in', [False, self.company_id.id]),
            ], limit=1)
            if allowed:
                return allowed
            foreign = node_model.search([('code', '=', node_code)], limit=1)
            if foreign:
                self._check_node_company(foreign)
        if self.default_node_id:
            return self._check_node_company(self.default_node_id)
        raise UserError(_('Process node is required (provide node_code, node_id, or configure default_node_id).'))

    MAX_TEST_ITEMS = 200

    @api.model
    def _validate_test_items(self, raw_items):
        """Return an error message when test_result items are malformed, else False."""
        if raw_items is None:
            return False
        if not isinstance(raw_items, list):
            return _('Field items must be a JSON array.')
        if len(raw_items) > self.MAX_TEST_ITEMS:
            return _('Too many items (max %s).', self.MAX_TEST_ITEMS)
        number_types = (int, float)
        for idx, item in enumerate(raw_items):
            if not isinstance(item, dict):
                return _('items[%s] must be an object.', idx)
            for key in ('code', 'item_code', 'name', 'item_name', 'uom', 'measured_text', 'result', 'item_result'):
                val = item.get(key)
                if val is not None and not isinstance(val, str):
                    return _('items[%s].%s must be a string.', idx, key)
            for key in ('result', 'item_result'):
                if item.get(key) is not None and item[key].strip().lower() not in ('pass', 'fail'):
                    return _('items[%s].%s must be "pass" or "fail".', idx, key)
            for key in ('standard_val', 'lower', 'lower_limit', 'upper', 'upper_limit', 'value', 'measured_val'):
                val = item.get(key)
                if val is not None and (isinstance(val, bool) or not isinstance(val, number_types) or not math.isfinite(val)):
                    return _('items[%s].%s must be a number.', idx, key)
        return False

    def _resolve_defect_from_payload(self, payload):
        defect_model = self.env['mes.defect.code']
        defect_id = payload.get('defect_code_id')
        if defect_id:
            try:
                defect = defect_model.browse(int(defect_id))
                if defect.exists():
                    return defect
            except (TypeError, ValueError):
                pass
        defect_code = (payload.get('defect_code') or '').strip()
        if defect_code:
            defect = defect_model.search([('code', '=', defect_code)], limit=1)
            if defect:
                return defect
        return False

    def _find_api_log(self, endpoint, request_id):
        return self.env['mes.iot.api.log'].sudo().search([
            ('device_id', '=', self.id),
            ('endpoint', '=', endpoint),
            ('request_id', '=', request_id),
        ], limit=1)

    def _replay_api_log(self, endpoint, request_id):
        log = self._find_api_log(endpoint, request_id)
        if log and log.response_payload:
            cached = json.loads(log.response_payload)
            cached['idempotent_replay'] = True
            return cached, log.http_status or 200
        return None

    def _process_heartbeat(self, payload=None, remote_ip=False):
        """Record device heartbeat, update online/locked state, and return reverse control command."""
        self.ensure_one()
        payload = payload if isinstance(payload, dict) else {}
        raw_rid = payload.get('request_id') or payload.get('event_id') or ''
        request_id = (raw_rid.strip() if isinstance(raw_rid, str) else str(raw_rid).strip()) or False
        if request_id:
            replay = self._replay_api_log('heartbeat', request_id)
            if replay:
                return replay[0]
        try:
            with self.env.cr.savepoint():
                return self._do_heartbeat(payload, remote_ip, request_id)
        except psycopg2.IntegrityError:
            replay = self._replay_api_log('heartbeat', request_id) if request_id else None
            if replay:
                return replay[0]
            raise

    def _do_heartbeat(self, payload, remote_ip, request_id):
        now = fields.Datetime.now()
        cmd, reason = self._compute_control_command()
        vals = {
            'last_heartbeat': now,
            'last_control_command': cmd,
            'state': 'locked' if cmd == 'LOCK' else 'online',
        }
        if remote_ip:
            vals['last_ip'] = remote_ip
        firmware = payload.get('firmware_version')
        if isinstance(firmware, str) and firmware.strip():
            vals['firmware_version'] = firmware.strip()[:64]
        self.write(vals)

        response = {
            'ok': True,
            'device_code': self.code,
            'workcenter_code': self.workcenter_id.station_code or self.workcenter_id.name,
            'state': self.state,
            'control_command': cmd,
            'control_reason': reason,
            'workcenter_locked': bool(self.workcenter_id.locked_by_quality),
            'server_time': fields.Datetime.to_string(now),
        }
        log = self.env['mes.iot.api.log'].create({
            'device_id': self.id,
            'endpoint': 'heartbeat',
            'request_id': request_id,
            'status': 'ok',
            'control_command': cmd,
            'http_status': 200,
            'request_payload': json.dumps(payload, ensure_ascii=False),
            'response_payload': json.dumps(response, ensure_ascii=False),
            'remote_ip': remote_ip or False,
            'company_id': self.company_id.id,
        })
        log.flush_recordset()
        return response

    def _process_idempotent_api(self, endpoint, payload, remote_ip=False):
        """Execute /api/mes/v1/pass or /api/mes/v1/test_result with request_id idempotency."""
        self.ensure_one()
        if endpoint not in ('pass', 'test_result'):
            raise UserError(_('Unsupported endpoint: %s', endpoint))
        payload = payload if isinstance(payload, dict) else {}
        raw_rid = payload.get('request_id') or payload.get('event_id') or ''
        request_id = (raw_rid.strip() if isinstance(raw_rid, str) else str(raw_rid)).strip()
        if not request_id:
            return {
                'ok': False,
                'error': _('Missing required field: request_id.'),
                'control_command': 'HOLD',
                'control_reason': _('Missing request_id.'),
            }, 400

        replay = self._replay_api_log(endpoint, request_id)
        if replay:
            return replay

        if endpoint == 'test_result':
            items_error = self._validate_test_items(payload.get('items'))
            if items_error:
                return {
                    'ok': False,
                    'error': items_error,
                    'request_id': request_id,
                    'control_command': 'HOLD',
                    'control_reason': items_error,
                }, 400

        try:
            with self.env.cr.savepoint():
                return self._execute_api(endpoint, payload, request_id, remote_ip)
        except (UserError, ValidationError) as exc:
            # Business rejection: savepoint already rolled back any half-written data.
            error_msg = str(exc)
        except psycopg2.IntegrityError:
            replay = self._replay_api_log(endpoint, request_id)
            if replay:
                return replay
            raise

        try:
            with self.env.cr.savepoint():
                return self._log_rejected(endpoint, payload, request_id, remote_ip, error_msg)
        except psycopg2.IntegrityError:
            replay = self._replay_api_log(endpoint, request_id)
            if replay:
                return replay
            raise

    def _log_rejected(self, endpoint, payload, request_id, remote_ip, error_msg):
        now = fields.Datetime.now()
        sn = str(payload.get('sn') or '').strip()
        cmd, reason = self._compute_control_command(pass_error=error_msg)
        response = {
            'ok': False,
            'idempotent_replay': False,
            'request_id': request_id,
            'device_code': self.code,
            'error': error_msg,
            'control_command': cmd,
            'control_reason': reason,
            'workcenter_locked': bool(self.workcenter_id.locked_by_quality),
        }
        self._write_api_result(endpoint, payload, request_id, remote_ip, now, sn, response, 'rejected', 200, error_msg)
        return response, 200

    def _write_api_result(self, endpoint, payload, request_id, remote_ip, now, sn, response, log_status, http_status, error_msg):
        self.write({
            'last_heartbeat': now,
            'last_ip': remote_ip or self.last_ip,
            'last_control_command': response['control_command'],
            'state': 'locked' if response['control_command'] == 'LOCK' else 'online',
        })
        log = self.env['mes.iot.api.log'].create({
            'device_id': self.id,
            'endpoint': endpoint,
            'request_id': request_id,
            'sn': sn or False,
            'status': log_status,
            'control_command': response['control_command'],
            'http_status': http_status,
            'request_payload': json.dumps(payload, ensure_ascii=False),
            'response_payload': json.dumps(response, ensure_ascii=False),
            'error_message': error_msg,
            'remote_ip': remote_ip or False,
            'company_id': self.company_id.id,
        })
        log.flush_recordset()

    def _execute_api(self, endpoint, payload, request_id, remote_ip):
        now = fields.Datetime.now()
        sn = str(payload.get('sn') or '').strip()
        result_val = str(payload.get('result') or 'pass').strip().lower()
        note = payload.get('note') if isinstance(payload.get('note'), str) else False
        aging_action = payload.get('aging_action') if isinstance(payload.get('aging_action'), str) else False

        if self.manual_lock:
            raise UserError(self.manual_lock_reason or _('Device is manually locked.'))
        if not sn:
            raise UserError(_('Serial number (sn) is required.'))
        unit = self.env['mes.unit'].search([
            ('sn', '=', sn),
            ('company_id', '=', self.company_id.id),
        ], limit=1)
        if not unit:
            raise UserError(_('Serial number %s does not exist.', sn))

        node = self._resolve_node_from_payload(payload)
        defect_code = self._resolve_defect_from_payload(payload)

        test_items = None
        equipment_code = False
        channel_no = False
        if endpoint == 'test_result':
            test_items = payload.get('items') or []
            equipment_code = str(payload.get('equipment_code') or self.code).strip()
            channel_no = str(payload.get('channel_no') or '').strip() or False

        pass_res = unit.action_pass(
            node=node,
            workcenter=self.workcenter_id,
            result=result_val,
            defect_code=defect_code,
            aging_action=aging_action or False,
            test_items=test_items,
            equipment_code=equipment_code,
            channel_no=channel_no,
            note=note,
        )

        # Store full raw payload on the created test record for auditability
        if endpoint == 'test_result' and pass_res.get('test_record_id'):
            test_rec = self.env['mes.test.record'].browse(pass_res['test_record_id'])
            if test_rec.exists():
                test_rec.write({'raw_json': json.dumps(payload, ensure_ascii=False)})

        # Re-evaluate reverse control command after pass (e.g. 3 consecutive NG just locked the line)
        cmd, reason = self._compute_control_command()
        response = {
            'ok': True,
            'idempotent_replay': False,
            'request_id': request_id,
            'device_code': self.code,
            'control_command': cmd,
            'control_reason': reason,
            'workcenter_locked': bool(self.workcenter_id.locked_by_quality),
            'data': pass_res,
        }
        self._write_api_result(endpoint, payload, request_id, remote_ip, now, sn, response, 'ok', 200, False)
        return response, 200

    def _process_pack_api(self, payload, remote_ip=None):
        """Minimalist edge packing API: {box_code, sn/sns, workcenter/station_code}.

        Single atomic transaction (rollback all on any failure):
        1. Pass each SN through standard action_pass (anti-skip, pass log, advance to done).
        2. Auto-create package if absent, or append SNs to existing package (forbid duplicate SN).
        3. Auto-seal when full; partial/tail boxes stay valid without blocking inbound or query.
        """
        self.ensure_one()
        now = fields.Datetime.now()
        self.sudo().write({
            'last_heartbeat': now,
            'last_ip': remote_ip or self.last_ip,
            'state': 'online',
        })
        cmd, reason = self._compute_control_command()
        if cmd in ('LOCK', 'HOLD'):
            return {
                'ok': False,
                'error': reason,
                'control_command': cmd,
                'device_code': self.code,
            }, 409

        box_code = (payload.get('box_code') or payload.get('package_code') or '').strip()
        if not box_code:
            return {'ok': False, 'error': 'box_code is required.', 'control_command': 'HOLD'}, 400

        # Accept single `sn` or list `sns` / `units`
        raw_sns = payload.get('sns') or payload.get('units')
        if raw_sns is None and payload.get('sn'):
            raw_sns = [payload.get('sn')]
        if isinstance(raw_sns, str):
            raw_sns = [raw_sns]
        if not isinstance(raw_sns, list) or not raw_sns:
            return {'ok': False, 'error': 'sn or sns is required.', 'control_command': 'HOLD'}, 400

        # Resolve packing workcenter (payload workcenter_id / station_code -> device workcenter)
        workcenter = self.workcenter_id
        wc_ref = payload.get('workcenter_id') or payload.get('station_code') or payload.get('workcenter_code')
        if wc_ref:
            wc_model = self.env['mrp.workcenter'].sudo()
            if isinstance(wc_ref, int) and not isinstance(wc_ref, bool):
                wc = wc_model.browse(wc_ref).exists()
            else:
                token = str(wc_ref).strip()
                wc = wc_model.search([
                    '|', ('station_code', '=', token), ('name', '=', token),
                    ('company_id', 'in', [self.company_id.id, False]),
                ], limit=1)
            if not wc:
                return {'ok': False, 'error': f'Work center "{wc_ref}" not found.', 'control_command': 'HOLD'}, 404
            workcenter = wc

        # Resolve units and prevent duplicate SNs in the same request
        unit_model = self.env['mes.unit'].sudo()
        items = []
        seen_unit_ids = set()
        for entry in raw_sns:
            if isinstance(entry, str):
                code = entry.strip()
                ext_sn = False
            elif isinstance(entry, dict):
                code = (entry.get('sn') or entry.get('external_sn') or '').strip()
                ext_sn = (entry.get('external_sn') or '').strip() or False
            else:
                return {'ok': False, 'error': 'Each item in sns must be a string or object.', 'control_command': 'HOLD'}, 400
            if not code:
                return {'ok': False, 'error': 'Empty SN in request.', 'control_command': 'HOLD'}, 400
            unit = unit_model._find_unit_by_barcode(code)
            if not unit or unit.company_id != self.company_id:
                return {'ok': False, 'error': f'Unit "{code}" not found.', 'control_command': 'HOLD'}, 404
            if unit.id in seen_unit_ids:
                return {'ok': False, 'error': f'Duplicate SN "{unit.sn}" in request.', 'control_command': 'HOLD'}, 400
            seen_unit_ids.add(unit.id)
            items.append((unit, ext_sn))

        mo = items[0][0].mo_id

        # Resolve packing process node (payload -> device default -> MO route pack node)
        pack_node = self.env['mes.route.node']
        try:
            if payload.get('node_id') or payload.get('node_code') or self.default_node_id:
                pack_node = self._resolve_node_from_payload(payload)
            elif mo.mes_route_id:
                pack_node = mo.mes_route_id.node_ids.filtered(lambda n: n.node_type == 'pack')[:1]
        except UserError as exc:
            return {'ok': False, 'error': str(exc), 'control_command': 'HOLD'}, 400
        if not pack_node:
            return {'ok': False, 'error': 'Packing process node not configured on device or MO route.', 'control_command': 'HOLD'}, 400

        pkg_model = self.env['mes.package'].sudo()
        req_capacity = payload.get('capacity')

        try:
            with self.env.cr.savepoint():
                # Step 1: Standard pass check & execution for every SN (anti-skip + advance to done)
                passed_sns = []
                for unit, _ext_sn in items:
                    if unit.package_id:
                        raise UserError(_(
                            'Unit %(sn)s is already packed in %(box)s and cannot be packed again.',
                            sn=unit.sn,
                            box=unit.package_id.code,
                        ))
                    unit.action_pass(
                        node=pack_node,
                        workcenter=workcenter,
                        result='pass',
                        equipment_code=self.code,
                    )
                    passed_sns.append(unit.sn)

                # Step 2: Auto-create package if not exists, or append to existing package
                pkg = pkg_model.search([
                    ('code', '=', box_code),
                    ('company_id', '=', self.company_id.id),
                ], limit=1)
                if not pkg:
                    cap = int(req_capacity) if req_capacity else max(len(items), 1)
                    pkg = pkg_model.create({
                        'code': box_code,
                        'package_type': 'box',
                        'mo_id': mo.id,
                        'product_id': mo.product_id.id,
                        'capacity': max(cap, 1),
                        'company_id': self.company_id.id,
                    })

                bound_sns = []
                for unit, ext_sn in items:
                    pkg.action_bind_unit(unit, external_sn=ext_sn)
                    bound_sns.append(unit.sn)

                # Step 3: Auto-mark full box as sealed; tail/partial boxes stay open and valid
                if pkg.state == 'open' and pkg.packed_qty >= pkg.capacity:
                    pkg.action_seal()
        except UserError as exc:
            return {
                'ok': False,
                'error': str(exc),
                'control_command': 'HOLD',
                'device_code': self.code,
            }, 400

        return {
            'ok': True,
            'device_code': self.code,
            'control_command': 'OK',
            'data': {
                'package_id': pkg.id,
                'box_code': pkg.code,
                'mo_id': pkg.mo_id.id if pkg.mo_id else False,
                'state': pkg.state,
                'packed_qty': pkg.packed_qty,
                'capacity': pkg.capacity,
                'passed_sns': passed_sns,
                'bound_sns': bound_sns,
            },
        }, 200

    @api.model
    def _cron_check_device_heartbeats(self, now=None):
        """Mark online devices as offline when their last heartbeat exceeds timeout."""
        now = now or fields.Datetime.now()
        online_devices = self.search([('state', '=', 'online'), ('active', '=', True)])
        stale = self.browse()
        for dev in online_devices:
            if not dev.last_heartbeat or (now - dev.last_heartbeat) > timedelta(seconds=dev.heartbeat_timeout_sec):
                stale |= dev
        if stale:
            stale.write({'state': 'offline'})
        return len(stale)

    @api.model
    def get_shopfloor_board_data(self, workcenter_id=False):
        """Aggregate real-time FPY, output achievement, device heartbeats, and active Andon alerts."""
        now = fields.Datetime.now()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        company_ids = self.env.companies.ids

        wc_domain = [('wc_type', 'in', ['line', 'station']), ('company_id', 'in', company_ids + [False])]
        selected_wc = False
        if workcenter_id:
            selected_wc = self.env['mrp.workcenter'].browse(int(workcenter_id))
            if selected_wc.exists():
                child_ids = self.env['mrp.workcenter'].search([('id', 'child_of', selected_wc.id)]).ids
                wc_domain.append(('id', 'in', child_ids))
        workcenters = self.env['mrp.workcenter'].search(wc_domain, order='wc_type, sequence, id')
        wc_ids = workcenters.ids

        # Aggregate today's first-pass logs per workcenter
        pass_domain = [
            ('pass_time', '>=', day_start),
            ('is_rework', '=', False),
            ('company_id', 'in', company_ids),
        ]
        if wc_ids:
            pass_domain.append(('workcenter_id', 'in', wc_ids))
        grouped_passes = self.env['mes.pass.log']._read_group(
            pass_domain,
            groupby=['workcenter_id', 'result'],
            aggregates=['__count'],
        )
        wc_stats = {}
        total_pass = 0
        total_fail = 0
        for wc, res_val, count in grouped_passes:
            entry = wc_stats.setdefault(wc.id, {'pass': 0, 'fail': 0})
            if res_val == 'pass':
                entry['pass'] += count
                total_pass += count
            else:
                entry['fail'] += count
                total_fail += count

        total_first = total_pass + total_fail
        overall_fpy = round((total_pass / total_first) * 100.0, 1) if total_first else 100.0

        # Build line/station rows and MO output achievement
        seen_mo_ids = set()
        total_plan = 0.0
        total_produced = 0.0
        lines_data = []
        for wc in workcenters:
            st = wc_stats.get(wc.id, {'pass': 0, 'fail': 0})
            wc_total = st['pass'] + st['fail']
            wc_fpy = round((st['pass'] / wc_total) * 100.0, 1) if wc_total else 100.0
            mo = wc.current_mo_id
            plan_qty = mo.product_qty if mo else 0.0
            produced_qty = mo.qty_producing if mo else 0.0
            if mo and mo.id not in seen_mo_ids:
                seen_mo_ids.add(mo.id)
                total_plan += plan_qty
                total_produced += produced_qty
            ach_rate = round((produced_qty / plan_qty) * 100.0, 1) if plan_qty > 0 else 0.0
            lines_data.append({
                'id': wc.id,
                'name': wc.name,
                'station_code': wc.station_code or '',
                'wc_type': wc.wc_type,
                'current_mo_name': mo.name if mo else '',
                'plan_qty': plan_qty,
                'produced_qty': produced_qty,
                'achievement_rate': ach_rate,
                'pass_count': st['pass'],
                'fail_count': st['fail'],
                'fpy': wc_fpy,
                'locked_by_quality': bool(wc.locked_by_quality),
                'quality_lock_reason': wc.quality_lock_reason or '',
                'fai_status': wc.fai_status,
            })

        achievement_rate = round((total_produced / total_plan) * 100.0, 1) if total_plan > 0 else 0.0

        # Devices
        dev_domain = [('active', '=', True), ('company_id', 'in', company_ids)]
        if wc_ids and selected_wc:
            dev_domain.append(('workcenter_id', 'in', wc_ids))
        devices = self.search(dev_domain, order='code, id')
        devices_online = 0
        devices_offline = 0
        devices_locked = 0
        devices_data = []
        for dev in devices:
            if dev.state == 'online':
                devices_online += 1
            elif dev.state == 'locked':
                devices_locked += 1
            else:
                devices_offline += 1
            devices_data.append({
                'id': dev.id,
                'code': dev.code,
                'name': dev.name,
                'workcenter_name': dev.workcenter_id.name,
                'protocol': dev.protocol,
                'state': dev.state,
                'last_control_command': dev.last_control_command,
                'last_heartbeat': fields.Datetime.to_string(dev.last_heartbeat) if dev.last_heartbeat else '',
                'heartbeat_timeout_sec': dev.heartbeat_timeout_sec,
            })

        # Active Andon alerts
        alert_domain = [('state', '=', 'locked'), ('company_id', 'in', company_ids)]
        if wc_ids and selected_wc:
            alert_domain.append(('workcenter_id', 'in', wc_ids))
        alerts = self.env['qms.andon.alert'].search(alert_domain, order='locked_at asc, id asc')
        trigger_labels = dict(self.env['qms.andon.alert']._fields['trigger_rule'].selection)
        l1_count = 0
        l2_count = 0
        l3_count = 0
        alerts_data = []
        for alert in alerts:
            if alert.escalation_level == 'l1':
                l1_count += 1
            elif alert.escalation_level == 'l2':
                l2_count += 1
            elif alert.escalation_level == 'l3':
                l3_count += 1
            elapsed = round((now - alert.locked_at).total_seconds() / 60.0, 1) if alert.locked_at else 0.0
            alerts_data.append({
                'id': alert.id,
                'name': alert.name,
                'workcenter_name': alert.workcenter_id.name,
                'mo_name': alert.mo_id.name if alert.mo_id else '',
                'trigger_rule': alert.trigger_rule,
                'trigger_rule_label': trigger_labels.get(alert.trigger_rule, alert.trigger_rule),
                'escalation_level': alert.escalation_level,
                'locked_at': fields.Datetime.to_string(alert.locked_at) if alert.locked_at else '',
                'elapsed_minutes': elapsed,
                'detail': alert.detail or '',
            })

        # Available lines for filter dropdown
        all_lines = self.env['mrp.workcenter'].search(
            [('wc_type', '=', 'line'), ('company_id', 'in', company_ids + [False])],
            order='sequence, id',
        )
        filter_lines = [{'id': ln.id, 'name': ln.name} for ln in all_lines]

        return {
            'generated_at': fields.Datetime.to_string(now),
            'summary': {
                'total_pass_today': total_pass,
                'total_fail_today': total_fail,
                'overall_fpy': overall_fpy,
                'total_plan_qty': total_plan,
                'total_produced_qty': total_produced,
                'achievement_rate': achievement_rate,
                'devices_total': len(devices),
                'devices_online': devices_online,
                'devices_offline': devices_offline,
                'devices_locked': devices_locked,
                'active_alerts_count': len(alerts),
                'l1_count': l1_count,
                'l2_count': l2_count,
                'l3_count': l3_count,
            },
            'lines': lines_data,
            'devices': devices_data,
            'active_alerts': alerts_data,
            'filter_lines': filter_lines,
        }


class MesIotApiLog(models.Model):
    _name = 'mes.iot.api.log'
    _description = 'MES IoT API Audit & Idempotency Log'
    _order = 'create_date desc, id desc'
    _check_company_auto = True

    _device_endpoint_request_uniq = models.UniqueIndex(
        '(device_id, endpoint, request_id) WHERE request_id IS NOT NULL'
    )

    device_id = fields.Many2one(
        'mes.iot.device',
        string='Device',
        required=True,
        ondelete='cascade',
        index=True,
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center',
        related='device_id.workcenter_id',
        store=True,
        index=True,
    )
    endpoint = fields.Selection(
        [
            ('pass', '/api/mes/v1/pass'),
            ('test_result', '/api/mes/v1/test_result'),
            ('heartbeat', '/api/mes/v1/heartbeat'),
        ],
        string='Endpoint',
        required=True,
        index=True,
    )
    request_id = fields.Char(string='Request ID', index='btree_not_null')
    sn = fields.Char(string='Serial Number', index='btree_not_null')
    status = fields.Selection(
        [
            ('ok', 'Success'),
            ('rejected', 'Rejected / Blocked'),
            ('error', 'Error'),
        ],
        string='Status',
        default='ok',
        required=True,
        index=True,
    )
    control_command = fields.Selection(
        [
            ('OK', 'OK'),
            ('HOLD', 'HOLD'),
            ('LOCK', 'LOCK'),
        ],
        string='Control Command',
        default='OK',
        required=True,
    )
    http_status = fields.Integer(string='HTTP Status', default=200)
    request_payload = fields.Text(string='Request Payload')
    response_payload = fields.Text(string='Response Payload')
    error_message = fields.Char(string='Error Message')
    remote_ip = fields.Char(string='Remote IP')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )
