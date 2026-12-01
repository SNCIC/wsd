"""Gap analysis and skeleton backfill of the collection rows.

The packing-storage side (nameplate bindings) proves which machines
really came out of a work order; the wide table proves which (SN,
interface) pairs were actually collected. The gap between the two is
what this file serves: a read-only diff (per interface / per SN, with
an "auto-fillable" hint when an unlinked device report is already in
the database) and a one-click generator of skeleton rows for the
picked gaps -- every anchor column prefilled, the values left for a
human with the real data, no value is ever invented here (user
decision 2026-11-30).
"""
from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .eip_clean_engine import (AC_ANALOG_TYPE_NAMES,
                               AVERAGE_ERROR_TYPE_NAMES)

# interfaces that expand from detail lines: their value columns are
# filled through the detail dialog, not the row cells
DETAIL_CODES = ('1007', '2006', '1011', '2010')
# interfaces whose detail set is a fixed platform name table: the
# generator pre-creates every line so the human only types values
FIELD_TABLE_CODES = ('1007', '2006')


def _eip_is_process_code(code):
    """The process interfaces only: 1001..1011 meters and 2001..2010
    collectors. The registry also carries the material / packing /
    shipping interfaces (1012.., 1090, 1091...) whose rows live in
    their own tables -- the wide-table gap never counts them."""
    try:
        number = int(code)
    except (TypeError, ValueError):
        return False
    return 1001 <= number <= 1011 or 2001 <= number <= 2010


class EipPassRecordGapFields(models.Model):
    _inherit = 'sn.wsd.eip.pass.record'

    is_manual_import = fields.Boolean(
        string='Manual Import', default=False, index=True, copy=False,
        help='True on skeleton rows born from the gap backfill: no '
             'pass anchor, human-entered values; the value extraction '
             'buckets and the backfill cron skip these rows.')

    has_detail_lines = fields.Boolean(
        string='Has Detail Lines', compute='_compute_has_detail_lines',
        help='True when the row carries detail lines (device report '
             'snapshot or the pre-built field table): the form shows '
             'the Detail Lines page for it.')

    @api.depends('line_ids')
    def _compute_has_detail_lines(self):
        for record in self:
            record.has_detail_lines = bool(record.line_ids)

    def action_open_details(self):
        """Detail dialog of a skeleton row. 1007/2006 open a locked
        field table (the generator pre-created every platform line,
        only the measured value is typed); 1011/2010 aging keeps the
        free line list (a time series has no fixed field set)."""
        self.ensure_one()
        xmlid = ('sn_wsd_eip.view_eip_pass_record_point_form'
                 if self.info_type_code in ('1011', '2010') else
                 'sn_wsd_eip.view_eip_pass_record_detail_form')
        return {
            'type': 'ir.actions.act_window',
            'name': _('Detail Lines'),
            'res_model': 'sn.wsd.eip.pass.record',
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(self.env.ref(xmlid).id, 'form')],
            'target': 'new',
        }


class EipPassRecordGap(models.Model):
    _inherit = 'sn.wsd.eip.pass.record'

    # ------------------------------------------------------------------
    # gap analysis (read-only)
    # ------------------------------------------------------------------
    @api.model
    def get_gap_summary(self, work_order_no):
        """The collection gap of one work order: packing-proved SNs x
        mapped interfaces minus the collected (SN, interface) pairs.
        Read-only, no row is created."""
        work_order_no = (work_order_no or '').strip()
        if not work_order_no:
            raise UserError(_('Type a work order number.'))
        company = self.env.company
        self.env.flush_all()
        # -- basis: the machines the packing side proves -------------
        pack_rows = self.env['sn.wsd.eip.pack.record'].sudo().search([
            ('company_id', '=', company.id),
            ('work_order_no', '=', work_order_no),
        ])
        basis = {}       # sn identity id -> name
        unlocated = []   # packing rows without any machine SN
        for pack in pack_rows:
            identity = pack.serial_identity_id or \
                pack.binding_id.bound_serial_identity_id
            if identity:
                basis[identity.id] = identity.name
            else:
                unlocated.append({
                    'test_code': pack.test_code,
                    'nameplate_code': pack.nameplate_code,
                    'storage_date': pack.storage_date and str(
                        pack.storage_date) or '',
                })
        # -- the family and the fixed interface set --------------------
        # user decision 2026-11-30: the EIP process codes ARE the
        # process set -- the active interfaces of the product's spec
        # family are the expectation, no order-route-mapping chain
        ledger = self.env['sn.wsd.eip.work.order'].sudo().search([
            ('company_id', '=', company.id),
            ('wo_no', '=', work_order_no),
        ], limit=1)
        order = ledger.mes_order_id.exists() if ledger else None
        family = self._eip_resolve_family(order.product_id, company) \
            if order else False
        # without a ledger link (or an unmapped product) there is no
        # family to expect against: the view only shows the basis
        degraded = not bool(family)
        expected = []
        if family:
            for interface in self.env[
                    'sn.wsd.eip.collect.interface'].sudo().search([
                        ('family', '=', family), ('active', '=', True)]):
                if not _eip_is_process_code(interface.code):
                    continue
                expected.append({
                    'code': interface.code,
                    'interface_name': interface.name,
                    'family': interface.family,
                })
        # -- collected: (sn key, code) of the work order --------------
        self.env.cr.execute(
            "SELECT COALESCE(si.name, r.sn_name), r.info_type_code "
            "FROM sn_wsd_eip_pass_record r "
            "LEFT JOIN sn_wsd_serial_identity si "
            "  ON si.id = r.serial_identity_id "
            "WHERE r.company_id = %s AND r.work_order_no = %s "
            "  AND COALESCE(si.name, r.sn_name) IS NOT NULL "
            "  AND COALESCE(si.name, r.sn_name) != ''",
            (company.id, work_order_no))
        collected = {(sn, code) for sn, code in self.env.cr.fetchall()}
        # -- the diff and the auto-fillable hint ----------------------
        by_code = {}
        by_sn = {}
        if basis and expected:
            # unlinked device reports already in the database (per SN):
            # those gaps could take real values through a device
            # re-push
            reports = set()
            self.env.cr.execute(
                "SELECT DISTINCT t.serial_identity_id "
                "FROM sn_wsd_mes_test_result t "
                "WHERE t.company_id = %s "
                "  AND t.serial_identity_id = ANY(%s)",
                (company.id, list(basis)))
            reports = {row[0] for row in self.env.cr.fetchall()}
            for item in expected:
                code = item['code']
                entry = by_code.setdefault(code, {
                    'code': code,
                    'interface_name': item['interface_name'],
                    'family': item['family'],
                    'base': len(basis), 'collected': 0, 'missing': 0,
                    'missing_sns': [],
                })
                for sn_id, sn_name in basis.items():
                    if (sn_name, code) in collected:
                        entry['collected'] += 1
                    else:
                        entry['missing'] += 1
                        auto = sn_id in reports
                        entry['missing_sns'].append({
                            'id': sn_id, 'name': sn_name, 'auto': auto,
                        })
                        by_sn.setdefault(sn_name, []).append({
                            'code': code, 'auto': auto,
                        })
        return {
            'work_order_no': work_order_no,
            'basis_count': len(basis),
            'degraded': degraded,
            'ledger_missing': not bool(ledger),
            'unlocated': unlocated,
            'by_code': sorted(by_code.values(),
                              key=lambda item: item['code']),
            'by_sn': sorted(
                ({'sn': sn, 'missing_codes': codes,
                  'missing_count': len(codes)}
                 for sn, codes in by_sn.items()),
                key=lambda item: item['sn']),
            'total_missing': sum(item['missing']
                                 for item in by_code.values()),
        }

    @api.model
    def action_export_gap(self, work_order_no):
        """The gap list as an xlsx workbook (offline reconciliation /
        work-sheet duty only: the values are entered online, never
        imported back). One sheet per missing interface, columns from
        the cleansing-engine constants."""
        from io import BytesIO
        from openpyxl import Workbook

        data = self.get_gap_summary(work_order_no)
        workbook = Workbook()
        workbook.remove(workbook.active)
        from .eip_clean_engine import CLEAN_REQUIRED, PAYLOAD_COLUMNS
        for entry in data['by_code']:
            if not entry['missing']:
                continue
            code = entry['code']
            sheet = workbook.create_sheet(str(code)[:31])
            if code in DETAIL_CODES:
                header = ['SN', 'PROJECT_NAME', 'LOWER_LIMIT',
                          'UPPER_LIMIT', 'ACTUAL_VALUE']
                if code in ('1011', '2010'):
                    header = ['SN', 'POINT_TIME', 'TEMPERATURE']
            else:
                common = {'device_no', 'check_time'}
                header = ['SN', 'DEVICE_NO', 'CHECK_TIME'] + [
                    spec for spec, column in PAYLOAD_COLUMNS.items()
                    if column[0] in CLEAN_REQUIRED.get(code, [])
                    and column[0] not in common]
            sheet.append(header)
            for sn in entry['missing_sns']:
                sheet.append([sn['name']] + [''] * (len(header) - 1))
        buffer = BytesIO()
        workbook.save(buffer)
        attachment = self.env['ir.attachment'].create({
            'name': 'gap-%s.xlsx' % (data['work_order_no'] or 'export'),
            'datas': buffer.getvalue(),
            'mimetype':
                'application/vnd.openxmlformats-officedocument'
                '.spreadsheetml.sheet',
        })
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/%s?download=true' % attachment.id,
            'target': 'self',
        }

    # ------------------------------------------------------------------
    # skeleton generation (the only write of this feature)
    # ------------------------------------------------------------------
    @api.model
    def action_generate_gap_rows(self, work_order_no, items):
        """Create skeleton rows for the picked gaps. ``items`` = list
        of {code, sn_ids} -- the interface code carries the process
        meaning (the fixed EIP codes, user decision 2026-11-30); the
        ledger's main MES order anchors every skeleton. Existing
        (SN x code) rows coexist by design (the re-test many-rows
        rule) -- the generator never blocks on them."""
        if not self.env.user.has_group('sn_wsd_eip.group_eip_manager'):
            raise UserError(_(
                'Only EIP managers may generate gap rows.'))
        work_order_no = (work_order_no or '').strip()
        if not work_order_no or not items:
            raise UserError(_('Nothing picked.'))
        company = self.env.company
        ledger = self.env['sn.wsd.eip.work.order'].sudo().search([
            ('company_id', '=', company.id),
            ('wo_no', '=', work_order_no),
        ], limit=1)
        order = ledger.mes_order_id.exists() if ledger else None
        if not order:
            raise UserError(_(
                'This work order has no ledger link: generate the '
                'ledger first (it anchors the skeleton rows).'))
        numbers = self.env[
            'sn.wsd.eip.work.order']._eip_resolve_normalized(order)
        work_no = numbers[0] if numbers else order.name
        production_no = (numbers[1] or order.production_id.name) \
            if numbers else order.production_id.name
        product = order.product_id
        created = self
        for item in items:
            code = item.get('code')
            # the interface registry carries the fixed process code:
            # its name becomes the row's test name
            interface = self.env[
                'sn.wsd.eip.collect.interface'].sudo().search([
                    ('code', '=', code), ('active', '=', True)],
                    limit=1)
            serials = self.env['sn.wsd.serial.identity'].sudo().browse(
                [sid for sid in item.get('sn_ids', []) if sid]).exists()
            if not code or not interface or not serials:
                raise UserError(_(
                    'Invalid gap item (unknown interface or SNs) for '
                    'interface %s.', code))
            # anchor the skeleton on the order's route operation for
            # this code (mapping reverse lookup), when the order's
            # route actually runs it: the report channel matches rows
            # by SN + operation, so the late-report path needs it
            Mapping = self.env['sn.wsd.eip.operation.mapping'].sudo()
            operations = Mapping.search([
                ('info_code', '=', code),
                ('company_id', 'in', [company.id, False])]).operation_id
            route_op = order.x_mes_route_id.operation_ids.filtered(
                lambda item: item.operation_id in operations)[:1]
            # same device chain as the pass capture: everything
            # derivable is prefilled, the human only types real values
            workcenter = route_op.workcenter_id if route_op else None
            if route_op and not workcenter:
                workcenter = self.env['mrp.workcenter'].sudo().search([
                    ('x_operation_id', '=', route_op.operation_id.id)],
                    limit=1)
            equipment = (workcenter.sn_equipment_ids.sorted(
                'sequence')[:1].equipment_id if workcenter else None)
            device_no = False
            if equipment:
                device_no = equipment.code
            elif workcenter:
                device_no = workcenter.code
            # 1007/2006: the detail set IS a fixed field list -- the
            # platform name table pre-creates every line, only the
            # measured value stays empty
            detail_names = []
            if code == '1007':
                detail_names = sorted(AVERAGE_ERROR_TYPE_NAMES)
            elif code == '2006':
                detail_names = sorted(AC_ANALOG_TYPE_NAMES)
            for serial in serials:
                row = self.create({
                    'company_id': company.id,
                    'serial_identity_id': serial.id,
                    'sn_name': serial.name,
                    'mes_order_id': order.id,
                    'work_order_no': work_no,
                    'production_id': order.production_id.id,
                    'production_order_no': production_no,
                    'route_operation_id': route_op.id or False,
                    'operation_id': route_op.operation_id.id or False,
                    'info_type_code': code,
                    'spec_family': interface.family,
                    'model_code': (product.material_specification
                                   or product.default_code),
                    'pcb_code': (serial.name
                                 if code not in ('1011', '2010') else False),
                    'test_name': interface.name,
                    'test_code': 'TMP',  # NOT NULL: rewritten below
                    'check_time': fields.Datetime.now(),
                    'workcenter_id': workcenter.id if workcenter else False,
                    'device_no': device_no,
                    'conclusion': 0,
                    'is_manual_import': True,
                    'line_ids': [(0, 0, {
                        'line_type': 'test_detail',
                        'project_name': name,
                    }) for name in detail_names],
                })
                # unique row key without a pass anchor
                row.test_code = '%s-M%s' % (code, row.id)
                created |= row
        return {
            'type': 'ir.actions.act_window',
            'name': _('Collection Ledger (Gap Backfill)'),
            'res_model': 'sn.wsd.eip.pass.record',
            'view_mode': 'list',
            'views': [(
                self.env.ref(
                    'sn_wsd_eip.'
                    'view_eip_pass_record_ledger_edit_list').id, 'list')],
            'domain': [('id', 'in', created.ids)],
            'context': dict(self.env.context, eip_inline_edit=True),
        }
