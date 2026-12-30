# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MrpWorkcenter(models.Model):
    _inherit = 'mrp.workcenter'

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

    def action_trigger_fai(self, mo=False, product=False, node=False, spec=False):
        """Place work center into FAI pending hard-lock and create its FAI inspection.

        The first-article window size is owned by the FAI SIP (fai_allowed_qty):
        when no spec is given, one is matched up front so the order and the
        window agree on the limit.

        Idempotent: while a window is open (pending with an unjudged inspection)
        the existing order is returned as-is, so a double trigger never
        duplicates the window nor resets the first-article count. Station-pass
        hooks call this through sudo() as a system action; the button keeps
        the regular work center write ACLs.
        """
        self.ensure_one()
        linked = self.fai_inspection_id
        if linked and linked.state in ('draft', 'in_progress') and self.fai_status == 'pending':
            return linked
        target_mo = mo or self.current_mo_id
        target_product = product or (target_mo.product_id if target_mo else False)
        if target_product and not spec:
            spec_model = self.env['qms.spec'].sudo()
            spec = spec_model._match_spec(
                'fai',
                product=target_product,
                node=node,
                company=(target_mo.company_id if target_mo else (self.company_id or self.env.company)),
            )
        window_qty = (spec.fai_allowed_qty if spec else 0) or 3
        self.write({
            'fai_status': 'pending',
            'fai_pass_count': 0,
        })
        # Concurrent first passes serialize on the row lock of the write above;
        # re-reading the link afterwards sees the winner's inspection instead
        # of opening a duplicate window.
        linked = self.fai_inspection_id
        if linked and linked.state in ('draft', 'in_progress'):
            return linked
        if target_product:
            insp = self.env['qms.inspection'].create({
                'stage': 'fai',
                'spec_id': spec.id if spec else False,
                'product_id': target_product.id,
                'mo_id': target_mo.id if target_mo else False,
                'node_id': node.id if node else False,
                'workcenter_id': self.id,
                'total_qty': window_qty,
                'sample_qty': window_qty,
                'company_id': self.company_id.id or self.env.company.id,
            })
            insp.action_load_spec_and_aql()
            self.fai_inspection_id = insp.id
            return insp
        return self.env['qms.inspection']

    def _maybe_auto_trigger_fai(self, mo, node):
        """Open the FAI window automatically on a product changeover.

        The gate is configured on the FAI SIP (qms.spec auto_trigger), not on
        the process route: when the first unit of a product this station has
        not first-articled yet passes, the FAI inspection is created and the
        station enters its first-article window. An open window or a failed
        verdict is never re-triggered automatically -- the redo is a
        deliberate QA action (Trigger FAI button).
        """
        self.ensure_one()
        empty = self.env['qms.inspection']
        if not mo or not node or self.fai_status in ('pending', 'failed'):
            return empty
        last = self.sudo().fai_inspection_id
        if last and last.product_id == mo.product_id:
            # Same product already first-articled on this station: no
            # changeover, mass production flows on.
            return empty
        spec_model = self.env['qms.spec'].sudo()
        if not spec_model._has_auto_trigger('fai', company=mo.company_id):
            return empty
        spec = spec_model._match_spec('fai', product=mo.product_id, node=node, company=mo.company_id)
        if not spec or not spec.auto_trigger:
            return empty
        # Least-privilege sudo: station operators hold no write access on
        # work centers; the auto FAI gate is a system action scoped to this
        # work center's company.
        return self.sudo().action_trigger_fai(mo=mo, node=node, spec=spec)

    def action_lock_by_quality(self, trigger_rule, detail, mo=False, node=False):
        """Lock work center due to IPQC/Andon violation and log OEE quality downtime."""
        self.ensure_one()
        now = fields.Datetime.now()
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
            if self.fai_status in ('not_required', 'passed'):
                self._maybe_auto_trigger_fai(mo, node)
            if self.fai_status == 'failed':
                raise UserError(_(
                    'FAI failed on work center %(wc)s. Production is blocked until a new FAI passes.',
                    wc=self.name,
                ))
            if self.fai_status == 'pending':
                # The open window's limit lives on the linked FAI order (it was
                # captured from the SIP's first-article qty at trigger time).
                fai_limit = self.fai_inspection_id.total_qty or 3
                if self.fai_pass_count >= fai_limit:
                    raise UserError(_(
                        'FAI not passed on work center %(wc)s: %(count)s/%(limit)s first articles already passed. '
                        'Mass production is blocked until FAI sign-off.',
                        wc=self.name,
                        count=self.fai_pass_count,
                        limit=fai_limit,
                    ))
        elif mode == 'batch_report' and kwargs.get('report_type', 'normal') == 'normal':
            # A batch station's first report IS its first article: opening the
            # FAI window lets it through once, every later report is blocked
            # until the verdict. Blocking the triggering report itself would
            # roll the whole request back and take the fresh inspection with
            # it, leaving a gate with nothing to judge.
            opened = self._maybe_auto_trigger_fai(mo, node)
            if not opened and self.fai_status in ('pending', 'failed'):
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
                insp = self.sudo().fai_inspection_id
                unit = kwargs.get('unit')
                if unit and insp and insp.state in ('draft', 'in_progress'):
                    # Track which SNs are the first articles so the judge
                    # knows exactly which units to pull and measure.
                    insp.unit_ids = [fields.Command.link(unit.id)]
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
        if node and qty_good > 0 and mo:
            # FQC auto gate moved from the route node to the quality document:
            # the FQC SIP (auto_trigger) owns the trigger, not the process
            # route. Cheap pre-check first: companies without any auto FQC
            # SIP skip the spec matching entirely.
            spec_model = self.env['qms.spec'].sudo()
            if spec_model._has_auto_trigger('fqc', company=mo.company_id):
                fqc_spec = spec_model._match_spec(
                    'fqc', product=mo.product_id, node=node, company=mo.company_id,
                )
                if fqc_spec.auto_trigger:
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
                            'spec_id': fqc_spec.id,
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

    def action_create_oqc_inspection(self):
        """Create OQC inspection(s) for outgoing picking lines and block shipment until PASS."""
        self.ensure_one()
        created = self.env['qms.inspection']
        for move in self.move_ids:
            if not move.product_id:
                continue
            qty = move.product_uom_qty or 1.0
            insp = self.env['qms.inspection'].create({
                'stage': 'oqc',
                'picking_id': self.id,
                'partner_id': self.partner_id.id if self.partner_id else False,
                'product_id': move.product_id.id,
                'total_qty': qty,
                'company_id': self.company_id.id or self.env.company.id,
            })
            insp.action_load_spec_and_aql()
            created |= insp
        if created:
            self.qms_oqc_state = 'pending'
        return created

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
                if picking.qms_oqc_state in ('pending', 'failed'):
                    raise UserError(_(
                        'Delivery %(pick)s is blocked by OQC gate (status: %(state)s).',
                        pick=picking.name,
                        state=picking.qms_oqc_state,
                    ))
        return super().button_validate()
