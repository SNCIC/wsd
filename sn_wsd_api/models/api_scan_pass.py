"""Device-API orchestration bridged on the lean MES kernel (Phase 2).

The nine shop-floor device endpoints keep their frozen wire contracts
(URLs, JSON field names, response shells, numeric business codes in the
body -- HTTP answers are always 200) while every business side effect now
lands on the new MES core models:

* work order / production order -> ``mrp.production`` (mes_route_id)
* station                       -> ``mrp.workcenter`` (station_code / code / name)
* process step                  -> ``mes.route.node`` of the MO route
* tracked SN                    -> ``mes.unit`` (auto-created on first scan)
* station pass                  -> ``mes.unit.action_pass``
* test results / AOI details    -> ``mes.test.record`` + ``mes.test.item``
* defect dictionary             -> ``mes.defect.code``
* nameplate binding             -> ``mes.unit.action_bind_external_sn``
* component assembly            -> ``mes.unit.component``
* SN allocation (next-sn/laser) -> ``mes.sn.pool`` / ``mes.barcode.rule``
* laser print tasks             -> ``mes.label.print.log``

Idempotent device resends (external_event_id / logCode / externalEventId)
are answered from the ``sn.wsd.api.event`` ledger, so a replayed upload can
never pass a station twice.
"""

import copy
import json
import re

from odoo import _, api, fields, models
from odoo.addons.mes_eam.device_time import parse_device_datetime
from odoo.exceptions import AccessDenied, ValidationError

RESULT_PASS = 'pass'
RESULT_FAIL = 'fail'

# device contract: M_STR2 may carry several defect codes separated by ';'
# (half or full width); the first one is the pass primary code
DEFECT_CODE_SPLIT = re.compile(r'[;；]')

SCAN_PASS_ENDPOINT = '/api/v1/workorders/scan-pass'
AOI_ENDPOINT = '/api/v1/aoi/results'
UNBIND_ENDPOINT = '/api/v1/components/unbind'


def split_defect_codes(raw):
    """'A;B；C' -> ['A', 'B', 'C'] (empty parts dropped). When nothing
    survives the split the raw string is returned as the single part, so a
    garbage value keeps the whole-string dictionary lookup (and rejection)
    of the single-code contract."""
    parts = [p.strip() for p in DEFECT_CODE_SPLIT.split(raw or '')
             if p.strip()]
    return parts or [(raw or '').strip()]


# Device-contract numeric business codes: HTTP answers are always 200, the
# outcome is graded on body.code alone (200 = success, devices keep calling
# while code == 200). 1001-1004 payload problems, 1011-1016 unknown
# references, 1021-1026 station-pass business rejections, 1031-1032
# credential problems, 9001 concurrency, 9999 uncategorized system error.
ERROR_CODES = {
    200: 'success',
    1001: 'invalid JSON body',
    1002: 'required field missing',
    1003: 'invalid ISO 8601 datetime',
    1004: 'invalid test-result value (OK / NG only)',
    1011: 'organization unknown',
    1012: 'work station unknown',
    1013: 'employee unknown',
    1014: 'SN unknown',
    1015: 'manufacturing order unknown',
    1016: 'defect code unknown',
    1021: 'manufacturing order without MES route',
    1022: 'station matches no process node of the order',
    1023: 'no online manufacturing order at the station',
    1024: 'SN belongs to another organization',
    1025: 'kernel station-pass rejection (or ungraded business rejection)',
    1026: 'NG test result not allowed',
    1031: 'invalid credentials',
    1032: 'account lacks permission',
    9001: 'concurrency conflict, retry needed',
    9999: 'uncategorized system error',
}


class ApiDeviceError(ValidationError):
    """Base of the graded device-API rejections.

    Carries the numeric business code of the device contract (HTTP is always
    200): every raise site picks its exact code from ERROR_CODES; a raise
    without one falls back on the controller's kernel-rejection grade
    (1025, message prefixed with the scanned SN)."""

    error_code = None

    def __init__(self, message, error_code=None):
        super().__init__(message)
        if error_code is not None:
            self.error_code = error_code


class ApiBadRequest(ApiDeviceError):
    """Device payload structural problem (codes 1001-1003)."""


class ApiUnauthorized(ApiDeviceError):
    """Authentication failed (code 1031)."""


class ApiForbidden(ApiDeviceError):
    """Authenticated but out of scope (code 1032)."""


class ApiNotFound(ApiDeviceError):
    """Referenced record does not exist (codes 1011-1016); graded with the
    other business rejections so it can never be mistaken for an unrouted
    request."""


class ApiUnprocessable(ApiDeviceError):
    """Business-rule rejection, graded by the code given at the raise site
    (1021-1026, or the 1025 fallback when ungraded)."""


# AOI device contract (/api/v1/aoi/results): required top-level fields and
# the confirmedResult value that marks a real defect line
AOI_REQUIRED_FIELDS = (
    'productSn', 'machineName', 'retestResult', 'stationResult',
    'stationInfo', 'testTime', 'createTime', 'operator',
)
AOI_CONFIRMED_DEFECT = '确认不良'

# old-API component fields -> component binding types (kept for reference
# on the request log; the kernel stores the component SN itself)
COMPONENT_FIELDS = {
    'M_MAIN_ID': 'main_pcb',
    'M_MODULE_ID': 'comm_module',
    'M_LEADSEAL_ID': 'leadseal',
}

# external component SNs with no dictionary product fall back on this
# placeholder so mes.unit.component.product_id is always set
EXTERNAL_COMPONENT_CODE = 'API-EXT-COMP'

# station identifier columns tried in order when resolving a work center
# (older Odoo revisions have no barcode column: only existing fields are
# searched, so the resolver stays portable)
WORKCENTER_CODE_FIELDS = ('station_code', 'code', 'barcode')


class SnWsdApiService(models.AbstractModel):
    """SN WSD Device API Service (MES-kernel bridge)."""
    _name = 'sn.wsd.api.service'
    _description = 'SN WSD Device API Service'

    # ------------------------------------------------------------------
    # resolution helpers
    # ------------------------------------------------------------------
    def _resolve_company(self, data_auth):
        """M_DATA_AUTH (organization code) -> company, matched on
        company_registry (the outward organization identifier)."""
        code = (data_auth or '').strip()
        if not code:
            #. odoo-python
            raise ApiBadRequest(_('字段：M_DATA_AUTH，不能为空'), 1002)
        company = self.env['res.company'].sudo().search(
            [('company_registry', '=', code)], limit=1)
        if not company:
            #. odoo-python
            raise ApiNotFound(_('组织：%s，不存在', code), 1011)
        return company

    def _resolve_workcenter(self, code, field_name='M_WORK_STATIONSN'):
        """Station code -> mrp.workcenter.

        The lean kernel identifies stations by ``station_code``; the plain
        Odoo ``code`` / ``barcode`` / ``name`` columns are accepted as
        fallbacks so legacy device configurations keep resolving."""
        code = (code or '').strip()
        if not code:
            #. odoo-python
            raise ApiBadRequest(_('字段：%s，不能为空', field_name), 1002)
        Workcenter = self.env['mrp.workcenter'].sudo()
        for column in self._workcenter_code_fields():
            workcenter = Workcenter.search(
                [(column, '=', code)], limit=1)
            if workcenter:
                return workcenter
        #. odoo-python
        raise ApiNotFound(_('工位：%s，不存在', code), 1012)

    def _workcenter_code_fields(self):
        model_fields = self.env['mrp.workcenter'].sudo()._fields
        return [name for name in WORKCENTER_CODE_FIELDS if name in model_fields]

    def _resolve_employee(self, code, field_name='M_EMP'):
        code = (code or '').strip()
        if not code:
            #. odoo-python
            raise ApiBadRequest(_('字段：%s，不能为空', field_name), 1002)
        employee = self.env['hr.employee'].sudo().search([
            '|', ('barcode', '=', code), ('user_id.login', '=', code),
        ], limit=1)
        if not employee:
            #. odoo-python
            raise ApiNotFound(_('员工：%s，不存在', code), 1013)
        return employee

    @api.model
    def _parse_iso_datetime(self, value, field_name):
        """ISO 8601 device timestamp -> naive UTC datetime (an offset-less
        value is read as the device wall-clock time, see
        ``mes_eam.device_time``)."""
        try:
            return parse_device_datetime(value)
        except (TypeError, ValueError):
            #. odoo-python
            raise ApiBadRequest(
                _('字段：%s，时间格式非法，应为 ISO 8601', field_name), 1003)

    def _normalize_result(self, raw, field_name='M_TEST_RESULT'):
        raw = (raw or '').strip()
        lowered = raw.lower()
        if lowered == 'ok':
            return RESULT_PASS
        if lowered == 'ng':
            return RESULT_FAIL
        #. odoo-python
        raise ApiUnprocessable(
            _('字段：%s，取值非法：%s，只允许 OK 或 NG', field_name, raw), 1004)

    # ------------------------------------------------------------------
    # defect dictionary (mes.defect.code)
    # ------------------------------------------------------------------
    def _find_defect_code(self, *candidates):
        """Best-effort dictionary link for raw defect identifiers.

        Candidates are tried in order, each one by code first and then by
        name. Nothing found -> empty recordset: device channels never block
        on the dictionary (2026-11-02 user rule), the upload still lands
        and the verbatim text survives in the raw payload / test items for
        a later manual backfill."""
        DefectCode = self.env['mes.defect.code'].sudo()
        for raw in candidates:
            raw = (raw or '').strip()
            if not raw:
                continue
            defect = DefectCode.search(
                [('code', '=ilike', raw)], limit=1) or DefectCode.search(
                [('name', '=ilike', raw)], limit=1)
            if defect:
                return defect
        return DefectCode

    def _match_defect_code(self, raw):
        """Strict single-code lookup, kept for channels that require a
        maintained dictionary row (the terminal's manual NG flow)."""
        defect = self._find_defect_code(raw)
        if not defect:
            #. odoo-python
            raise ApiNotFound(
                _('缺陷代码：%s，不存在', (raw or '').strip()), 1016)
        return defect

    def _match_defect_codes(self, raw, tolerant=False):
        """M_STR2 may carry several ';' separated defect codes; the first
        resolved one is the NG primary stamped on the fail pass (same rule
        as the AOI first-confirmed-defect).

        Strict mode rejects the report when any code is unknown. Tolerant
        mode is what every device channel uses (scan-pass since
        2026-10-27, AOI since 2026-11-02): unknown codes are skipped, the
        dictionary may lag the shop floor and blocking the upload stops
        the line."""
        defects = self.env['mes.defect.code']
        for part in split_defect_codes(raw):
            try:
                defects |= self._match_defect_code(part)
            except ApiNotFound:
                if not tolerant:
                    raise
        return defects

    # ------------------------------------------------------------------
    # unit / MO / node resolution (mes.unit, mrp.production, mes.route.node)
    # ------------------------------------------------------------------
    def _find_unit(self, sn_name):
        """SN -> mes.unit, by internal SN first then external nameplate SN
        (a nameplate scanned as the SN resolves to its machine unit)."""
        return self.env['mes.unit'].sudo()._find_unit_by_barcode(sn_name)

    def _workcenter_identifiers(self, workcenter):
        """Every identifier a device may report for this station."""
        identifiers = set()
        for field_name in self._workcenter_code_fields():
            identifiers.add(getattr(workcenter, field_name))
        identifiers.add(workcenter.name)
        identifiers.discard(False)
        identifiers.discard(None)
        identifiers.discard('')
        return identifiers

    def _node_matches_workcenter(self, node, workcenter):
        """True when ``node`` is associated with ``workcenter``: listed as a
        default/preferred station, or matching the station identifier. The
        list only ranks candidates; it never excludes a station."""
        if workcenter in node.workcenter_ids:
            return True
        return bool({node.code, node.name} & self._workcenter_identifiers(workcenter))

    def _find_live_mo(self, workcenter, company):
        """The live manufacturing order running through this work center:
        the station's current MO first, then any open MO of the company
        whose route runs a node associated with this station."""
        mo = workcenter.current_mo_id
        if mo and mo.company_id == company and mo.state not in ('done', 'cancel'):
            return mo
        productions = self.env['mrp.production'].sudo().search([
            ('company_id', '=', company.id),
            ('state', 'not in', ('done', 'cancel')),
            ('mes_route_id', '!=', False),
        ], order='id desc')
        for production in productions:
            if any(self._node_matches_workcenter(node, workcenter)
                   for node in production.mes_route_id.node_ids):
                return production
        station = (workcenter.station_code or workcenter.code
                   or workcenter.name)
        #. odoo-python
        raise ApiUnprocessable(
            _('工位：%s，当前没有在线工单经过', station), 1023)

    def _resolve_payload_mo(self, payload, company):
        """Optional manufacturing-order number of a device report -> mrp.production.

        Accepted spellings (first non-empty wins): ``M_MO_NUMBER`` (M-contract),
        ``mo_number``, ``workOrderNo`` (camelCase contract), ``work_order``
        (dictionary-endpoint keyword). An unknown number is a graded 1015, never
        a silent fallback: the device explicitly named the order. Reports
        without any MO field return the empty order (legacy behavior)."""
        raw = (
            payload.get('M_MO_NUMBER')
            or payload.get('mo_number')
            or payload.get('workOrderNo')
            or payload.get('work_order')
            or ''
        )
        mo_number = str(raw).strip()
        if not mo_number:
            return self.env['mrp.production']
        production = self.env['mrp.production'].sudo().search([
            ('name', '=', mo_number),
            ('company_id', '=', company.id),
        ], limit=1)
        if not production:
            #. odoo-python
            raise ApiNotFound(_('工单：%s，不存在', mo_number), 1015)
        return production

    def _find_claim_target_mo(self, workcenter, company, exclude_mo):
        """The open order a done board is claimed onto at this station: the
        station's current MO first, then any open MO of the company whose
        route START node matches the station. ``exclude_mo`` (the source
        order) is never returned; empty recordset when nothing matches."""
        candidates = self.env['mrp.production'].sudo().search([
            ('company_id', '=', company.id),
            ('state', 'not in', ('done', 'cancel')),
            ('mes_route_id', '!=', False),
        ], order='id desc')
        ordered = self.env['mrp.production'].sudo()
        current = workcenter.current_mo_id
        if (current and current.company_id == company
                and current.state not in ('done', 'cancel')):
            ordered |= current
        ordered += candidates
        for production in ordered:
            if production == exclude_mo or production in exclude_mo:
                continue
            start_nodes = production.mes_route_id._get_start_nodes()
            if any(self._node_matches_workcenter(node, workcenter)
                   for node in start_nodes):
                return production
        return self.env['mrp.production']

    def _resolve_node_for_mo(self, mo, workcenter):
        """Station -> process node of a not-yet-existing unit on ``mo``.

        Same resolution ladder as ``_resolve_node`` but over the MO's route
        start nodes (a fresh / claimed unit is parked there): start node
        listing the station, any route node matching the station identifier
        (the kernel then rejects the sequence precisely), start node without
        stations, else a graded 1021 / 1022."""
        route = mo.mes_route_id
        if not route:
            #. odoo-python
            raise ApiUnprocessable(
                _('工单：%s，未配置 MES 工艺路线', mo.name), 1021)
        allowed = route._get_start_nodes()
        preferred = allowed.filtered(
            lambda n: workcenter in n.workcenter_ids)
        if preferred:
            return preferred[:1]
        matched = route.node_ids.filtered(
            lambda n: self._node_matches_workcenter(n, workcenter))
        if matched:
            return matched[:1]
        unassigned = allowed.filtered(lambda n: not n.workcenter_ids)
        if unassigned:
            return unassigned[:1]
        #. odoo-python
        raise ApiUnprocessable(_(
            '工位：%s，不匹配工单：%s 的工序节点',
            workcenter.name, mo.name), 1022)

    def _find_unit_on_active_mo(self, sn_name):
        """SN -> unit on an open manufacturing order first (cross-order aware:
        the SMT record of a done board must not shadow its live DIP record),
        newest first; falls back to any unit carrying the SN / nameplate SN."""
        sn = (sn_name or '').strip()
        if not sn:
            return self.env['mes.unit']
        Unit = self.env['mes.unit'].sudo()
        unit = Unit.search([
            ('sn', '=', sn),
            ('mo_id.state', 'not in', ('done', 'cancel')),
        ], limit=1) or Unit.search([
            ('external_sn', '=', sn),
            ('mo_id.state', 'not in', ('done', 'cancel')),
        ], limit=1)
        if not unit:
            unit = Unit.search([('sn', '=', sn)], limit=1) or Unit.search(
                [('external_sn', '=', sn)], limit=1)
        return unit

    def _create_unit(self, sn_name, mo):
        """Auto-create the tracked unit for a first-scan SN on ``mo``:
        internal SN, PCBA carrier, parked on the route start nodes."""
        route = mo.mes_route_id
        if not route:
            #. odoo-python
            raise ApiUnprocessable(
                _('工单：%s，未配置 MES 工艺路线', mo.name), 1021)
        start_nodes = route._get_start_nodes()
        return self.env['mes.unit'].sudo().create({
            'sn': sn_name,
            'unit_type': 'pcba',
            'mo_id': mo.id,
            'product_id': mo.product_id.id,
            'route_id': route.id,
            'allowed_next_node_ids': [fields.Command.set(start_nodes.ids)],
            'company_id': mo.company_id.id,
        })

    def _resolve_node(self, unit, workcenter):
        """Station -> the process node the scan reports on.

        1. the unit's allowed next nodes listing the station as a default
           (the normal configured case);
        2. any route node matching the station identifier (a wrong-station
           scan then gets the kernel's precise sequence rejection (1025)
           instead of a vague 1022);
        3. the unit's next node when the route leaves stations unassigned;
        4. otherwise a graded 1022."""
        mo = unit.mo_id
        route = mo.mes_route_id
        if not route:
            #. odoo-python
            raise ApiUnprocessable(
                _('工单：%s，未配置 MES 工艺路线', mo.name), 1021)
        allowed = unit.allowed_next_node_ids
        preferred = allowed.filtered(
            lambda n: workcenter in n.workcenter_ids)
        if preferred:
            return preferred[:1]
        matched = route.node_ids.filtered(
            lambda n: self._node_matches_workcenter(n, workcenter))
        if matched:
            return matched[:1]
        unassigned = allowed.filtered(lambda n: not n.workcenter_ids)
        if unassigned:
            return unassigned[:1]
        #. odoo-python
        raise ApiUnprocessable(_(
            '工位：%s，不匹配工单：%s 的工序节点',
            workcenter.name, mo.name), 1022)

    def _resolve_unit(self, sn_name, company):
        """SN -> existing mes.unit (strict lookup matching mes_andon_board:
        never auto-create a unit or infer a manufacturing order)."""
        sn = (sn_name or '').strip()
        if not sn:
            #. odoo-python
            raise ApiBadRequest(_('字段：M_SN，不能为空'), 1002)
        unit = self._find_unit(sn)
        if not unit:
            #. odoo-python
            raise ApiUnprocessable(_('SN：%s，不存在', sn), 1014)
        if unit.company_id != company:
            #. odoo-python
            raise ApiUnprocessable(_(
                'SN：%s，不属于组织：%s', sn, company.name), 1024)
        return unit

    def _resolve_or_create_unit(self, sn_name, workcenter, company):
        """SN -> unit; a first-scan SN registers itself on the live MO of
        the reporting station (device contract: no work order field)."""
        if not (sn_name or '').strip():
            #. odoo-python
            raise ApiBadRequest(_('字段：productSn，不能为空'), 1002)
        unit = self._find_unit(sn_name)
        if not unit:
            mo = self._find_live_mo(workcenter, company)
            unit = self._create_unit(sn_name, mo)
        elif unit.company_id != company:
            # the kernel SN space is company-unique: a foreign-company SN
            # cannot be silently forked like the old identity registry did
            #. odoo-python
            raise ApiUnprocessable(_(
                'SN：%s，不属于组织：%s', sn_name, company.name), 1024)
        return unit

    # ------------------------------------------------------------------
    # test items (M_TEST_DETAIL / AOI defectDetails -> mes.test.item)
    # ------------------------------------------------------------------
    def _parse_test_items(self, test_detail):
        """M_TEST_DETAIL -> mes.test.record item dicts.

        Accepts the structured JSON array (preferred), a JSON array encoded
        as text, and the legacy ``$`` / ``|`` delimited text. Values are
        normalized to the kernel contract: numeric limits/values (0.0 when
        not numeric, the raw text kept in measured_text) and a pass/fail
        item result."""
        if not test_detail:
            return []
        if isinstance(test_detail, str):
            text = test_detail.strip()
            if text.startswith('['):
                try:
                    test_detail = json.loads(text)
                except ValueError:
                    return []
            else:
                legacy = []
                for line in text.split('$'):
                    parts = [p.strip() for p in line.split('|')]
                    if len(parts) >= 5:
                        legacy.append({
                            'item_name': parts[0],
                            'low_limit': parts[1],
                            'up_limit': parts[2],
                            'item_value': parts[3],
                            'item_result': parts[4],
                        })
                test_detail = legacy
        if not isinstance(test_detail, list):
            return []

        def _num(value):
            try:
                return float(str(value).strip())
            except (TypeError, ValueError):
                return None

        items = []
        for detail in test_detail:
            if not isinstance(detail, dict):
                continue
            name = str(detail.get('item_name') or detail.get('name')
                       or 'ITEM').strip() or 'ITEM'
            raw_result = str(
                detail.get('item_result') or detail.get('result')
                or 'OK').strip().upper()
            measured = _num(detail.get('item_value'))
            items.append({
                'code': name,
                'name': name,
                'standard_val': 0.0,
                'lower_limit': _num(detail.get('low_limit')) or 0.0,
                'upper_limit': _num(detail.get('up_limit')) or 0.0,
                'value': measured if measured is not None else 0.0,
                'measured_text': (False if measured is not None
                                  else str(detail.get('item_value') or '')),
                'uom': '',
                'result': ('fail' if raw_result in ('NG', 'FAIL', 'F')
                           else 'pass'),
            })
        return items

    def _aoi_test_items(self, details):
        """AOI defectDetails -> verbatim test item lines (one per defect
        line): code/name from the defect dictionary fields, the part /
        position / confirmation / image in measured_text, fail result for
        confirmed defects. The full raw payload is additionally kept on
        mes.test.record.raw_json."""
        items = []
        for index, detail in enumerate(details, start=1):
            confirmed = str(detail.get('confirmedResult') or '').strip()
            items.append({
                'code': str(detail.get('defectCode') or '').strip()
                        or f'DEFECT-{index}',
                'name': str(detail.get('defectName') or '').strip(),
                'standard_val': 0.0,
                'lower_limit': 0.0,
                'upper_limit': 0.0,
                'value': 0.0,
                'measured_text': ' / '.join(filter(None, [
                    str(detail.get('partId') or '').strip(),
                    str(detail.get('position') or '').strip(),
                    confirmed,
                    str(detail.get('imagePath') or '').strip(),
                ])),
                'uom': '',
                'result': ('fail' if confirmed == AOI_CONFIRMED_DEFECT
                           else 'pass'),
            })
        return items

    def _test_record_of(self, pass_result, unit, node):
        """The mes.test.record of one pass: the kernel id when provided,
        else the latest record of the unit (or of a panel child) at the
        node (anti-bounce duplicates reuse the first record)."""
        TestRecord = self.env['mes.test.record'].sudo()
        test_record = TestRecord.browse(
            pass_result.get('test_record_id') or False)
        if test_record.exists():
            return test_record
        units = unit | unit.child_ids
        return TestRecord.search([
            ('unit_id', 'in', units.ids),
            ('node_id', '=', node.id),
        ], order='id desc', limit=1)

    def _attach_raw_payload(self, test_record, payload, test_time=False):
        """Keep the verbatim device payload (and the device test time) on
        the test record: every uploaded field stays queryable."""
        if not test_record:
            return
        vals = {'raw_json': json.dumps(payload, ensure_ascii=False)}
        if test_time:
            vals.update({'start_time': test_time, 'end_time': test_time})
        test_record.write(vals)

    # ------------------------------------------------------------------
    # idempotency ledger (sn.wsd.api.event)
    # ------------------------------------------------------------------
    def _event_lookup(self, endpoint, external_event_id, source_system=False):
        """A device resend carrying a known event id is answered with the
        stored response of the first call, before any business side
        effect."""
        if not external_event_id:
            return self.env['sn.wsd.api.event']
        domain = [
            ('external_event_id', '=', external_event_id),
            ('endpoint', '=', endpoint),
            ('company_id', '=', self.env.company.id),
        ]
        if source_system:
            domain.append(('source_system', '=', source_system))
        return self.env['sn.wsd.api.event'].sudo().search(domain, limit=1)

    def _event_record(self, endpoint, external_event_id, response, sn=False,
                      source_system=False, pass_log_id=False,
                      test_record_id=False):
        if not external_event_id:
            return self.env['sn.wsd.api.event']
        return self.env['sn.wsd.api.event'].sudo().create({
            'external_event_id': external_event_id,
            'endpoint': endpoint,
            'source_system': source_system or False,
            'company_id': self.env.company.id,
            'sn': sn or False,
            'response': response,
            'pass_log_id': pass_log_id or False,
            'test_record_id': test_record_id or False,
        })

    def _event_replay(self, endpoint, external_event_id,
                      source_system=False, sn=False):
        """Stored response of a replayed event, or False."""
        existing = self._event_lookup(
            endpoint, external_event_id, source_system=source_system)
        if not existing:
            return False
        response = existing.response
        if not isinstance(response, dict):
            response = {
                'ok': True, 'sn': existing.sn or sn,
                'test_result_id': existing.test_record_id.id or False,
            }
        return copy.deepcopy(response)

    # ------------------------------------------------------------------
    # nameplate / component / packing bridges
    # ------------------------------------------------------------------
    def _bind_nameplate(self, unit, nameplate_sn, node=False, workcenter=False):
        """M_STR1 -> mes.unit external nameplate SN.

        Same code -> verification (idempotent); a different code -> the
        kernel's controlled rebind (the old nameplate is voided, audited
        in mes.code.binding.log)."""
        nameplate_sn = (nameplate_sn or '').strip()
        if not nameplate_sn:
            return False
        if unit.external_sn == nameplate_sn:
            return False
        if unit.external_sn:
            unit.action_rebind_external_sn(
                nameplate_sn, old_disposition='void',
                #. odoo-python
                reason=_('Device API nameplate swap'),
                node=node, workcenter=workcenter)
            return True
        unit.action_bind_external_sn(
            nameplate_sn, node=node, workcenter=workcenter,
            #. odoo-python
            reason=_('Device API nameplate binding'))
        return True

    def _external_component_product(self):
        """Placeholder product for component SNs without a dictionary
        entry (mes.unit.component.product_id is required)."""
        product = self.env['product.product'].sudo().search([
            ('default_code', '=', EXTERNAL_COMPONENT_CODE)], limit=1)
        if not product:
            product = self.env['product.product'].sudo().create({
                #. odoo-python
                'name': _('API External Component'),
                'default_code': EXTERNAL_COMPONENT_CODE,
                'type': 'consu',
            })
        return product

    def _find_component_rows(self, unit, component_sns, exclude_parent=False):
        domain = [
            ('parent_unit_id', '!=', unit.id) if exclude_parent
            else ('parent_unit_id', '=', unit.id),
            '|', '|',
            ('component_sn', 'in', component_sns),
            ('child_unit_id.sn', 'in', component_sns),
            ('lot_id.name', 'in', component_sns),
        ]
        return self.env['mes.unit.component'].sudo().search(domain)

    def _bind_component(self, unit, component_sn, node=False, workcenter=False):
        """One component SN -> mes.unit.component.

        A known mes.unit SN binds as a child unit (main PCBA), a known
        stock.lot binds by lot; anything else keeps the raw SN on a
        placeholder product. Duplicate assembly on another parent is
        rejected (old anti-double-assembly gate)."""
        component_sn = (component_sn or '').strip()
        if not component_sn:
            return False
        Component = self.env['mes.unit.component'].sudo()
        existing = self._find_component_rows(unit, [component_sn])
        if existing:
            return existing[:1]  # same parent: idempotent re-report
        duplicate = self._find_component_rows(
            unit, [component_sn], exclude_parent=True)
        if duplicate:
            #. odoo-python
            raise ValidationError(_(
                '组件：%s，已装配于SN：%s',
                component_sn, duplicate[0].parent_unit_id.sn))
        child = self.env['mes.unit'].sudo().search(
            [('sn', '=', component_sn)], limit=1, order='id desc')
        if child and child != unit and child.company_id == unit.company_id:
            return unit.action_bind_component(
                product_id=child.product_id.id, child_unit_id=child.id)
        lot = self.env['stock.lot'].sudo().search([
            ('name', '=', component_sn),
            ('company_id', 'in', [unit.company_id.id, False]),
        ], limit=1)
        if lot:
            return unit.action_bind_component(
                product_id=lot.product_id.id, lot_id=lot.id)
        return unit.action_bind_component(
            product_id=self._external_component_product().id,
            component_sn=component_sn)

    def _register_components(self, unit, payload, node=False, workcenter=False):
        """M_MAIN_ID / M_MODULE_ID / M_LEADSEAL_ID (pipe separated) ->
        component bindings on the unit."""
        for field_name in COMPONENT_FIELDS:
            raw = (payload.get(field_name) or '').strip()
            for component_sn in filter(
                    None, [part.strip() for part in raw.split('|')]):
                self._bind_component(
                    unit, component_sn, node=node, workcenter=workcenter)

    def _get_or_create_package(self, code, package_type, unit):
        package = self.env['mes.package'].sudo().search(
            [('code', '=', code)], limit=1)
        if package:
            return package
        return self.env['mes.package'].sudo().create({
            'code': code,
            'package_type': package_type,
            'mo_id': unit.mo_id.id,
            'product_id': unit.product_id.id,
            'company_id': unit.company_id.id,
        })

    def _handle_packing(self, unit, payload, result):
        """M_BOX_SN / M_SECOND_SN -> mes.package 3-code packing.

        Guards kept from the device contract: NG cannot pack, an SN packs
        once. Box + pallet links the box under the pallet; a pallet-only
        scan packs into the pallet itself."""
        box = (payload.get('M_BOX_SN') or '').strip()
        pallet = (payload.get('M_SECOND_SN') or '').strip()
        if not box and not pallet:
            return False
        if result == RESULT_FAIL:
            #. odoo-python
            raise ApiUnprocessable(
                _('SN：%s，测试结果 NG，不允许过站', unit.sn), 1026)
        if unit.package_id:
            #. odoo-python
            raise ValidationError(_('SN：%s，已有装箱记录', unit.sn))
        package = False
        if box:
            package = self._get_or_create_package(box, 'box', unit)
        if pallet:
            pallet_package = self._get_or_create_package(pallet, 'pallet', unit)
            if package:
                package.parent_id = pallet_package.id
            else:
                package = pallet_package
        package.action_bind_unit(unit)
        return True

    # ------------------------------------------------------------------
    # entry points
    # ------------------------------------------------------------------
    @api.model
    def scan_pass(self, payload):
        """POST /api/v1/workorders/scan-pass.

        One fat device report: resolve the existing mes.unit, pass it
        through the station node (result / defect code / test items /
        equipment code), bind the nameplate and components, pack, and land
        the structured test record with the verbatim payload.

        An optional manufacturing-order number (M_MO_NUMBER / mo_number /
        workOrderNo / work_order) makes the scan run on that order through
        the kernel's cross-order rules (pre-assigned strict / dynamic claim);
        without it the legacy strict SN lookup applies."""
        payload = payload or {}
        company = self._resolve_company(payload.get('M_DATA_AUTH'))
        self = self.with_company(company)
        # idempotency gate BEFORE the station pass: a device resend
        # carrying the same event id must not pass the station twice
        external_event_id = (
            payload.get('external_event_id') or payload.get('event_id')
            or '').strip()
        if external_event_id:
            replay = self._event_replay(
                SCAN_PASS_ENDPOINT, external_event_id)
            if replay:
                return replay
        employee = self._resolve_employee(payload.get('M_EMP'))
        workcenter = self._resolve_workcenter(payload.get('M_WORK_STATIONSN'))
        result = self._normalize_result(payload.get('M_TEST_RESULT'))
        target_mo = self._resolve_payload_mo(payload, company)
        defect = self.env['mes.defect.code']
        if result == RESULT_FAIL:
            # 未知缺陷码放行（2026-10-27 用户口径）：设备字典没维护的码
            # 不再拒收，能解析的码取第一个作主码（NG 维修单缺陷码），
            # 原文串留在测试记录 raw_json 供人工事后补
            defect = self._match_defect_codes(
                payload.get('M_STR2') or 'TEST1', tolerant=True)[:1]
        if target_mo:
            # explicit order: found-or-claimed unit, kernel rules decide
            sn = (payload.get('M_SN') or '').strip()
            if not sn:
                #. odoo-python
                raise ApiBadRequest(_('字段：M_SN，不能为空'), 1002)
            unit = self.env['mes.unit'].sudo()._find_unit_by_barcode(
                sn, mo=target_mo)
            if unit:
                node = self._resolve_node(unit, workcenter)
            else:
                node = self._resolve_node_for_mo(target_mo, workcenter)
            pass_result = self.env['mes.unit'].sudo().action_scan_pass(
                sn=sn,
                node_id=node.id,
                workcenter_id=workcenter.id,
                result=result,
                defect_code_id=defect.id if defect else False,
                test_items=self._parse_test_items(payload.get('M_TEST_DETAIL')),
                equipment_code=(payload.get('M_DEVICE_SN') or '').strip() or False,
                note=False,
                mo_id=target_mo.id,
            )
            unit = self.env['mes.unit'].sudo().browse(pass_result['unit_id'])
        else:
            unit = self._resolve_unit(payload.get('M_SN'), company)
            node = self._resolve_node(unit, workcenter)
            pass_result = unit.action_pass(
                node=node,
                workcenter=workcenter,
                result=result,
                defect_code=defect,
                test_items=self._parse_test_items(payload.get('M_TEST_DETAIL')),
                equipment_code=(payload.get('M_DEVICE_SN') or '').strip() or False,
                note=False,
            )
        test_record = self._test_record_of(pass_result, unit, node)
        self._attach_raw_payload(test_record, payload)
        self._bind_nameplate(
            unit, payload.get('M_STR1'), node=node, workcenter=workcenter)
        self._register_components(
            unit, payload, node=node, workcenter=workcenter)
        self._handle_packing(unit, payload, result)
        response = {
            'ok': True,
            'sn': unit.sn,
            # 契约字段保留：单板恒为 1，拼版扫描为本拼版板数
            'panel_qty': pass_result.get('panel_children_count') or 1,
            'finished': pass_result.get('state') == 'done',
            'test_result_id': test_record.id if test_record else False,
        }
        if external_event_id:
            self._event_record(
                SCAN_PASS_ENDPOINT, external_event_id, response,
                sn=unit.sn,
                pass_log_id=pass_result.get('pass_log_id'),
                test_record_id=test_record.id if test_record else False)
        return response

    def unbind_components(self, payload):
        """POST /api/v1/components/unbind (bind-error correction).

        Standard JSON contract (camelCase, AOI style): sn / componentSns /
        workStation / employee / externalEventId; the company comes from
        the work station like AOI's machineName. Removes the
        mes.unit.component rows -- never touches the station kernel (no
        pass count, no consumption)."""
        payload = payload or {}
        sn_name = str(payload.get('sn') or '').strip()
        work_station = str(payload.get('workStation') or '').strip()
        employee_code = str(payload.get('employee') or '').strip()
        external_event_id = str(payload.get('externalEventId') or '').strip()
        component_sns = [
            str(item or '').strip()
            for item in (payload.get('componentSns') or [])
            if str(item or '').strip()]
        if not sn_name:
            #. odoo-python
            raise ApiBadRequest(_('字段：sn，不能为空'), 1002)
        if not component_sns:
            #. odoo-python
            raise ApiBadRequest(_('字段：componentSns，不能为空'), 1002)
        if not work_station:
            #. odoo-python
            raise ApiBadRequest(_('字段：workStation，不能为空'), 1002)
        workcenter = self._resolve_workcenter(work_station, 'workStation')
        company = workcenter.company_id or self.env.company
        self = self.with_company(company)
        if external_event_id:
            replay = self._event_replay(UNBIND_ENDPOINT, external_event_id)
            if replay:
                return replay
        unit = self._find_unit_on_active_mo(sn_name)
        if not unit:
            #. odoo-python
            raise ApiNotFound(_('SN：%s，不存在', sn_name), 1014)
        if employee_code:
            self._resolve_employee(employee_code, 'employee')
        # 仅活单可解：完工/取消的制造订单上不再拆件
        if unit.mo_id and unit.mo_id.state in ('done', 'cancel'):
            #. odoo-python
            raise ApiUnprocessable(_(
                '工单：%s，已关闭，不能解绑组件', unit.mo_id.name))
        unique_sns = list(dict.fromkeys(component_sns))
        rows = self._find_component_rows(unit, unique_sns)
        bound = (set(rows.mapped('component_sn'))
                 | set(rows.mapped('child_unit_id.sn'))
                 | set(rows.mapped('lot_id.name')))
        missing = [sn for sn in unique_sns if sn not in bound]
        if missing:
            # 批量原子：任一组件无生效绑定 -> 整笔拒绝，不部分解绑
            #. odoo-python
            raise ApiUnprocessable(_(
                '组件：%s，未绑定于当前 SN', ', '.join(missing)))
        rows.unlink()
        response = {
            'ok': True,
            'sn': unit.sn,
            'unbound': len(rows),
        }
        if external_event_id:
            self._event_record(
                UNBIND_ENDPOINT, external_event_id, response, sn=unit.sn)
        return response

    @api.model
    def request_next_sn(self, payload):
        """POST /api/v1/next-sn.

        The live MO of the station hands out the next SN: the SN pool
        first (mes.sn.pool, marked assigned), then a dynamic barcode rule
        (mes.barcode.rule, scene 'sn'), and as a guaranteed fallback a
        freshly generated tracked unit on the MO (numbers never repeat)."""
        payload = payload or {}
        company = self._resolve_company(payload.get('M_DATA_AUTH'))
        self = self.with_company(company)
        workcenter = self._resolve_workcenter(payload.get('M_WORK_STATIONSN'))
        mo = self._find_live_mo(workcenter, company)
        sn = self._allocate_sn(mo)
        return {'ok': True, 'sn': sn, 'mes_order': mo.name}

    def _allocate_sn(self, mo):
        """Pool -> barcode rule -> tracked unit (never repeating)."""
        Pool = self.env['mes.sn.pool'].sudo()
        pool_domain = [
            ('active', '=', True),
            ('company_id', '=', mo.company_id.id),
            ('pool_type', '=', 'sn'),
        ]
        # pools bound to this MO or product win over generic ones
        pools = Pool.search(
            pool_domain + ['|', ('mo_id', '=', mo.id),
                           ('product_id', '=', mo.product_id.id)],
            order='id asc')
        pools += Pool.search(
            pool_domain + [('mo_id', '=', False), ('product_id', '=', False)],
            order='id asc')
        for pool in pools:
            if pool.available_count > 0:
                lines = pool.action_allocate(count=1, mo=mo)
                return lines[0].sn
        rule = self.env['mes.barcode.rule'].sudo().search([
            ('active', '=', True),
            ('scene', '=', 'sn'),
            ('company_id', '=', mo.company_id.id),
            ('segment_ids', '!=', False),
        ], order='id asc', limit=1)
        if rule:
            # the kernel rule reads its counter through raw SQL: flush the
            # previous allocation of this transaction first so repeated
            # next-sn calls never hand out the same number
            self.env['mes.barcode.rule'].sudo().flush_model(
                ['next_number', 'last_reset_key'])
            codes = rule.action_generate_codes(count=1, product=mo.product_id)
            if codes and codes[0]:
                return codes[0]
        units = mo.action_generate_mes_units(unit_type='pcba', qty=1)
        return units[:1].sn

    # ------------------------------------------------------------------
    # AOI endpoint (/api/v1/aoi/results)
    # ------------------------------------------------------------------
    def _aoi_primary_defect(self, details):
        """NG primary defect: best-effort link of the first confirmed
        defect line (its defectCode, then its defectName).

        Never rejects the upload (2026-11-02 user rule: no defect-code
        validation on device channels): an unmaintained code -- or a
        report carrying no confirmed line at all -- simply leaves the
        dictionary link empty."""
        for detail in details:
            if (detail.get('confirmedResult') or '').strip() == AOI_CONFIRMED_DEFECT:
                return self._find_defect_code(
                    detail.get('defectCode'), detail.get('defectName'))
        return self.env['mes.defect.code']

    @api.model
    def submit_aoi_result(self, payload):
        """AOI device upload: one call = AOI test record + station pass
        through the same kernel as scan-pass. machineName carries the
        work-center code and the company comes from the work center (the
        device contract has no M_DATA_AUTH).

        DIP-AOI aware: an optional workOrderNo runs the report on that
        order through the kernel's cross-order rules. Without it the legacy
        resolution stays, except that a done (SMT) unit scanned at a station
        matching another open order's start node is dynamically claimed
        onto that order (one code through both orders)."""
        payload = payload or {}
        for field_name in AOI_REQUIRED_FIELDS:
            if not str(payload.get(field_name) or '').strip():
                #. odoo-python
                raise ApiBadRequest(
                    _('字段：%s，不能为空', field_name), 1002)
        details = [detail for detail in (payload.get('defectDetails') or [])
                   if isinstance(detail, dict)]
        for index, detail in enumerate(details):
            for field_name in ('defectCode', 'defectName', 'confirmedResult'):
                if not str(detail.get(field_name) or '').strip():
                    #. odoo-python
                    raise ApiBadRequest(_(
                        '字段：defectDetails[%s].%s，不能为空',
                        index, field_name), 1002)
        test_time = self._parse_iso_datetime(payload.get('testTime'), 'testTime')
        self._parse_iso_datetime(payload.get('createTime'), 'createTime')
        if (payload.get('retestTime') or '').strip():
            self._parse_iso_datetime(payload.get('retestTime'), 'retestTime')

        workcenter = self._resolve_workcenter(
            payload.get('machineName'), 'machineName')
        company = workcenter.company_id or self.env.company
        self = self.with_company(company)
        self._resolve_employee(payload.get('operator'), 'operator')
        result = self._normalize_result(
            payload.get('stationResult'), 'stationResult')
        sn = (payload.get('productSn') or '').strip()
        target_mo = self._resolve_payload_mo(payload, company)
        defect = self.env['mes.defect.code']
        if result == RESULT_FAIL:
            # 不良代码不校验（2026-11-02 用户口径）：字典缺口不再拒收，
            # 能解析的主码照链、解析不到留空；AOI 明细逐字落测试项与
            # raw_json 供人工事后补码
            defect = self._aoi_primary_defect(details)
        # idempotency gate BEFORE the station pass: a resent upload must
        # not pass the station a second time
        external_event_id = (payload.get('logCode') or '').strip() or (
            f"aoi:{payload.get('machineName')}:{sn}:"
            f"{payload.get('testTime')}")
        replay = self._event_replay(
            AOI_ENDPOINT, external_event_id, source_system='AOI')
        if replay:
            return replay
        if target_mo:
            unit = self.env['mes.unit'].sudo()._find_unit_by_barcode(
                sn, mo=target_mo)
            if unit:
                node = self._resolve_node(unit, workcenter)
            else:
                node = self._resolve_node_for_mo(target_mo, workcenter)
            pass_result = self.env['mes.unit'].sudo().action_scan_pass(
                sn=sn,
                node_id=node.id,
                workcenter_id=workcenter.id,
                result=result,
                defect_code_id=defect.id if defect else False,
                test_items=self._aoi_test_items(details),
                channel_no=(payload.get('fileName') or '').strip() or False,
                note=(payload.get('stationInfo') or '').strip() or False,
                mo_id=target_mo.id,
            )
            unit = self.env['mes.unit'].sudo().browse(pass_result['unit_id'])
        else:
            unit = self._resolve_or_create_unit(sn, workcenter, company)
            if unit.state == 'done':
                # 前段 done 的单板：当前工位挂着另一张活跃工单起始节点时
                # 动态认领（SMT -> DIP 一码到底），否则维持原有报错口径
                claim_mo = self._find_claim_target_mo(
                    workcenter, company, unit.mo_id)
                if claim_mo:
                    start_node = self._resolve_node_for_mo(claim_mo, workcenter)
                    unit = self.env['mes.unit'].sudo()._claim_unit_for_mo(
                        unit, claim_mo, start_node)
            node = self._resolve_node(unit, workcenter)
            pass_result = unit.action_pass(
                node=node,
                workcenter=workcenter,
                result=result,
                defect_code=defect,
                test_items=self._aoi_test_items(details),
                channel_no=(payload.get('fileName') or '').strip() or False,
                note=(payload.get('stationInfo') or '').strip() or False,
            )
        test_record = self._test_record_of(pass_result, unit, node)
        self._attach_raw_payload(test_record, payload, test_time=test_time)
        response = {
            'ok': True,
            'test_result_id': test_record.id if test_record else False,
        }
        self._event_record(
            AOI_ENDPOINT, external_event_id, response, sn=unit.sn,
            source_system='AOI',
            pass_log_id=pass_result.get('pass_log_id'),
            test_record_id=test_record.id if test_record else False)
        return response

    # ------------------------------------------------------------------
    # Laser endpoint (/api/v1/laser/print-requests)
    # ------------------------------------------------------------------
    LASER_MAX_QUANTITY = 10000

    @api.model
    def submit_laser_print_request(self, payload):
        """Laser printer batch SN reservation: workOrderNo -> the MO's unit
        sequence (shared with next-sn, numbers never repeat). Optional
        panelQty groups the printed SNs into panel units in generation
        order (a trailing short panel is created as-is). Every printed SN
        lands a print task on mes.label.print.log when a scene 'sn' label
        template is configured."""
        payload = payload or {}
        company = self._resolve_company(payload.get('M_DATA_AUTH'))
        self = self.with_company(company)
        work_order_no = (payload.get('workOrderNo') or '').strip()
        if not work_order_no:
            #. odoo-python
            raise ApiBadRequest(_('字段：workOrderNo，不能为空'), 1002)
        production = self.env['mrp.production'].sudo().search([
            ('name', '=', work_order_no),
            ('company_id', '=', company.id),
        ], limit=1)
        if not production:
            #. odoo-python
            raise ApiNotFound(
                _('工单：%s，不存在', work_order_no), 1015)
        raw_quantity = payload.get('quantity')
        if isinstance(raw_quantity, float) and not raw_quantity.is_integer():
            raw_quantity = None
        try:
            quantity = int(raw_quantity)
        except (TypeError, ValueError):
            quantity = 0
        if quantity < 1 or quantity > self.LASER_MAX_QUANTITY:
            #. odoo-python
            raise ApiUnprocessable(_(
                '数量：%s，取值非法，必须为不大于 %s 的正整数',
                raw_quantity, self.LASER_MAX_QUANTITY))
        raw_panel_qty = payload.get('panelQty') or 0
        if isinstance(raw_panel_qty, float) and not raw_panel_qty.is_integer():
            raw_panel_qty = -1
        try:
            panel_qty = int(raw_panel_qty)
        except (TypeError, ValueError):
            panel_qty = -1
        if panel_qty < 0:
            #. odoo-python
            raise ApiUnprocessable(
                _('拼版数量：%s，取值非法，必须为非负整数', raw_panel_qty))
        self._resolve_employee(payload.get('operator'), 'operator')

        units = production.action_generate_mes_units(
            unit_type='pcba', qty=quantity)
        serial_numbers = units.mapped('sn')
        if panel_qty > 0:
            self._group_into_panels(units, panel_qty, production)
        self._record_print_logs(units, production)
        return {
            'ok': True,
            'productSnList': serial_numbers,
            'quantity': quantity,
            'panelQty': panel_qty,
        }

    def _group_into_panels(self, units, panel_qty, production):
        """Generation-order chunks -> panel units carrying the printed
        boards as children (the kernel's panel pass drives them)."""
        route = production.mes_route_id
        start_nodes = route._get_start_nodes() if route \
            else self.env['mes.route.node']
        Unit = self.env['mes.unit'].sudo()
        for start in range(0, len(units), panel_qty):
            chunk = units[start:start + panel_qty]
            Unit.create({
                'sn': f'{chunk[0].sn}-PNL',
                'unit_type': 'panel',
                'mo_id': production.id,
                'product_id': production.product_id.id,
                'route_id': route.id,
                'allowed_next_node_ids': [
                    fields.Command.set(start_nodes.ids)],
                'child_ids': [fields.Command.set(chunk.ids)],
                'company_id': production.company_id.id,
            })

    def _record_print_logs(self, units, production):
        """One mes.label.print.log print task per reserved SN (scene 'sn'
        template, company scoped); skipped when no template is
        maintained -- SN reservation itself never depends on labels."""
        template = self.env['mes.label.template'].sudo(
        ).find_matching_template(
            scene='sn', product=production.product_id,
            company=production.company_id)
        if not template:
            return
        PrintLog = self.env['mes.label.print.log'].sudo()
        for unit in units:
            PrintLog.create({
                'template_id': template.id,
                'barcode_val': unit.sn,
                'unit_id': unit.id,
                'print_seq': 1,
                'state': 'printed',
                'company_id': production.company_id.id,
            })

    # ------------------------------------------------------------------
    # Device login endpoint (/api/v1/auth/check)
    # ------------------------------------------------------------------
    @api.model
    def auth_check(self, payload, credential=None):
        """Device operator login: real Odoo credentials (userName/password)
        + organization membership + employee precheck (the same employee
        rules as scan-pass, so a login that passes will pass stations).
        Without userName/password the call is a pure health probe. The
        controller hands the raw password in ``credential`` and passes a
        redacted payload copy, so the request log never stores it."""
        payload = payload or {}
        credential = credential or {}
        company = self._resolve_company(payload.get('M_DATA_AUTH'))
        self = self.with_company(company)
        user_name = (payload.get('userName') or '').strip()
        password = credential.get('password') or ''
        if not user_name and not password:
            # pure health probe
            return {}
        if not user_name:
            #. odoo-python
            raise ApiBadRequest(_('字段：userName，不能为空'), 1002)
        if not password:
            #. odoo-python
            raise ApiBadRequest(_('字段：password，不能为空'), 1002)
        try:
            self.env['res.users'].sudo().authenticate(
                {'type': 'password', 'login': user_name,
                 'password': password},
                {'interactive': False})
        except AccessDenied:
            #. odoo-python
            raise ApiUnauthorized(
                _('账号：%s，密码错误或账号不存在', user_name), 1031)
        user = self.env['res.users'].sudo().search(
            [('login', '=', user_name)], limit=1)
        if not user or company.id not in user.company_ids.ids:
            #. odoo-python
            raise ApiForbidden(
                _('账号：%s，无该操作权限', user_name), 1032)
        employee = self.env['hr.employee'].sudo().search([
            ('user_id', '=', user.id),
            ('company_id', '=', company.id),
        ], limit=1)
        if not employee:
            #. odoo-python
            raise ApiNotFound(_('员工：%s，不存在', user_name), 1013)
        return {
            'userName': user_name,
            'employeeName': employee.name,
        }

    # ------------------------------------------------------------------
    # Dictionary endpoints (frozen device contracts: /api/v1/... search)
    # ------------------------------------------------------------------
    @api.model
    def search_mes_orders(self, payload):
        """work_order (manufacturing-order keyword) -> flat list of the
        un-cancelled manufacturing-order numbers (the lean kernel has a
        single order level: mrp.production)."""
        payload = payload or {}
        company = self._resolve_company(payload.get('M_DATA_AUTH'))
        self = self.with_company(company)
        keyword = (payload.get('work_order') or '').strip()
        if not keyword:
            #. odoo-python
            raise ApiBadRequest(_('字段：work_order，不能为空'), 1002)
        productions = self.env['mrp.production'].sudo().search([
            ('name', 'ilike', keyword),
            ('company_id', '=', company.id),
            ('state', '!=', 'cancel'),
        ], order='id desc')
        return productions.mapped('name')

    @api.model
    def search_work_centers(self, payload):
        """work_station keyword (empty = all) -> [[code, name]] pairs; the
        code column is the MES station_code (legacy Odoo code as
        fallback)."""
        payload = payload or {}
        company = self._resolve_company(payload.get('M_DATA_AUTH'))
        self = self.with_company(company)
        keyword = (payload.get('work_station') or '').strip()
        domain = [('company_id', '=', company.id)]
        if keyword:
            or_leaves = [('name', 'ilike', keyword)] + [
                (field_name, 'ilike', keyword)
                for field_name in self._workcenter_code_fields()]
            # prefix-notation OR: company + every station identifier
            domain = ['|'] * len(or_leaves) + domain + or_leaves
        workcenters = self.env['mrp.workcenter'].sudo().search(
            domain, order='station_code asc, code asc, id asc')
        return [[
            wc.station_code or wc.code or '', wc.name or '']
            for wc in workcenters]

    @api.model
    def search_defect_codes(self, payload):
        """err_name keyword (empty = all) -> [[code, name]] pairs (the
        kernel defect dictionary is company-shared)."""
        payload = payload or {}
        self._resolve_company(payload.get('M_DATA_AUTH'))
        keyword = (payload.get('err_name') or '').strip()
        domain = []
        if keyword:
            domain = [
                '|', ('code', 'ilike', keyword), ('name', 'ilike', keyword)]
        defects = self.env['mes.defect.code'].sudo().search(
            domain, order='code asc, id asc')
        return [[d.code or '', d.name or ''] for d in defects]
