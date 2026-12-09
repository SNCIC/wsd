import copy
import logging
import time

from psycopg2 import errors as pg_errors

from odoo import _, http
from odoo.exceptions import UserError, ValidationError
from odoo.http import request

from odoo.addons.sn_wsd_api.models.api_scan_pass import ApiDeviceError

_logger = logging.getLogger(__name__)

# Every scan rewrites the shared counters of its operation and of the whole
# manufacturing order, while a station device pushes several SNs in parallel.
# Odoo cursors run in REPEATABLE READ, so the loser of such a write race gets
# a SerializationFailure instead of waiting for the lock. The winner's
# transaction is short (one station pass, a few hundred milliseconds), hence a
# few short replays instead of answering 9001 on the first collision.
CONCURRENCY_RETRY_DELAYS = (0.10, 0.30, 0.60)  # seconds, before replay n+1
CONCURRENCY_ERRORS = (
    pg_errors.SerializationFailure,
    pg_errors.DeadlockDetected,
    pg_errors.LockNotAvailable,
)

# controller-side grades of the device contract (see ERROR_CODES in
# models/api_scan_pass.py): HTTP answers are always 200, the body code alone
# carries the outcome
CODE_INVALID_BODY = 1001
CODE_KERNEL_REJECTION = 1025
CODE_CONCURRENCY = 9001
CODE_SYSTEM_ERROR = 9999


class SnWsdDeviceApi(http.Controller):
    """Device-facing endpoints: plain JSON POST, no authentication. The
    company scope comes from the payload (M_DATA_AUTH, or the work center
    for AOI). HTTP answers are always 200: the body's numeric ``code``
    grades the call (200 success / 1001-1004 payload / 1011-1016 unknown
    reference / 1021-1026 station-pass rejection incl. the kernel's /
    1031-1032 credentials / 9001 concurrency / 9999 system) and every
    error message renders in Chinese."""

    def _logged_call(self, endpoint, service_method, payload,
                     success_message='OK'):
        """Run one device call inside a full raw request/response log.

        A call that loses a concurrent-update race on the shared counters is
        replayed on a fresh transaction: an attempt is only retried when it
        rolled back in full, so the report is never applied twice."""
        start = time.time()
        # raw device result, normalized for the request log's selection
        # field: anything other than ok/ng (e.g. a typo like "maybe") used to
        # crash the log insert inside the error path itself, masking the real
        # business rejection with an HTML 500. The verbatim payload is still
        # stored in the log's payload column.
        raw_result = (
            payload.get('M_TEST_RESULT') or payload.get('stationResult') or '')
        raw_result = str(raw_result).strip().lower()
        base_vals = {
            'endpoint': endpoint,
            'workcenter_code': (
                payload.get('M_WORK_STATIONSN') or payload.get('machineName')),
            'employee_code': payload.get('M_EMP') or payload.get('operator'),
            'sn': (payload.get('M_SN') or payload.get('productSn')
                   or payload.get('sn')),
            'test_result': raw_result if raw_result in ('ok', 'ng') else None,
            'payload': payload,
        }

        def log(values):
            request.env['sn.wsd.api.request.log'].sudo().create(
                {**base_vals, **values})

        def log_failure(code, message):
            # the business rollback wiped any in-flight rows, so failure
            # records persist through their own cursor
            with request.registry.cursor() as log_cr:
                request.env(cr=log_cr)[
                    'sn.wsd.api.request.log'].sudo().create({**base_vals,
                        'result_code': str(code),
                        'result_message': message,
                        'duration_ms': int((time.time() - start) * 1000)})

        def fail(code, message):
            log_failure(code, message)
            return {'code': code, 'message': message, 'data': False}

        def kernel_rejection(error):
            """1025 wrapper: the kernel (mes_core) already answers in
            translated Chinese; prefix the scanned SN so the device sees
            which board was refused."""
            sn = base_vals['sn']
            if not sn:
                return str(error)
            #. odoo-python
            return _('SN：%s，过站被拒：%s', sn, error)

        def reset_attempt():
            # same recovery as odoo.service.model.retrying: a failed statement
            # leaves the cursor and the ORM cache unusable for a replay
            request.env.cr.rollback()
            request.env.transaction.reset()
            request.registry.reset_changes()

        attempt = 0
        while True:
            attempt += 1
            try:
                # deep copy: a replay receives the payload exactly as uploaded
                data = service_method(copy.deepcopy(payload))
                log({
                    'result_code': '200',
                    'result_message': 'OK' if attempt == 1 else _(
                        'OK (concurrency conflict, retried %s times)',
                        attempt - 1),
                    'response': data,
                    'duration_ms': int((time.time() - start) * 1000),
                })
                request.env.cr.commit()
                return {'code': 200, 'message': success_message, 'data': data}
            except CONCURRENCY_ERRORS as error:
                # the commit above is the last step of an attempt, so landing
                # here always means the whole attempt rolled back untouched
                reset_attempt()
                if attempt > len(CONCURRENCY_RETRY_DELAYS):
                    _logger.warning(
                        'device api %s gave up after %s concurrent-update '
                        'attempts: %s', endpoint, attempt, error)
                    #. odoo-python
                    return fail(CODE_CONCURRENCY,
                                _('系统繁忙：并发冲突，请重试'))
                _logger.info(
                    'device api %s lost a concurrent-update race (%s), '
                    'replaying %s/%s', endpoint, error, attempt,
                    len(CONCURRENCY_RETRY_DELAYS) + 1)
                time.sleep(CONCURRENCY_RETRY_DELAYS[attempt - 1])
            except ApiDeviceError as error:
                # graded device rejections carry their numeric business code;
                # a codeless one falls back on the kernel-rejection grade
                request.env.cr.rollback()
                if error.error_code:
                    return fail(error.error_code, str(error))
                return fail(CODE_KERNEL_REJECTION, kernel_rejection(error))
            except ValidationError as error:
                # ungraded API-layer business rejections
                request.env.cr.rollback()
                return fail(CODE_KERNEL_REJECTION, kernel_rejection(error))
            except UserError as error:
                # the lean MES kernel grades its business rejections
                # (sequence errors, guards, locks) as UserError
                request.env.cr.rollback()
                return fail(CODE_KERNEL_REJECTION, kernel_rejection(error))
            except Exception as error:  # noqa: BLE001 - devices need a JSON body
                request.env.cr.rollback()
                _logger.exception('device api %s failed', endpoint)
                #. odoo-python
                return fail(CODE_SYSTEM_ERROR, _('系统异常：%s', error))

    def _body_or_error(self):
        """Raw JSON object body, or the uniform 1001 rejection shell
        (HTTP stays 200: the body code grades the call)."""
        try:
            data = request.get_json_data()
        except (ValueError, TypeError):
            data = None
        if not isinstance(data, dict):
            #. odoo-python
            return None, request.make_json_response({
                'code': CODE_INVALID_BODY,
                'message': _('报文：非法 JSON，无法解析'),
                'data': False,
            })
        return dict(data), None

    def _respond(self, result):
        # device contract: HTTP is always 200, the body code carries the grade
        return request.make_json_response(result)

    def _service(self):
        service = request.env['sn.wsd.api.service'].sudo()
        # device messages render in Chinese; databases without the zh_CN
        # language installed fall back to the English source terms
        # instead of crashing every translation lookup
        if request.env['res.lang']._get_data(code='zh_CN'):
            service = service.with_context(lang='zh_CN')
        return service

    @http.route('/api/v1/workorders/scan-pass', type='http', auth='public',
                methods=['POST'], csrf=False)
    def scan_pass(self, **kwargs):
        payload, error = self._body_or_error()
        if error:
            return error
        return self._respond(self._logged_call(
            '/api/v1/workorders/scan-pass', self._service().scan_pass,
            payload))

    @http.route('/api/v1/next-sn', type='http', auth='public',
                methods=['POST'], csrf=False)
    def next_sn(self, **kwargs):
        payload, error = self._body_or_error()
        if error:
            return error
        return self._respond(self._logged_call(
            '/api/v1/next-sn', self._service().request_next_sn, payload))

    @http.route('/api/v1/components/unbind', type='http', auth='public',
                methods=['POST'], csrf=False)
    def components_unbind(self, **kwargs):
        payload, error = self._body_or_error()
        if error:
            return error
        return self._respond(self._logged_call(
            '/api/v1/components/unbind',
            self._service().unbind_components, payload))

    @http.route('/api/v1/aoi/results', type='http', auth='public',
                methods=['POST'], csrf=False)
    def aoi_results(self, **kwargs):
        payload, error = self._body_or_error()
        if error:
            return error
        result = self._logged_call(
            '/api/v1/aoi/results', self._service().submit_aoi_result,
            payload, success_message='success')
        if result.get('code') == 200:
            # device contract: empty data object on success (HTTP 200)
            result['data'] = {}
        return self._respond(result)

    @http.route('/api/v1/laser/print-requests', type='http', auth='public',
                methods=['POST'], csrf=False)
    def laser_print_requests(self, **kwargs):
        payload, error = self._body_or_error()
        if error:
            return error
        return self._respond(self._logged_call(
            '/api/v1/laser/print-requests',
            self._service().submit_laser_print_request, payload))

    @http.route('/api/v1/auth/check', type='http', auth='public',
                methods=['POST'], csrf=False)
    def auth_check(self, **kwargs):
        payload, error = self._body_or_error()
        if error:
            return error
        # the raw password travels only to the service; the request log
        # keeps a redacted copy of the payload
        credential = {'password': payload.get('password') or ''}
        redacted = dict(payload)
        if redacted.get('password'):
            redacted['password'] = '***'
        return self._respond(self._logged_call(
            '/api/v1/auth/check',
            lambda p: self._service().auth_check(p, credential),
            redacted))

    @http.route('/api/v1/manufacturing-orders/by-work-order', type='http',
                auth='public', methods=['POST'], csrf=False)
    def mes_orders_by_work_order(self, **kwargs):
        payload, error = self._body_or_error()
        if error:
            return error
        return self._respond(self._logged_call(
            '/api/v1/manufacturing-orders/by-work-order',
            self._service().search_mes_orders, payload,
            success_message='success'))

    @http.route('/api/v1/work-centers/search', type='http', auth='public',
                methods=['POST'], csrf=False)
    def work_centers_search(self, **kwargs):
        payload, error = self._body_or_error()
        if error:
            return error
        return self._respond(self._logged_call(
            '/api/v1/work-centers/search',
            self._service().search_work_centers, payload,
            success_message='success'))

    @http.route('/api/v1/defect-codes/search', type='http', auth='public',
                methods=['POST'], csrf=False)
    def defect_codes_search(self, **kwargs):
        payload, error = self._body_or_error()
        if error:
            return error
        return self._respond(self._logged_call(
            '/api/v1/defect-codes/search',
            self._service().search_defect_codes, payload,
            success_message='success'))
