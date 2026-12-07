# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


FG_QC_TRIGGER_MODE_SELECTION = [
    ('before_inbound', 'Before Inbound (FQC Only)'),
    ('before_shipment', 'Before Shipment (OQC Only)'),
    ('both', 'Both (FQC Before Inbound + OQC Before Shipment)'),
    ('none', 'None (Exempt)'),
]


class ResCompany(models.Model):
    _inherit = 'res.company'

    qms_fg_qc_trigger_mode = fields.Selection(
        FG_QC_TRIGGER_MODE_SELECTION,
        string='Default FG Quality Gate Mode',
        default='before_inbound',
        required=True,
        help='Company-wide default for finished goods quality control timing (FQC/OQC).',
    )


class ResPartner(models.Model):
    _inherit = 'res.partner'

    qms_fg_qc_trigger_mode = fields.Selection(
        FG_QC_TRIGGER_MODE_SELECTION,
        string='Customer FG Quality Gate Mode',
        help='Overrides company default for shipments to this customer. Leave empty to inherit.',
    )


class MesRouteNodeQms(models.Model):
    _inherit = 'mes.route.node'

    trigger_fqc = fields.Boolean(
        string='Trigger FQC',
        default=False,
        help='Automatically create an FQC inspection order (based on MO planned qty) when good output is recorded at this node.',
    )


class MrpWorkcenter(models.Model):
    _inherit = 'mrp.workcenter'

    fai_required = fields.Boolean(
        string='Require FAI',
        default=False,
        help='Enforce First Article Inspection hard lock on this work center.',
    )
    fai_status = fields.Selection(
        [
            ('not_required', 'Not Required'),
            ('pending', 'FAI Pending (Locked)'),
            ('passed', 'FAI Passed'),
            ('failed', 'FAI Failed (Locked)'),
        ],
        string='FAI Status',
        default='not_required',
        required=True,
        index=True,
    )
    fai_allowed_qty = fields.Integer(
        string='FAI Allowed First Articles',
        default=3,
        required=True,
        help='Maximum number of first-article units allowed to pass before FAI sign-off.',
    )
    fai_pass_count = fields.Integer(
        string='FAI Units Passed',
        default=0,
        readonly=True,
    )
    fai_inspection_id = fields.Many2one(
        'qms.inspection',
        string='Current FAI Inspection',
        readonly=True,
    )

    locked_by_quality = fields.Boolean(
        string='Locked by Quality (Andon)',
        default=False,
        index=True,
    )
    quality_lock_reason = fields.Char(string='Quality Lock Reason', readonly=True)
    andon_consecutive_ng_limit = fields.Integer(
        string='Andon Consecutive NG Limit',
        default=3,
        help='Auto-lock work center when consecutive NG units reach this threshold (0 to disable).',
    )
    andon_fpy_window = fields.Integer(
        string='Andon FPY Sliding Window',
        default=30,
        help='Number of recent passes evaluated for sliding FPY (0 to disable).',
    )
    andon_fpy_min_rate = fields.Float(
        string='Andon Min FPY (%)',
        default=95.0,
        help='Auto-lock work center if sliding window FPY drops below this percentage.',
    )
    batch_yield_min_rate = fields.Float(
        string='Batch Report Min Yield (%)',
        default=0.0,
        help='Auto-lock work center if a confirmed batch work report yield drops below this percentage (0 to disable).',
    )

    def action_trigger_fai(self, mo=False, product=False, node=False):
        """Place work center into FAI pending hard-lock and optionally create an FAI inspection."""
        self.ensure_one()
        target_mo = mo or self.current_mo_id
        target_product = product or (target_mo.product_id if target_mo else False)
        self.write({
            'fai_required': True,
            'fai_status': 'pending',
            'fai_pass_count': 0,
        })
        if target_product:
            insp = self.env['qms.inspection'].create({
                'stage': 'fai',
                'product_id': target_product.id,
                'mo_id': target_mo.id if target_mo else False,
                'node_id': node.id if node else False,
                'workcenter_id': self.id,
                'total_qty': self.fai_allowed_qty or 1,
                'sample_qty': self.fai_allowed_qty or 1,
                'company_id': self.company_id.id or self.env.company.id,
            })
            insp.action_load_spec_and_aql()
            self.fai_inspection_id = insp.id
            return insp
        return self.env['qms.inspection']

    def action_lock_by_quality(self, trigger_rule, detail, mo=False, node=False):
        """Lock work center due to IPQC/Andon violation and log OEE quality downtime."""
        self.ensure_one()
        now = self.env.cr.now()
        company_id = self.company_id.id or self.env.company.id
        downtime = self.env['mes.downtime.log'].create({
            'workcenter_id': self.id,
            'mo_id': mo.id if mo else (self.current_mo_id.id if self.current_mo_id else False),
            'reason_code': 'quality_hold',
            'start_time': now,
            'note': detail,
            'company_id': company_id,
        })
        alert = self.env['qms.andon.alert'].create({
            'workcenter_id': self.id,
            'mo_id': mo.id if mo else (self.current_mo_id.id if self.current_mo_id else False),
            'node_id': node.id if node else False,
            'trigger_rule': trigger_rule,
            'detail': detail,
            'locked_at': now,
            'downtime_log_id': downtime.id,
            'company_id': company_id,
        })
        # Least-privilege sudo: operators only have read on mrp.workcenter;
        # the quality lock is a system action scoped to this record's company.
        self.sudo().write({
            'locked_by_quality': True,
            'quality_lock_reason': detail,
        })
        return alert

    def _check_ipqc_andon_rules(self, mo=False, node=False):
        """Evaluate real-time IPQC Andon rules after an NG pass log on this work center."""
        self.ensure_one()
        if self.locked_by_quality:
            return False

        consec_limit = self.andon_consecutive_ng_limit
        fpy_window = self.andon_fpy_window
        fetch_limit = max(consec_limit or 0, fpy_window or 0)
        if fetch_limit <= 0:
            return False

        domain = [
            ('workcenter_id', '=', self.id),
            ('unit_id.unit_type', '!=', 'panel'),
        ]
        if mo:
            domain.append(('mo_id', '=', mo.id))
        if node:
            domain.append(('node_id', '=', node.id))

        recent_logs = self.env['mes.pass.log'].search(domain, order='id desc', limit=fetch_limit)
        if not recent_logs:
            return False

        # Rule 1: Consecutive NG
        if consec_limit > 0 and len(recent_logs) >= consec_limit:
            tail = recent_logs[:consec_limit]
            if all(log.result == 'fail' for log in tail):
                detail = _(
                    'Auto-locked %(wc)s: %(count)s consecutive NG units detected.',
                    wc=self.name,
                    count=consec_limit,
                )
                return self.action_lock_by_quality('consecutive_ng', detail, mo=mo, node=node)

        # Rule 2: Sliding window FPY
        if fpy_window > 0 and len(recent_logs) >= fpy_window:
            window_logs = recent_logs[:fpy_window]
            pass_cnt = len(window_logs.filtered(lambda l: l.result == 'pass'))
            fpy = (pass_cnt / len(window_logs)) * 100.0
            if fpy < self.andon_fpy_min_rate:
                detail = _(
                    'Auto-locked %(wc)s: sliding %(win)s-unit FPY is %(fpy).1f%% (< %(min).1f%%).',
                    wc=self.name,
                    win=fpy_window,
                    fpy=fpy,
                    min=self.andon_fpy_min_rate,
                )
                return self.action_lock_by_quality('low_fpy', detail, mo=mo, node=node)
        return False

    def _mes_check_execution_guards(self, mo, node, qty=1.0, mode='sn_pass', **kwargs):
        res = super()._mes_check_execution_guards(mo, node, qty=qty, mode=mode, **kwargs)
        if self.locked_by_quality:
            reason = (self.quality_lock_reason or _('Quality hold.')).rstrip('.') + '.'
            if mode == 'batch_report' and kwargs.get('report'):
                raise UserError(_(
                    'Work center %(wc)s is locked by Quality (Andon): %(reason)s '
                    'Batch work report %(rep)s is blocked.',
                    wc=self.name,
                    reason=reason,
                    rep=kwargs['report'].name,
                ))
            raise UserError(_(
                'Work center %(wc)s is locked by Quality (Andon): %(reason)s '
                'IPQC/PE must unlock before resuming production.',
                wc=self.name,
                reason=reason,
            ))

        if mode in ('sn_pass', 'lot_pass') and not kwargs.get('is_panel'):
            if self.fai_status == 'failed':
                raise UserError(_(
                    'FAI failed on work center %(wc)s. Production is blocked until a new FAI passes.',
                    wc=self.name,
                ))
            if self.fai_status == 'pending' and self.fai_pass_count >= self.fai_allowed_qty:
                raise UserError(_(
                    'FAI not passed on work center %(wc)s: %(count)s/%(limit)s first articles already passed. '
                    'Mass production is blocked until FAI sign-off.',
                    wc=self.name,
                    count=self.fai_pass_count,
                    limit=self.fai_allowed_qty,
                ))
        elif mode == 'batch_report' and kwargs.get('report_type', 'normal') == 'normal':
            if self.fai_status in ('pending', 'failed'):
                rep = kwargs.get('report')
                raise UserError(_(
                    'FAI not passed on work center %(wc)s. Batch work report %(rep)s is blocked until FAI passes.',
                    wc=self.name,
                    rep=rep.name if rep else '',
                ))
        return res

    def _mes_on_execution_completed(self, mo, node, qty_good=1.0, qty_ng=0.0, qty_scrap=0.0, mode='sn_pass', **kwargs):
        res = super()._mes_on_execution_completed(
            mo, node, qty_good=qty_good, qty_ng=qty_ng, qty_scrap=qty_scrap, mode=mode, **kwargs
        )
        if mode in ('sn_pass', 'lot_pass') and not kwargs.get('is_panel'):
            if self.fai_status == 'pending':
                # Least-privilege sudo: operators cannot write mrp.workcenter directly.
                self.sudo().fai_pass_count += 1
            if mode == 'lot_pass' and (qty_ng > 0 or qty_scrap > 0):
                min_rate = self.batch_yield_min_rate
                total = qty_good + qty_ng + qty_scrap
                if min_rate > 0 and total > 0 and not self.locked_by_quality:
                    yield_rate = (qty_good / total) * 100.0
                    if yield_rate < min_rate:
                        unit = kwargs.get('unit')
                        detail = _(
                            'Auto-locked %(wc)s: lot %(sn)s yield %(rate).1f%% < %(min).1f%%.',
                            wc=self.name,
                            sn=unit.sn if unit else '',
                            rate=yield_rate,
                            min=min_rate,
                        )
                        self.action_lock_by_quality('batch_yield', detail, mo=mo, node=node)
            if kwargs.get('result') == 'fail':
                self._check_ipqc_andon_rules(mo=mo, node=node)
        elif mode == 'batch_report' and kwargs.get('report_type', 'normal') == 'normal':
            min_rate = self.batch_yield_min_rate
            total = qty_good + qty_ng + qty_scrap
            if min_rate > 0 and total > 0 and not self.locked_by_quality:
                yield_rate = (qty_good / total) * 100.0
                if yield_rate < min_rate:
                    rep = kwargs.get('report')
                    detail = _(
                        'Auto-locked %(wc)s: batch report %(rep)s yield %(rate).1f%% < %(min).1f%%.',
                        wc=self.name,
                        rep=rep.name if rep else '',
                        rate=yield_rate,
                        min=min_rate,
                    )
                    self.action_lock_by_quality('batch_yield', detail, mo=mo, node=node)
        if node and node.trigger_fqc and qty_good > 0 and mo:
            insp_model = self.env['qms.inspection'].sudo()
            # Least-privilege sudo: station operators only have read access on
            # qms.inspection, while the auto FQC gate is a system action
            # scoped to this work center's company.
            existing_fqc = insp_model.search([
                ('stage', '=', 'fqc'),
                ('mo_id', '=', mo.id),
                ('node_id', '=', node.id),
                # Odoo 19: qms.inspection cancelled state is 'cancelled'
                ('state', '!=', 'cancelled'),
            ], limit=1)
            if not existing_fqc:
                insp = insp_model.create({
                    'stage': 'fqc',
                    'product_id': mo.product_id.id,
                    'mo_id': mo.id,
                    'node_id': node.id,
                    'workcenter_id': self.id,
                    'total_qty': max(mo.product_qty, 1.0),
                    'company_id': mo.company_id.id or self.env.company.id,
                })
                insp.action_load_spec_and_aql()
        return res


class MesWorkReport(models.Model):
    _inherit = 'mes.work.report'

    def action_confirm(self):
        for rep in self:
            if rep.state != 'draft':
                continue
            if rep.report_type == 'rework' and rep.origin_report_id:
                linked_repairs = self.env['mes.repair.order'].search([
                    ('origin_report_id', '=', rep.origin_report_id.id),
                    ('repair_mode', '=', 'batch'),
                    ('state', '=', 'done'),
                ])
                if linked_repairs:
                    max_repaired = sum(linked_repairs.mapped('qty_repaired'))
                    if rep.qty_good > max_repaired:
                        raise UserError(_(
                            'Rework good qty (%(good)s) on %(rep)s exceeds batch repaired qty (%(repaired)s).',
                            good=rep.qty_good,
                            rep=rep.name,
                            repaired=max_repaired,
                        ))
        return super().action_confirm()


class MesRepairOrder(models.Model):
    _inherit = 'mes.repair.order'

    origin_report_id = fields.Many2one(
        'mes.work.report',
        string='Origin Work Report',
        index='btree_not_null',
    )
    ncr_id = fields.Many2one(
        'qms.ncr',
        string='Source NCR / MRB',
        index='btree_not_null',
    )
    line_ids = fields.One2many(
        'mes.repair.line',
        'repair_order_id',
        string='Defect Breakdown Lines',
    )


class MesRepairLine(models.Model):
    _name = 'mes.repair.line'
    _description = 'MES Batch Repair Defect Line'
    _order = 'id'

    repair_order_id = fields.Many2one(
        'mes.repair.order',
        string='Repair Order',
        required=True,
        ondelete='cascade',
        index=True,
    )
    defect_code_id = fields.Many2one('mes.defect.code', string='Defect Code', required=True)
    designator = fields.Char(string='Designator')
    qty_ng = fields.Float(string='NG Qty', default=1.0)
    qty_repaired = fields.Float(string='Repaired Qty', default=0.0)
    qty_scrapped = fields.Float(string='Scrapped Qty', default=0.0)
    action_taken = fields.Char(string='Repair Action')


class MesPackage(models.Model):
    _inherit = 'mes.package'

    qc_state = fields.Selection(
        [
            ('not_required', 'Exempt'),
            ('pending_fqc', 'Pending FQC'),
            ('pending_oqc', 'Pending OQC'),
            ('passed', 'QC Passed'),
            ('failed', 'QC Failed (Frozen)'),
        ],
        string='Quality Status',
        default='pending_fqc',
        required=True,
        index=True,
    )
    fqc_passed = fields.Boolean(string='FQC Passed', default=False)
    oqc_passed = fields.Boolean(string='OQC Passed', default=False)
    concession_tag = fields.Char(string='MRB Concession Tag', readonly=True)
    inspection_ids = fields.Many2many(
        'qms.inspection',
        'qms_inspection_package_rel',
        'package_id',
        'inspection_id',
        string='QMS Inspections',
        readonly=True,
    )

    def _get_effective_fg_qc_mode(self, partner=None):
        """Resolve FG QC trigger mode: Customer > Company default."""
        self.ensure_one()
        if partner and partner.qms_fg_qc_trigger_mode:
            return partner.qms_fg_qc_trigger_mode
        company = self.company_id or self.env.company
        return company.qms_fg_qc_trigger_mode or 'before_inbound'

    def action_create_fqc_inspection(self):
        """Create an FQC inspection for this package (full or tail box) and open it."""
        self.ensure_one()
        if self.packed_qty <= 0:
            raise UserError(_('Package %s has no bound units yet.', self.code))
        insp = self.env['qms.inspection'].create({
            'stage': 'fqc',
            'product_id': self.product_id.id,
            'mo_id': self.mo_id.id if self.mo_id else False,
            'package_ids': [fields.Command.set([self.id])],
            'total_qty': self.packed_qty or 1,
            'company_id': self.company_id.id or self.env.company.id,
        })
        insp.action_load_spec_and_aql()
        return {
            'type': 'ir.actions.act_window',
            'name': _('FQC Inspection'),
            'res_model': 'qms.inspection',
            'res_id': insp.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def action_seal(self):
        res = super().action_seal()
        for pkg in self:
            mode = pkg._get_effective_fg_qc_mode()
            if mode == 'none':
                pkg.qc_state = 'not_required'
            elif mode == 'before_shipment':
                pkg.qc_state = 'pending_oqc'
            else:
                pkg.qc_state = 'pending_fqc'
                existing_fqc = pkg.inspection_ids.filtered(
                    lambda i: i.stage == 'fqc' and i.state != 'cancelled'
                )
                if not existing_fqc and pkg.product_id:
                    # Least-privilege sudo: packing operators only have read
                    # access on qms.inspection, while the auto FQC gate is a
                    # system action scoped to this package's company.
                    insp = self.env['qms.inspection'].sudo().create({
                        'stage': 'fqc',
                        'product_id': pkg.product_id.id,
                        'mo_id': pkg.mo_id.id if pkg.mo_id else False,
                        'package_ids': [fields.Command.set([pkg.id])],
                        'total_qty': pkg.packed_qty or 1,
                        'company_id': pkg.company_id.id or self.env.company.id,
                    })
                    insp.action_load_spec_and_aql()
        return res

    def action_check_inbound_allowed(self):
        """Enforce FQC gate before finished goods warehouse inbound."""
        for pkg in self:
            mode = pkg._get_effective_fg_qc_mode()
            if mode in ('none', 'before_shipment'):
                continue
            if pkg.qc_state == 'failed':
                raise UserError(_('Package %s failed quality inspection and cannot be put away.', pkg.code))
            if not pkg.fqc_passed and pkg.qc_state != 'passed':
                raise UserError(_(
                    'Package %(box)s requires FQC approval before inbound (mode: %(mode)s).',
                    box=pkg.code,
                    mode=mode,
                ))
        return True

    def action_check_shipment_allowed(self, partner=None):
        """Enforce FQC/OQC gate before sales delivery shipment."""
        for pkg in self:
            mode = pkg._get_effective_fg_qc_mode(partner=partner)
            if mode == 'none':
                continue
            if pkg.qc_state == 'failed':
                raise UserError(_('Shipment blocked: package %s failed quality inspection.', pkg.code))
            if mode == 'before_inbound':
                if pkg.qc_state not in ('passed', 'not_required'):
                    raise UserError(_(
                        'Shipment blocked: package %(box)s has not passed FQC (state: %(state)s).',
                        box=pkg.code,
                        state=pkg.qc_state,
                    ))
            elif mode in ('before_shipment', 'both'):
                if pkg.qc_state != 'passed' or not pkg.oqc_passed:
                    raise UserError(_(
                        'Shipment blocked: package %(box)s requires OQC approval before delivery (state: %(state)s).',
                        box=pkg.code,
                        state=pkg.qc_state,
                    ))
        return True


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    qms_iqc_required = fields.Boolean(string='IQC Required', default=False)
    qms_iqc_state = fields.Selection(
        [
            ('not_required', 'Not Required'),
            ('pending', 'IQC Pending'),
            ('passed', 'IQC Passed'),
            ('failed', 'IQC Failed (Quarantined)'),
            ('returned', 'Returned to Vendor'),
        ],
        string='IQC Status',
        default='not_required',
        required=True,
        index=True,
    )
    qms_oqc_state = fields.Selection(
        [
            ('not_required', 'Not Required'),
            ('pending', 'OQC Pending'),
            ('passed', 'OQC Passed'),
            ('failed', 'OQC Failed (Blocked)'),
        ],
        string='OQC Status',
        default='not_required',
        required=True,
        index=True,
    )
    mes_package_ids = fields.Many2many(
        'mes.package',
        'stock_picking_mes_package_rel',
        'picking_id',
        'package_id',
        string='MES Packages',
    )
    qms_inspection_ids = fields.One2many(
        'qms.inspection',
        'picking_id',
        string='QMS Inspections',
    )

    def action_create_iqc_inspection(self):
        """Create IQC inspection(s) for incoming picking lines and lock putaway until PASS."""
        self.ensure_one()
        created = self.env['qms.inspection']
        for move in self.move_ids:
            if not move.product_id:
                continue
            qty = move.product_uom_qty or 1.0
            insp = self.env['qms.inspection'].create({
                'stage': 'iqc',
                'picking_id': self.id,
                'partner_id': self.partner_id.id if self.partner_id else False,
                'product_id': move.product_id.id,
                'total_qty': qty,
                'company_id': self.company_id.id or self.env.company.id,
            })
            insp.action_load_spec_and_aql()
            created |= insp
        if created:
            self.write({
                'qms_iqc_required': True,
                'qms_iqc_state': 'pending',
            })
        return created

    def _get_effective_fg_qc_mode(self):
        """Resolve FG QC trigger mode for this picking: Customer > Company default."""
        self.ensure_one()
        if self.partner_id and self.partner_id.qms_fg_qc_trigger_mode:
            return self.partner_id.qms_fg_qc_trigger_mode
        company = self.company_id or self.env.company
        return company.qms_fg_qc_trigger_mode or 'before_inbound'

    def action_expand_packages_to_move_lines(self):
        """Expand attached MES packages/pallets into stock.move.line records using bound stock.lot SNs."""
        self.ensure_one()
        if self.picking_type_code != 'outgoing':
            raise UserError(_('Package expansion is only supported on outgoing deliveries.'))
        if self.state in ('done', 'cancel'):
            raise UserError(_('Cannot expand packages on a %s delivery.', self.state))
        if not self.mes_package_ids:
            raise UserError(_('Please attach at least one MES Package before expanding.'))

        StockLot = self.env['stock.lot']
        StockMove = self.env['stock.move']
        StockMoveLine = self.env['stock.move.line']
        company = self.company_id or self.env.company

        existing_lot_ids = set(self.move_line_ids.mapped('lot_id').ids)
        created_lines = StockMoveLine
        for pkg in self.mes_package_ids:
            units = pkg._get_all_units()
            if not units:
                continue
            stock_pkg_id = pkg.stock_package_id.id if pkg.stock_package_id else False
            for unit in units:
                sn_code = (unit.external_sn or unit.sn or '').strip()
                if not sn_code:
                    continue
                lot = StockLot.search([
                    ('name', '=', sn_code),
                    ('product_id', '=', unit.product_id.id),
                    ('company_id', '=', company.id),
                ], limit=1)
                if not lot:
                    raise UserError(_(
                        'SN %(sn)s in package %(pkg)s has no matching ERP Lot/Serial. '
                        'Please sync the package to ERP inventory first.',
                        sn=sn_code,
                        pkg=pkg.code,
                    ))
                if lot.id in existing_lot_ids:
                    continue
                move = self.move_ids.filtered(
                    lambda m, p=unit.product_id: m.product_id == p and m.state not in ('done', 'cancel')
                )[:1]
                if not move:
                    # Odoo 19: stock.move carries product_uom (not uom_id)
                    move = StockMove.create({
                        'picking_id': self.id,
                        'product_id': unit.product_id.id,
                        'product_uom_qty': unit.qty or 1.0,
                        'product_uom': unit.product_id.uom_id.id,
                        'location_id': self.location_id.id,
                        'location_dest_id': self.location_dest_id.id,
                        'company_id': company.id,
                    })
                line_vals = {
                    'picking_id': self.id,
                    'move_id': move.id,
                    'product_id': unit.product_id.id,
                    # Odoo 19: stock.move.line carries product_uom_id
                    'product_uom_id': unit.product_id.uom_id.id,
                    'location_id': self.location_id.id,
                    'location_dest_id': self.location_dest_id.id,
                    'lot_id': lot.id,
                    'quantity': unit.qty or 1.0,
                    'company_id': company.id,
                }
                if stock_pkg_id:
                    line_vals['package_id'] = stock_pkg_id
                created_lines |= StockMoveLine.create(line_vals)
                existing_lot_ids.add(lot.id)

        return {
            'picking_id': self.id,
            'picking_name': self.name,
            'expanded_count': len(created_lines),
            'lot_names': created_lines.mapped('lot_id.name'),
        }

    def action_scan_package_for_delivery(self, package_code):
        """PDA RPC entry point: scan a box/pallet code onto an outgoing delivery and expand its Lots."""
        self.ensure_one()
        code = (package_code or '').strip()
        if not code:
            raise UserError(_('Package code is required.'))
        pkg = self.env['mes.package'].search([('code', '=', code)], limit=1)
        if not pkg:
            raise UserError(_('Package / Pallet %s does not exist.', code))
        if pkg not in self.mes_package_ids:
            self.write({'mes_package_ids': [fields.Command.link(pkg.id)]})
        return self.action_expand_packages_to_move_lines()

    def action_create_oqc_inspection(self):
        """Create OQC inspection(s) for outgoing picking (supports both packaged FG and unpackaged batch lots)."""
        self.ensure_one()
        created = self.env['qms.inspection']
        moves_with_product = self.move_ids.filtered(lambda m: m.product_id)
        if moves_with_product:
            product_qty_map = {}
            for move in moves_with_product:
                qty = move.quantity or move.product_uom_qty or 1.0
                product_qty_map[move.product_id] = product_qty_map.get(move.product_id, 0.0) + qty
            for product, total_qty in product_qty_map.items():
                matching_pkgs = self.mes_package_ids.filtered(lambda p: p.product_id == product)
                vals = {
                    'stage': 'oqc',
                    'picking_id': self.id,
                    'partner_id': self.partner_id.id if self.partner_id else False,
                    'product_id': product.id,
                    'total_qty': total_qty or 1.0,
                    'company_id': self.company_id.id or self.env.company.id,
                }
                if matching_pkgs:
                    vals['package_ids'] = [fields.Command.set(matching_pkgs.ids)]
                insp = self.env['qms.inspection'].create(vals)
                insp.action_load_spec_and_aql()
                created |= insp
        elif self.mes_package_ids:
            first_pkg = self.mes_package_ids[:1]
            total_qty = sum(self.mes_package_ids.mapped('packed_qty')) or len(self.mes_package_ids)
            insp = self.env['qms.inspection'].create({
                'stage': 'oqc',
                'picking_id': self.id,
                'partner_id': self.partner_id.id if self.partner_id else False,
                'product_id': first_pkg.product_id.id,
                'package_ids': [fields.Command.set(self.mes_package_ids.ids)],
                'total_qty': total_qty,
                'company_id': self.company_id.id or self.env.company.id,
            })
            insp.action_load_spec_and_aql()
            created |= insp
        else:
            raise UserError(_('Please add delivery move lines or attach MES Packages before creating an OQC inspection.'))

        if created:
            self.qms_oqc_state = 'pending'
        return created

    def action_create_fqc_inspection(self):
        """Create FQC inspection for finished goods inbound transfer packages."""
        self.ensure_one()
        sealed_pkgs = self.mes_package_ids.filtered(
            lambda p: p.state == 'sealed' and not p.fqc_passed
        )
        if not sealed_pkgs:
            raise UserError(_(
                'Transfer %(pick)s has no sealed MES Package pending FQC to inspect.',
                pick=self.name,
            ))
        first_pkg = sealed_pkgs[:1]
        total_qty = sum(sealed_pkgs.mapped('packed_qty')) or len(sealed_pkgs)
        insp = self.env['qms.inspection'].create({
            'stage': 'fqc',
            'picking_id': self.id,
            'product_id': first_pkg.product_id.id,
            'mo_id': first_pkg.mo_id.id if first_pkg.mo_id else False,
            'package_ids': [fields.Command.set(sealed_pkgs.ids)],
            'total_qty': total_qty,
            'company_id': self.company_id.id or self.env.company.id,
        })
        insp.action_load_spec_and_aql()
        return insp

    def button_validate(self):
        for picking in self:
            if picking.qms_iqc_required and picking.qms_iqc_state != 'passed':
                raise UserError(_(
                    'Transfer %(pick)s is blocked by IQC gate (status: %(state)s). '
                    'Complete IQC inspection or MRB concession before putaway.',
                    pick=picking.name,
                    state=picking.qms_iqc_state,
                ))
            if picking.picking_type_code == 'outgoing':
                mode = picking._get_effective_fg_qc_mode()
                if picking.qms_oqc_state in ('pending', 'failed'):
                    raise UserError(_(
                        'Delivery %(pick)s is blocked by OQC gate (status: %(state)s).',
                        pick=picking.name,
                        state=picking.qms_oqc_state,
                    ))
                if mode in ('before_shipment', 'both') and picking.qms_oqc_state != 'passed':
                    raise UserError(_(
                        'Delivery %(pick)s requires OQC approval before shipment (mode: %(mode)s, status: %(state)s).',
                        pick=picking.name,
                        mode=mode,
                        state=picking.qms_oqc_state,
                    ))
                if picking.mes_package_ids:
                    picking.mes_package_ids.action_check_shipment_allowed(partner=picking.partner_id)
        return super().button_validate()


class MrpProductionQms(models.Model):
    _inherit = 'mrp.production'

    def action_create_fqc_inspection(self):
        """Trigger FQC inspection directly from a Manufacturing Order (AQL based on MO planned qty)."""
        self.ensure_one()
        if self.state in ('draft', 'cancel'):
            raise UserError(_('Cannot create an FQC inspection for a draft or cancelled Manufacturing Order.'))
        insp = self.env['qms.inspection'].create({
            'stage': 'fqc',
            'product_id': self.product_id.id,
            'mo_id': self.id,
            'total_qty': max(self.product_qty, 1.0),
            'company_id': self.company_id.id or self.env.company.id,
        })
        insp.action_load_spec_and_aql()
        return {
            'type': 'ir.actions.act_window',
            'name': _('FQC Inspection'),
            'res_model': 'qms.inspection',
            'res_id': insp.id,
            'view_mode': 'form',
            'target': 'current',
        }
