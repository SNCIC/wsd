"""EIP collection staging: one row per completed station pass.

The row is born in the same transaction as the pass itself
(mes.pass.log create hook) and carries the EIP common fields
verbatim. Value columns are filled by three extraction buckets:

* bucket 1 -- test items by item name (value mapping,
  filled at the test-record backfill phase);
* bucket 2 -- device zone packets (reflow/wave), nearest packet before
  the pass, zone-name mapping, max per field / min for cooling;
* bucket 3 -- aging-room temperature points inside the pass
  check-in..check-out window (built-in logic, one line per point).

State machine: pending (default) -> qualified (cleansed, snapshots in
the outbox) / rejected (gates failed, reason kept) -> delivered (taken
by the gateway, frozen forever). Cleansing never rewrites the raw
columns; corrections ride along at synthesis (see eip_clean_engine).
"""
import logging
from datetime import timedelta

from odoo import _, api, fields, models
from odoo import Command
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


def _eip_limit_text(value):
    """mes.test.item float limit -> the EIP line snapshot text."""
    return '%g' % value if value else ''


def _eip_number_text(number):
    """Transform result -> wide-table text: integral values lose the
    '.0' (IDs like table numbers must stay plain digits)."""
    if float(number).is_integer():
        return '%d' % int(number)
    return str(number)


def _eip_item_text(item):
    """mes.test.item measured value -> the EIP line snapshot text:
    the verbatim text when the device sent one, else the number
    (fixed-point, never scientific notation -- IDs like table numbers
    must stay readable)."""
    if item.measured_text:
        return item.measured_text
    if item.measured_val:
        text = '%.10f' % item.measured_val
        return text.rstrip('0').rstrip('.') or '0'
    return ''


def _eip_item_raw_line(item):
    """One-line raw audit of a mes.test.item line."""
    return '%s[%s..%s] = %s' % (
        item.item_code, _eip_limit_text(item.lower_limit),
        _eip_limit_text(item.upper_limit), _eip_item_text(item))


AGING_INFO_CODE = '1011'

# the backfill cron re-runs the extractor on pending rows of this window
BACKFILL_WINDOW_HOURS = 24

# EIP info code -> zone-packet model (bucket 2)
ZONE_PACKET_MODELS = {
    '1009': 'sn.wsd.device.reflow.record',
    '1010': 'sn.wsd.device.wave.record',
}

# parameter-setting interfaces whose plant / nameplate codes come from
# the unit archive (mes.unit) instead of any value mapping
UNIT_IDENTITY_CODES = ('1008', '2004')

# spec dictionary: the payload TEST_NAME of these interfaces is a fixed
# test-process name, not the station/node name (1007 keeps its
# per-point translated name)
TEST_PROCESS_NAMES = {
    '1002': '试验过程-耐压测试',
    '1004': '试验过程-日计时误差',
    '1008': '试验过程-参数设置',
    '2003': '试验过程-耐压测试',
    '2004': '试验过程-参数设置',
}


class EipPassRecord(models.Model):
    _name = 'sn.wsd.eip.pass.record'
    _description = 'EIP Station Pass Collection Record'
    _order = 'check_time desc, id desc'
    _rec_name = 'test_code'
    _check_company_auto = True

    # ----- anchors (snapshot columns keep the row self-contained) -----
    company_id = fields.Many2one(
        'res.company', required=True, default=lambda self: self.env.company,
        index=True)
    pass_log_id = fields.Many2one(
        'mes.pass.log', string='Pass Log',
        ondelete='set null', index=True,
        help='The station-pass ledger row this collection row was born '
             'from; unique anchor (dropping the pass log keeps the row, '
             'drops the anchor).')
    unit_id = fields.Many2one(
        'mes.unit', string='SN', ondelete='set null', index=True)
    sn_name = fields.Char(string='SN (snapshot)', index=True)
    mo_id = fields.Many2one(
        'mrp.production', string='Manufacturing Order',
        ondelete='set null', index=True, check_company=True)
    work_order_no = fields.Char(
        string='Work Order No', index=True,
        help='EIP WORK_ORDER_CODE: MO name snapshot.')
    production_order_no = fields.Char(
        string='Production Order No', index=True,
        help='EIP PRODUCTION_ORDER_ID: manufacturing order name snapshot.')
    node_id = fields.Many2one(
        'mes.route.node', string='Process Node', ondelete='set null',
        index=True)
    workcenter_id = fields.Many2one(
        'mrp.workcenter', string='Work Center', ondelete='set null',
        index=True)
    equipment_id = fields.Many2one(
        'maintenance.equipment', string='Equipment', ondelete='set null',
        index=True,
        help='Report device (M_DEVICE_SN) when known, else the equipment '
             'bound to the work center.')
    test_result_id = fields.Many2one(
        'mes.test.record', string='Test Result',
        ondelete='set null', index=True,
        help='Device report this row was enriched from (report channel).')
    aging_in_time = fields.Datetime(
        string='Aging Check-In', index=True, copy=False,
        help='Snapshot of the unit aging check-in time taken at pass '
             'time: bucket-3 rebuilds the aging window from it after the '
             'kernel clears the live check-in stamp.')

    # ----- EIP common export columns -----
    info_type_code = fields.Char(
        string='Info Type Code', required=True, index=True,
        help='EIP INFO_TYPE_CODE, from the operation code mapping.')
    standard_version = fields.Integer(default=2, required=True)
    device_no = fields.Char(
        string='Device No', index=True,
        help='EIP DEVICE_NO: device chain -- report device code, else the '
             'work-center equipment code, else the work-center code.')
    test_code = fields.Char(
        string='Test Code', required=True, index=True,
        help='EIP TEST_CODE: unique per inspection '
             '("<info code>-<history id>").')
    model_code = fields.Char(
        string='Model Code',
        help='EIP MODEL_CODE: product specification, falling back to the '
             'drawing number.')
    pcb_code = fields.Char(
        string='PCB Code', index=True,
        help='EIP PCB_CODE: the SN itself (empty for 1011, the aging '
             'interface has no board identity).')
    test_name = fields.Char(
        string='Test Name', help='EIP TEST_NAME: the operation name.')
    check_time = fields.Datetime(
        string='Check Time', index=True,
        help='EIP CHECK_TIME: the pass leave time.')
    create_time = fields.Datetime(
        string='Create Time', default=fields.Datetime.now,
        help='EIP CREATE_TIME: when the row entered the MES.')
    upload_time = fields.Datetime(
        string='Upload Time',
        help='EIP UPLOAD_TIME: stamped when the collection system takes '
             'the row (pull endpoint, separate project).')
    conclusion = fields.Integer(
        string='Conclusion', index=True,
        help='EIP CONCLUSION: 0 pass, 1 fail.')
    spec_family = fields.Selection(
        selection=[
            ('meter', 'Electricity Meter'),
            ('collector', 'Collection Device'),
        ],
        string='Device Category', index=True,
        help='Production-data spec this row belongs to, resolved per '
             'product via the material mapping subclass (30002 meter / '
             '30001 collector). Empty = unmapped product: the row is '
             'kept but served by no interface until the mapping exists.')

    # ----- cleansing (eip_clean_engine) -----
    clean_time = fields.Datetime(
        string='Clean Time',
        help='Last cleansing pass; doubles as the payload UPLOAD_TIME '
             '(the moment the row became fetchable).')
    clean_note = fields.Text(
        string='Clean Note',
        help='Rejection reasons of the last cleansing pass (missing '
             'required fields, limit failures).')

    # ----- value columns (three extraction buckets) -----
    current_value = fields.Float(string='Battery Current (uA)', digits=(10, 3))
    warming_zone = fields.Float(string='Warming Zone (C)', digits=(10, 1))
    constant_temperature_zone = fields.Float(
        string='Constant Temperature Zone (C)', digits=(10, 1))
    welding_zone = fields.Float(string='Welding Zone (C)', digits=(10, 1))
    cooling_zone = fields.Float(string='Cooling Zone (C)', digits=(10, 1))
    preheating_area = fields.Float(
        string='Preheating Area (C)', digits=(10, 1))
    agingroom_temperature = fields.Float(
        string='Aging Room Temperature (C)', digits=(10, 1),
        help='Window average for a quick glance; the pull endpoint ships '
             'one data row per point from the aging lines.')
    standard_value = fields.Float(
        string='Standard Value (C)', digits=(10, 1),
        help='Source pending decision; left empty for now.')
    check_duration = fields.Char(string='Check Duration (s)')
    testing_voltage = fields.Char(string='Testing Voltage (V)')
    leakage_current = fields.Float(
        string='Leakage Current (mA)', digits=(10, 3))
    average_error_type = fields.Char(string='Average Error Type')
    average_error = fields.Float(string='Average Error', digits=(10, 3))
    allowable_error = fields.Char(string='Allowable Error')
    real_error = fields.Float(string='Real Error', digits=(10, 3))
    software_version = fields.Char(string='Software Version')
    plant_code = fields.Char(string='Plant Code')
    nameplate_code = fields.Char(string='Nameplate Code')
    table_no = fields.Char(string='Table No')
    table_address = fields.Char(string='Table Address')
    asset_management_no = fields.Char(string='Asset Management No')
    # collection-device spec (2xxx) additions
    measured_value = fields.Float(
        string='Measured Value (V)', digits=(10, 1),
        help='2006 AC analog: measured voltage of the window.')
    error_value = fields.Float(
        string='Error Value', digits=(10, 2),
        help='2006 AC analog: error of the window.')
    logic_address = fields.Char(
        string='Logic Address',
        help='2004 parameter setting & query: device logical address.')
    bureau_num = fields.Char(
        string='Bureau Number',
        help='2004 parameter setting & query: grid-issued device '
             'number (lower nameplate).')

    # ----- raw material inspection (1012..1018 / 2011..2014) -----
    # ----- state / metadata -----
    state = fields.Selection(
        selection=[
            ('pending', 'Pending'),
            ('qualified', 'Qualified'),
            ('rejected', 'Rejected'),
            ('delivered', 'Delivered'),
        ],
        required=True, default='pending', index=True,
        help='Pending: waiting for cleansing. Qualified: cleansed, '
             'snapshots in the outbox. Rejected: a gate failed, reason '
             'kept. Delivered: taken by the gateway, frozen -- no '
             'extraction or cleansing touches a delivered row.')
    values_extracted = fields.Boolean(
        default=False,
        help='Set once a configured extraction pass ran on this row.')
    note = fields.Char(string='Note')

    line_ids = fields.One2many(
        'sn.wsd.eip.pass.record.line', 'record_id', string='Lines')
    lines_count = fields.Integer(
        string='Detail Lines', compute='_compute_lines_count',
        help='Test-detail / aging-point lines of this row: the '
             'per-inspection completeness glance (aging wants at least '
             '6 points per order).')

    def _compute_lines_count(self):
        for record in self:
            record.lines_count = len(record.line_ids)
    outbox_ids = fields.One2many(
        'sn.wsd.eip.collect.outbox', 'source_id', string='Outbox Records')
    fix_ids = fields.One2many(
        'sn.wsd.eip.clean.fix', 'source_id', string='Corrections')

    _pass_log_uniq = models.Constraint(
        'unique(company_id, pass_log_id, info_type_code)',
        'This station-pass row is already collected for this interface.',
    )

    # the only columns the delivery stamp itself may write on an
    # already-delivered row -- everything else is frozen forever
    DELIVERY_WRITE_KEYS = frozenset({'state', 'upload_time'})

    def write(self, vals):
        if any(record.state == 'delivered' for record in self)                 and any(key not in self.DELIVERY_WRITE_KEYS for key in vals):
            raise UserError(_(
                'Delivered rows are frozen: the gateway already took '
                'them, nothing can be edited afterwards.'))
        return super().write(vals)

    # ------------------------------------------------------------------
    # spec family (which production-data spec a row belongs to)
    # ------------------------------------------------------------------
    @api.model
    def _eip_resolve_family(self, product, company):
        """meter / collector via the material mapping subclass
        (30002 / 30001); False when the product is unmapped."""
        if not product:
            return False
        mapping = self.env['sn.wsd.eip.material.mapping'].search([
            ('company_id', '=', company.id),
            ('material_code', '=', product.default_code),
            ('subclass_id', '!=', False),
        ], limit=1)
        if not mapping:
            return False
        return {
            '30002': 'meter',
            '30001': 'collector',
        }.get(mapping.subclass_id.code, False)

    def _eip_backfill_family(self):
        """Resolve the family of rows captured before the mapping was
        maintained; the first cleansing pass backfills them naturally."""
        for record in self.filtered(
                lambda item: not item.spec_family
                and item.state != 'delivered'):
            order = record.mo_id
            family = self._eip_resolve_family(
                order.product_id if order else None, record.company_id)
            if family:
                record.spec_family = family

    @api.model
    def _eip_mapping_node_pool(self, node):
        """A node plus its clones: route versions and MO-override forks
        keep the route code and node code, so a mapping maintained on
        the standard node keeps feeding the forked ones."""
        pool = node
        if node.route_id.code and node.code:
            pool |= self.env['mes.route.node'].search([
                ('code', '=', node.code),
                ('route_id.code', '=', node.route_id.code),
            ])
        return pool

    # ------------------------------------------------------------------
    # capture (phase 1 -- same transaction as the pass)
    # ------------------------------------------------------------------
    def _capture_from_pass_log(self, pass_logs):
        """Create one collection row per completed pass and mapped EIP
        code (a station feeding several interfaces spawns one row per
        code), then run the in-DB extraction buckets (zone packets,
        aging points). The operation mapping is spec-family aware: the
        family resolves per product, legacy single-row setups fall back
        meter-first."""
        Mapping = self.env['sn.wsd.eip.operation.mapping']
        records = self
        for log in pass_logs:
            node = log.node_id
            mo = log.mo_id
            if not node:
                continue
            product = mo.product_id
            family = self._eip_resolve_family(product, log.company_id)
            node_pool = self._eip_mapping_node_pool(node)
            mappings = Mapping
            if family:
                mappings = Mapping.search([
                    ('node_id', 'in', node_pool.ids),
                    ('family', '=', family),
                    ('company_id', 'in', [log.company_id.id, False]),
                ])
            if not mappings:
                # legacy single-family lines (or an unmapped product):
                # deterministic meter-first fallback -- every mapping of
                # the fallback family fires, so a multi-code station
                # keeps producing all its rows
                for fallback in ('meter', 'collector'):
                    mappings = Mapping.search([
                        ('node_id', 'in', node_pool.ids),
                        ('family', '=', fallback),
                        ('company_id', 'in', [log.company_id.id, False]),
                    ])
                    if mappings:
                        break
            if not mappings:
                continue
            # normalized numbers: an MO linked to the EIP work order
            # ledger reports the ledger numbers (the SMT / DIP /
            # assembly lines of one product converge on one work order);
            # an unlinked MO keeps its own numbers
            numbers = self.env[
                'sn.wsd.eip.work.order']._eip_resolve_normalized(mo)
            work_order_no = numbers[0] if numbers else mo.name
            production_order_no = (
                (numbers[1] or mo.name) if numbers else mo.name)
            workcenter = log.workcenter_id
            # device chain level 2: the equipment bound to the work
            # center (maintenance.equipment, first bound)
            equipment = workcenter.equipment_ids[:1]
            unit = log.unit_id
            for mapping in mappings.sorted('info_code'):
                if self.search_count([
                        ('pass_log_id', '=', log.id),
                        ('company_id', '=', log.company_id.id),
                        ('info_type_code', '=', mapping.info_code)]):
                    continue
                records |= self.create({
                    'company_id': log.company_id.id,
                    'pass_log_id': log.id,
                    'unit_id': unit.id,
                    'sn_name': unit.sn,
                    'mo_id': mo.id,
                    'work_order_no': work_order_no,
                    'production_order_no': production_order_no,
                    'node_id': node.id,
                    'workcenter_id': workcenter.id,
                    'equipment_id': equipment.id,
                    'info_type_code': mapping.info_code,
                    'spec_family': family,
                    'device_no': (
                        equipment.equipment_code
                        or workcenter.station_code or workcenter.code),
                    'test_code': f'{mapping.info_code}-{log.id}',
                    'model_code': (
                        product.material_specification
                        or product.default_code),
                    'pcb_code': (
                        unit.sn
                        if mapping.info_code != AGING_INFO_CODE else False),
                    'test_name': (
                        TEST_PROCESS_NAMES.get(mapping.info_code)
                        or node.name),
                    'check_time': log.pass_time,
                    'conclusion': 1 if log.result == 'fail' else 0,
                    'aging_in_time': unit.aging_checkin_at,
                })
        # single writer for every trigger: the extraction guards
        # (state / bucket / fill-empty) live inside, callers cannot
        # bypass them
        records._apply_value_extraction()

    # ------------------------------------------------------------------
    # enrichment (phase 2 -- report channel backfill)
    # ------------------------------------------------------------------
    def _enrich_from_test_result(self, test_results):
        """Backfill rows from freshly ingested reports (hook: the
        mes.test.record create -- the report channel lands it after
        the pass, items included). An already-linked pass is only
        re-extracted; an unlinked pass is matched by same SN + same
        process node, and EVERY unlinked collection row of that pass is
        linked: a multi-code station spawns one row per interface and
        the single device report feeds them all (each row extracts its
        own code's value mappings). The report device wins over the
        work-center chain."""
        records = self
        Equipment = self.env['maintenance.equipment']
        for result in test_results:
            rows = self.search([
                ('test_result_id', '=', result.id),
                ('company_id', '=', result.company_id.id),
            ])
            if not rows:
                if not result.unit_id or not result.node_id:
                    continue
                rows = self.search([
                    ('unit_id', '=', result.unit_id.id),
                    ('node_id', '=', result.node_id.id),
                    ('test_result_id', '=', False),
                    ('company_id', '=', result.company_id.id),
                ], order='id desc')
                if not rows:
                    continue
                vals = {'test_result_id': result.id}
                if result.equipment_code:
                    equipment = Equipment._eam_match_equipment_code(
                        result.equipment_code,
                        company_id=result.company_id.id)
                    if equipment:
                        vals['equipment_id'] = equipment.id
                    if row.info_type_code not in ZONE_PACKET_MODELS:
                        # zone rows (1009/1010) join temperature packets
                        # by the oven device captured from the work
                        # center -- the report device (e.g. the AOI
                        # tester upstream of the oven) must not
                        # overwrite it
                        vals['device_no'] = (
                            result.equipment_code or rows[:1].device_no)
                rows.write(vals)
            records |= rows
            for row in rows:
                # detail snapshot once (the report is immutable)
                if result.item_ids and not row.line_ids.filtered(
                        lambda line: line.line_type == 'test_detail'):
                    row.line_ids = [Command.create({
                        'line_type': 'test_detail',
                        'sequence': index,
                        'project_name': item.item_name,
                        'lower_limit': _eip_limit_text(
                            item.lower_limit),
                        'upper_limit': _eip_limit_text(
                            item.upper_limit),
                        'actual_value': _eip_item_text(item),
                        'item_result': (
                            'ng' if item.item_result == 'fail' else 'ok'),
                        'raw_line': _eip_item_raw_line(item),
                    }) for index, item in enumerate(
                        result.item_ids, start=1)]
        records._apply_value_extraction()

    # ------------------------------------------------------------------
    # extraction (single entry point for capture / backfill / cron)
    # ------------------------------------------------------------------
    def _apply_value_extraction(self):
        """Run every extraction bucket on ``self``. Each bucket is
        individually tolerant: an error is logged, never raised --
        collection must not disturb the pass flow. Skeleton rows from
        the gap backfill carry human-entered truth: no bucket may
        recompute over them."""
        self = self.filtered(lambda record: not record.is_manual_import)
        if not self:
            return
        try:
            self._extract_test_details()
        except Exception as exc:  # noqa: BLE001 -- deliberate tolerance
            _logger.warning('EIP detail extraction failed: %s', exc)
        try:
            self._extract_device_zones()
        except Exception as exc:  # noqa: BLE001 -- deliberate tolerance
            _logger.warning('EIP zone extraction failed: %s', exc)
        try:
            self._extract_aging_points()
        except Exception as exc:  # noqa: BLE001 -- deliberate tolerance
            _logger.warning('EIP aging extraction failed: %s', exc)
        try:
            self._fill_unit_identity()
        except Exception as exc:  # noqa: BLE001 -- deliberate tolerance
            _logger.warning('EIP unit identity fill failed: %s', exc)

    def _fill_unit_identity(self):
        """Unit-archive identity fill for parameter-setting rows: the
        plant code is the unit's own SN, the nameplate code is the
        external (nameplate) SN bound on the unit -- both straight from
        mes.unit, no value mapping involved. Fill-empty only."""
        for record in self.filtered(
                lambda row: row.info_type_code in UNIT_IDENTITY_CODES
                and row.unit_id):
            unit = record.unit_id
            record._fill_empty_values({
                'plant_code': unit.sn,
                'nameplate_code': unit.external_sn,
            })

    def _extract_test_details(self):
        """Bucket 1: map the test items of the row's own report by
        item name onto EIP fields. Fill-empty only -- the source is
        the immutable report this row is linked to, recomputation has no
        gain; the first mapping that matches an item name wins."""
        Mapping = self.env['sn.wsd.eip.value.mapping']
        for record in self:
            if record.state == 'delivered':
                continue
            result = record.test_result_id
            if not result:
                continue
            mappings = Mapping.search([
                ('info_type_code', '=', record.info_type_code),
                ('source_kind', '=', 'detail_item'),
                ('company_id', 'in', [record.company_id.id, False]),
            ])
            if not mappings:
                continue
            values = {}
            for mapping_index, mapping in enumerate(mappings):
                if mapping.eip_field in values:
                    continue
                item = result.item_ids.filtered(
                    lambda line: line.item_name == mapping.source_key)[:1]
                if not item and not record[mapping.eip_field]:
                    # mixed-equipment stations: a pass carries only one
                    # device's report (verification OR parameter
                    # setting) while the interface needs items of both
                    # -- fall back to the nearest other report of the
                    # same unit at the same node
                    item = self.env['mes.test.item'].search([
                        ('test_record_id.unit_id', '=', result.unit_id.id),
                        ('test_record_id.node_id', '=', result.node_id.id),
                        ('item_name', '=', mapping.source_key),
                    ], order='test_record_id desc, id desc', limit=1)
                if item:
                    actual = _eip_item_text(item)
                    low = _eip_limit_text(item.lower_limit)
                    up = _eip_limit_text(item.upper_limit)
                    if mapping.transform_code:
                        # transform contract: cleanse the raw item value
                        # before it lands in the wide-table column
                        try:
                            number, err = mapping._eip_call_transform(
                                actual, low, up, item.item_name,
                                mapping_index,
                                {'project_name': item.item_name,
                                 'lower_limit': low,
                                 'upper_limit': up,
                                 'actual_value': actual})
                        except Exception as exc:  # noqa: BLE001 -- one mapping must not break the row
                            _logger.warning(
                                'EIP transform failed for %s: %s',
                                mapping.source_key, exc)
                            continue
                        if err or number is None:
                            continue
                        values[mapping.eip_field] = _eip_number_text(number)
                        line = record.line_ids.filtered(
                            lambda row: row.line_type == 'test_detail'
                            and row.project_name == item.item_name)[:1]
                        if line:
                            line.cleansed_value = _eip_number_text(number)
                    else:
                        values[mapping.eip_field] = actual
            if record._fill_empty_values(values):
                record.values_extracted = True

    def _extract_device_zones(self):
        """Bucket 2: for reflow (1009) / wave (1010) rows, take the
        nearest zone packet of the pass device at or before the check
        time, match zones by mapped name, aggregate max per field
        (cooling zone: min). Recompute-and-overwrite: a later, nearer
        packet supersedes the value taken at capture time."""
        Mapping = self.env['sn.wsd.eip.value.mapping']
        for record in self:
            packet_model = ZONE_PACKET_MODELS.get(record.info_type_code)
            if not packet_model or record.state == 'delivered':
                continue
            mappings = Mapping.search([
                ('info_type_code', '=', record.info_type_code),
                ('source_kind', '=', 'device_zone'),
                ('company_id', 'in', [record.company_id.id, False]),
            ])
            if not mappings or not record.device_no or not record.check_time:
                continue
            packet = self.env[packet_model].search([
                ('device_sn', '=', record.device_no),
                ('collect_time', '<=', record.check_time),
            ], order='collect_time desc, id desc', limit=1)
            if not packet:
                continue
            zones = {
                zone.zone_name: zone.temperature
                for zone in packet.zone_line_ids}
            values = {}
            for mapping in mappings:
                temperature = zones.get(mapping.source_key)
                if temperature is None:
                    continue
                current = values.get(mapping.eip_field)
                if current is None:
                    values[mapping.eip_field] = temperature
                elif mapping.eip_field == 'cooling_zone':
                    values[mapping.eip_field] = min(current, temperature)
                else:
                    values[mapping.eip_field] = max(current, temperature)
            if values:
                record.write(values)
                record.values_extracted = True

    def _extract_aging_points(self):
        """Bucket 3 (built-in): for aging rows, rebuild the aging lines
        from every temperature point of the pass device inside the
        check-in..check-out window and refresh the window average.
        Rebuild is idempotent (the window never changes)."""
        Aging = self.env['sn.wsd.device.aging.record']
        Line = self.env['sn.wsd.eip.pass.record.line']
        for record in self:
            if record.info_type_code != AGING_INFO_CODE:
                continue
            if record.state == 'delivered':
                continue
            if not record.aging_in_time or not record.check_time:
                continue
            if not record.device_no:
                continue
            points = Aging.search([
                ('device_sn', '=', record.device_no),
                ('collect_time', '>=', record.aging_in_time),
                ('collect_time', '<=', record.check_time),
            ], order='collect_time asc, id asc')
            record.line_ids.filtered(
                lambda line: line.line_type == 'aging_point').unlink()
            if points:
                Line.create([{
                    'record_id': record.id,
                    'line_type': 'aging_point',
                    'point_time': point.collect_time,
                    'actual_value': f'{point.temperature:g}',
                } for point in points])
                record.agingroom_temperature = (
                    sum(points.mapped('temperature')) / len(points))
                record.values_extracted = True
            else:
                record.agingroom_temperature = 0.0

    def _fill_empty_values(self, values):
        """Fill-only-empty writer: existing values are never overwritten
        (bucket 1 semantics). Values are coerced to the column type;
        an unparsable number is skipped, never an error. Returns True
        when something was filled."""
        vals = {}
        for fname, value in values.items():
            field = self._fields.get(fname)
            if not field or self[fname]:
                continue
            if field.type == 'float':
                try:
                    vals[fname] = float(str(value).strip())
                except (TypeError, ValueError):
                    continue
            else:
                vals[fname] = value
        if vals:
            self.write(vals)
        return bool(vals)

    @api.model
    def _cron_backfill_pending_values(self):
        """Hourly backfill: re-run the extractor on recent pending rows.
        The one and only path for late packets/points and for rows
        created before a value mapping was configured. Idempotent by the
        bucket guards (2 recompute, 3 rebuild, 1 fill-empty; delivered
        frozen)."""
        since = fields.Datetime.now() - timedelta(hours=BACKFILL_WINDOW_HOURS)
        rows = self.search([
            ('state', '=', 'pending'),
            ('create_time', '>=', since),
        ])
        rows._apply_value_extraction()


class EipPassRecordLine(models.Model):
    """Point/detail snapshot of a collection row.

    aging_point lines: one per aging temperature point inside the pass
    window (point_time + actual_value; the pull endpoint ships one data
    row per point, at least 6 per order per spec).

    test_detail lines (batch 2): snapshot of the device test detail
    items the value extraction ran over, kept for audit.
    """
    _name = 'sn.wsd.eip.pass.record.line'
    _description = 'EIP Collection Record Line'
    _order = 'record_id, sequence, id'
    _check_company_auto = True

    record_id = fields.Many2one(
        'sn.wsd.eip.pass.record', required=True, ondelete='cascade',
        index=True)
    company_id = fields.Many2one(
        'res.company', related='record_id.company_id', store=True)
    line_type = fields.Selection(
        selection=[
            ('aging_point', 'Aging Point'),
            ('test_detail', 'Test Detail Item'),
        ],
        required=True, default='test_detail', index=True)
    sequence = fields.Integer(default=1)
    point_time = fields.Datetime(
        string='Point Time', help='Aging points only: collect time.')
    project_name = fields.Char(string='Project Name')
    lower_limit = fields.Char(string='Lower Limit')
    upper_limit = fields.Char(string='Upper Limit')
    actual_value = fields.Char(string='Actual Value')
    washed_value = fields.Char(
        string='Washed Value',
        help='Value after the mapping transform ran (audit of the '
             'wash); empty when no transform applied or it failed.')
    item_result = fields.Selection(
        selection=[('ok', 'OK'), ('ng', 'NG')], string='Item Result')
    raw_line = fields.Char(string='Raw Line')
    cleansed_value = fields.Char(
        string='Cleansed Value',
        help='Value after the mapping transform ran (audit of the '
             'raw-to-payload conversion).')
