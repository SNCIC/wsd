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

# interfaces that expand from detail lines: their value columns are
# filled through the detail dialog, not the row cells
DETAIL_CODES = ('1007', '2006', '1011', '2010')


class EipPassRecordGapFields(models.Model):
    _inherit = 'sn.wsd.eip.pass.record'

    is_manual_import = fields.Boolean(
        string='Manual Import', default=False, index=True, copy=False,
        help='True on skeleton rows born from the gap backfill: no '
             'pass anchor, human-entered values; the value extraction '
             'buckets and the backfill cron skip these rows.')

    def action_open_details(self):
        """Detail dialog of a skeleton row (1007/2006 error and AC
        lines, 1011/2010 aging points): the expansion interfaces read
        their payload from the line list, so the human fills it here."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Detail Lines'),
            'res_model': 'sn.wsd.eip.pass.record',
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(
                self.env.ref(
                    'sn_wsd_eip.view_eip_pass_record_detail_form').id,
                'form')],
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
        # -- expected interfaces: ledger orders -> routes -> mapping --
        ledger = self.env['sn.wsd.eip.work.order'].sudo().search([
            ('company_id', '=', company.id),
            ('wo_no', '=', work_order_no),
        ], limit=1)
        orders = (ledger.mes_order_ids | ledger.mes_order_id).exists() \
            if ledger else self.env['sn.wsd.mes.order']
        expected = []    # per (mes order, route operation, code)
        if orders:
            Mapping = self.env['sn.wsd.eip.operation.mapping'].sudo()
            for order in orders:
                # same family semantics as the capture hook: resolved
                # per product, legacy single-family lines fall back
                # meter-first
                family = self._eip_resolve_family(
                    order.product_id, company)
                for route_op in order.x_mes_route_id.operation_ids:
                    mappings = Mapping
                    if family:
                        mappings = Mapping.search([
                            ('operation_id', '=',
                             route_op.operation_id.id),
                            ('family', '=', family),
                            ('company_id', 'in', [company.id, False])])
                    if not mappings:
                        for fallback in ('meter', 'collector'):
                            mappings = Mapping.search([
                                ('operation_id', '=',
                                 route_op.operation_id.id),
                                ('family', '=', fallback),
                                ('company_id', 'in',
                                 [company.id, False])])
                            if mappings:
                                break
                    for mapping in mappings:
                        expected.append({
                            'mes_order_id': order.id,
                            'mes_order_name': order.name,
                            'route_operation_id': route_op.id,
                            'operation_id': route_op.operation_id.id,
                            'operation_name':
                                route_op.operation_id.display_name or '',
                            'code': mapping.info_code,
                            'family': mapping.family,
                        })
        degraded = not bool(orders)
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
        if degraded and collected:
            # degraded basis: no ledger link -- compare against the
            # codes this work order already collected; no order /
            # operation anchors, the view is read-only (nothing to
            # generate from a degraded row)
            for code in sorted({code for _sn, code in collected}):
                expected.append({
                    'mes_order_id': False,
                    'mes_order_name': '',
                    'route_operation_id': False,
                    'operation_id': False,
                    'operation_name': '',
                    'code': code,
                    'family': False,
                })
        # -- the diff and the auto-fillable hint ----------------------
        by_code = {}
        by_sn = {}
        if basis and expected:
            # unlinked device reports already in the database (per SN
            # x route operation): the gaps that could take real values
            # through a device re-push (degraded rows carry no
            # operation anchor and never join this probe)
            op_ids = [item['route_operation_id'] for item in expected
                      if item['route_operation_id']]
            reports = set()
            if basis and op_ids:
                self.env.cr.execute(
                    "SELECT DISTINCT t.serial_identity_id, "
                    "       t.route_operation_id "
                    "FROM sn_wsd_mes_test_result t "
                    "WHERE t.company_id = %s "
                    "  AND t.serial_identity_id = ANY(%s) "
                    "  AND t.route_operation_id = ANY(%s)",
                    (company.id, list(basis), op_ids))
                reports = set(self.env.cr.fetchall())
            for item in expected:
                code = item['code']
                entry = by_code.setdefault(code, {
                    'code': code,
                    'operation_name': item['operation_name'],
                    'mes_order_id': item['mes_order_id'],
                    'route_operation_id': item['route_operation_id'],
                    'family': item['family'],
                    'base': 0, 'collected': 0, 'missing': 0,
                    'missing_sns': [],
                })
                entry['base'] += len(basis)
                for sn_id, sn_name in basis.items():
                    if (sn_name, code) in collected:
                        entry['collected'] += 1
                    else:
                        entry['missing'] += 1
                        auto = (sn_id,
                                item['route_operation_id']) in reports
                        entry['missing_sns'].append({
                            'id': sn_id, 'name': sn_name, 'auto': auto,
                        })
                        by_sn.setdefault(sn_name, []).append({
                            'code': code, 'auto': auto,
                        })
            # a code mapped on several orders counts once per SN: keep
            # the first entry, deduplicate the duplicated expectations
            for code, entry in by_code.items():
                seen = set()
                unique = []
                for sn in entry['missing_sns']:
                    if sn['name'] not in seen:
                        seen.add(sn['name'])
                        unique.append(sn)
                entry['missing_sns'] = unique
                entry['missing'] = len(unique)
                entry['base'] = len(basis)
            for sn, codes in by_sn.items():
                seen = set()
                by_sn[sn] = [item for item in codes
                             if not (item['code'] in seen
                                     or seen.add(item['code']))]
        return {
            'work_order_no': work_order_no,
            'basis_count': len(basis),
            'degraded': degraded,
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
        of {code, mes_order_id, route_operation_id, sn_ids}. Existing
        (SN x code) rows coexist by design (the re-test many-rows
        rule) -- the generator never blocks on them."""
        if not self.env.user.has_group('sn_wsd_eip.group_eip_manager'):
            raise UserError(_(
                'Only EIP managers may generate gap rows.'))
        work_order_no = (work_order_no or '').strip()
        if not work_order_no or not items:
            raise UserError(_('Nothing picked.'))
        company = self.env.company
        created = self
        for item in items:
            code = item.get('code')
            order = self.env['sn.wsd.mes.order'].browse(
                item.get('mes_order_id')).exists()
            route_op = self.env[
                'sn.wsd.mes.order.route.operation'].browse(
                    item.get('route_operation_id')).exists()
            serials = self.env['sn.wsd.serial.identity'].browse(
                [sid for sid in item.get('sn_ids', []) if sid]).exists()
            if not code or not order or not route_op or not serials:
                raise UserError(_(
                    'Invalid gap item (missing order, operation or '
                    'SNs) for interface %s.', code))
            family = self._eip_resolve_family(order.product_id, company)
            numbers = self.env[
                'sn.wsd.eip.work.order']._eip_resolve_normalized(order)
            work_no = numbers[0] if numbers else order.name
            production_no = (numbers[1] or order.production_id.name) \
                if numbers else order.production_id.name
            product = order.product_id
            for serial in serials:
                row = self.create({
                    'company_id': company.id,
                    'serial_identity_id': serial.id,
                    'sn_name': serial.name,
                    'mes_order_id': order.id,
                    'work_order_no': work_no,
                    'production_id': order.production_id.id,
                    'production_order_no': production_no,
                    'route_operation_id': route_op.id,
                    'operation_id': route_op.operation_id.id,
                    'info_type_code': code,
                    'spec_family': family or False,
                    'model_code': (product.material_specification
                                   or product.default_code),
                    'pcb_code': (serial.name
                                 if code not in ('1011', '2010') else False),
                    'test_name': route_op.operation_id.name,
                    'test_code': 'TMP',  # NOT NULL: rewritten below
                    'conclusion': 0,
                    'is_manual_import': True,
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
