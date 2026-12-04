# Part of Odoo. See LICENSE file for full copyright and licensing details.

import json

from odoo import http
from odoo.http import request


class MesIotApiController(http.Controller):
    """Token-authenticated idempotent REST API for shopfloor edge gateways and test equipment."""

    MAX_BODY_BYTES = 256 * 1024

    def _parse_json_body(self):
        """Return (data, error) where error is None or a (message, http_status) tuple."""
        httpreq = request.httprequest
        if httpreq.content_length and httpreq.content_length > self.MAX_BODY_BYTES:
            return None, ('Request body too large (max 256KB).', 413)
        if httpreq.content_length is not None:
            raw_bytes = httpreq.get_data(as_text=False) or b''
        else:
            raw_bytes = httpreq.stream.read(self.MAX_BODY_BYTES + 1) or b''
        if len(raw_bytes) > self.MAX_BODY_BYTES:
            return None, ('Request body too large (max 256KB).', 413)
        try:
            raw = raw_bytes.decode('utf-8')
        except UnicodeDecodeError:
            return None, ('Invalid JSON body.', 400)
        if not raw.strip():
            return {}, None
        try:
            data = json.loads(raw)
        except ValueError:
            return None, ('Invalid JSON body.', 400)
        if not isinstance(data, dict):
            return None, ('JSON body must be an object.', 400)
        return data, None

    def _body_error_response(self, err):
        message, status = err
        return request.make_json_response({'ok': False, 'error': message, 'control_command': 'HOLD'}, status=status)

    def _extract_credentials(self, payload):
        headers = request.httprequest.headers
        device_code = headers.get('X-MES-Device-Code') or (payload.get('device_code') if isinstance(payload, dict) else '')
        token = headers.get('X-MES-API-Token') or ''
        if not token:
            auth_header = headers.get('Authorization') or ''
            if auth_header.startswith('Bearer '):
                token = auth_header[7:].strip()
        return (device_code or '').strip(), (token or '').strip()

    def _authenticate_device(self, payload):
        device_code, token = self._extract_credentials(payload)
        device = request.env['mes.iot.device']._authenticate_token(device_code, token)
        if not device:
            return None
        # Scope all subsequent operations to the authenticated device's company
        return device.with_company(device.company_id)

    def _unauthorized_response(self):
        return request.make_json_response(
            {
                'ok': False,
                'error': 'Unauthorized: invalid device code or API token.',
                'control_command': 'HOLD',
            },
            status=401,
        )

    @http.route('/api/mes/v1/pass', type='http', auth='public', methods=['POST'], csrf=False)
    def api_mes_v1_pass(self):
        payload, err = self._parse_json_body()
        if err:
            return self._body_error_response(err)
        device = self._authenticate_device(payload)
        if not device:
            return self._unauthorized_response()
        body, status = device._process_idempotent_api(
            'pass',
            payload,
            remote_ip=request.httprequest.remote_addr,
        )
        return request.make_json_response(body, status=status)

    @http.route('/api/mes/v1/test_result', type='http', auth='public', methods=['POST'], csrf=False)
    def api_mes_v1_test_result(self):
        payload, err = self._parse_json_body()
        if err:
            return self._body_error_response(err)
        device = self._authenticate_device(payload)
        if not device:
            return self._unauthorized_response()
        body, status = device._process_idempotent_api(
            'test_result',
            payload,
            remote_ip=request.httprequest.remote_addr,
        )
        return request.make_json_response(body, status=status)

    @http.route('/api/mes/v1/heartbeat', type='http', auth='public', methods=['POST'], csrf=False)
    def api_mes_v1_heartbeat(self):
        payload, err = self._parse_json_body()
        if err:
            return self._body_error_response(err)
        device = self._authenticate_device(payload)
        if not device:
            return self._unauthorized_response()
        body = device._process_heartbeat(
            payload,
            remote_ip=request.httprequest.remote_addr,
        )
        return request.make_json_response(body, status=200)

    @http.route('/api/mes/v1/pack', type='http', auth='public', methods=['POST'], csrf=False)
    def api_mes_v1_pack(self):
        payload, err = self._parse_json_body()
        if err:
            return self._body_error_response(err)
        device = self._authenticate_device(payload)
        if not device:
            return self._unauthorized_response()
        body, status = device._process_pack_api(
            payload,
            remote_ip=request.httprequest.remote_addr,
        )
        return request.make_json_response(body, status=status)
