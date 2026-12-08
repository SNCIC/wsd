# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, fields, models
from odoo.exceptions import UserError

from .mes_tooling import MACHINE_TOOLING_TYPES


class MrpWorkcenter(models.Model):
    _inherit = 'mrp.workcenter'

    smt_feeder_check_mode = fields.Selection(
        [
            ('none', 'No Check (Optional Record Only)'),
            ('basic', 'Basic (Required & No Duplicate Active Slot)'),
            ('strict', 'Strict (Feeder Master, Status, Maintenance & Type)'),
        ],
        string='SMT Feeder Check Mode',
        default='none',
        required=True,
        help=(
            'Controls feeder barcode validation during SMT reel loading:\n'
            '- No Check: feeder barcode is optional and stored for traceability only.\n'
            '- Basic: feeder barcode is required and cannot be active on two slots simultaneously.\n'
            '- Strict: feeder must exist in MES Feeder Master, be available, within maintenance due date, '
            'and match the slot feeder type.'
        ),
    )

    def _mes_check_execution_guards(self, mo, node, qty=1.0, mode='sn_pass', **kwargs):
        res = super()._mes_check_execution_guards(mo, node, qty=qty, mode=mode, **kwargs)
        if kwargs.get('is_panel_child'):
            return res
        now = kwargs.get('now') or fields.Datetime.now()

        # 1. Validate active station feeds (solder paste open-time & MSD floor-life).
        #    On a production line the material lock covers every station of the
        #    line: an expired MSD reel still mounted on one placement machine
        #    blocks SPI / AOI scans on the same line as well.
        if mo:
            line = self.env['mes.station.feed']._get_line_scope_workcenters(self)
            feed_domain = [
                ('mo_id', '=', mo.id),
                ('is_active', '=', True),
            ]
            if line:
                feed_domain.append(('workcenter_id', 'child_of', line.id))
            else:
                feed_domain.append(('workcenter_id', '=', self.id))
            active_feeds = self.env['mes.station.feed'].search(feed_domain)
            for feed in active_feeds:
                if feed.feed_mode == 'paste':
                    feed.lot_id._check_paste_valid_for_pass(now=now)
                elif feed.lot_id._is_msd_controlled():
                    feed.lot_id._check_msd_ready_for_feed(now=now)

        # 2. Validate mounted machine tooling (block if cleaning_required / maintenance / scrapped)
        mounted_toolings = self.env['mes.tooling'].search([
            ('current_workcenter_id', '=', self.id),
            ('tooling_type', 'in', MACHINE_TOOLING_TYPES),
        ])
        for tooling in mounted_toolings:
            if tooling.state != 'in_use':
                raise UserError(_(
                    'Tooling %(code)s on %(wc)s is locked in state "%(state)s" and cannot continue passing.',
                    code=tooling.code, wc=self.name, state=tooling.state,
                ))
        return res

    def _mes_on_execution_completed(self, mo, node, qty_good=1.0, qty_ng=0.0, qty_scrap=0.0, mode='sn_pass', **kwargs):
        res = super()._mes_on_execution_completed(
            mo, node, qty_good=qty_good, qty_ng=qty_ng, qty_scrap=qty_scrap, mode=mode, **kwargs
        )
        if kwargs.get('is_panel_child'):
            return res
        now = kwargs.get('now') or fields.Datetime.now()

        # Increment machine tooling usage once per panel, standalone unit pass, or batch report
        active_toolings = self.env['mes.tooling'].search([
            ('current_workcenter_id', '=', self.id),
            ('tooling_type', 'in', MACHINE_TOOLING_TYPES),
            ('state', '=', 'in_use'),
        ])
        if active_toolings:
            active_toolings.action_record_use(count=1, now=now)
        return res
