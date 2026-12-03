# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MesUnit(models.Model):
    _inherit = 'mes.unit'

    sn_pool_line_ids = fields.One2many(
        'mes.sn.pool.line',
        'unit_id',
        string='Bound SN Pool Entries',
    )
    label_print_log_ids = fields.One2many(
        'mes.label.print.log',
        'unit_id',
        string='Label Print Logs',
    )
    label_print_count = fields.Integer(
        string='Label Prints',
        compute='_compute_label_print_count',
    )

    @api.depends('label_print_log_ids.state')
    def _compute_label_print_count(self):
        grouped = self.env['mes.label.print.log']._read_group(
            domain=[('unit_id', 'in', self.ids), ('state', '=', 'printed')],
            groupby=['unit_id'],
            aggregates=['__count'],
        )
        counts = {unit.id: count for unit, count in grouped}
        for unit in self:
            unit.label_print_count = counts.get(unit.id, 0)

    def _on_external_sn_unbound(self, old_external_sn, disposition, reason=''):
        """Sync SN pool line state when an external nameplate SN is unbound from a unit."""
        super()._on_external_sn_unbound(old_external_sn, disposition, reason=reason)
        pool_lines = self.env['mes.sn.pool.line'].search([
            ('sn', '=', old_external_sn),
            ('company_id', '=', self.company_id.id),
        ])
        if not pool_lines:
            return True
        if disposition == 'release':
            pool_lines.write({
                'state': 'available',
                'unit_id': False,
                'mo_id': False,
                'bound_at': False,
                'assigned_at': False,
                'assigned_by': False,
                'void_reason': False,
            })
        elif disposition == 'void':
            pool_lines.write({
                'state': 'void',
                'void_reason': reason or _('Voided during controlled nameplate unbind'),
            })
        return True

    def action_print_unit_label(self, template=False, scene=False, approval_log=False):
        """Opt-in helper to print a label for this unit using matching or specified template."""
        self.ensure_one()
        Template = self.env['mes.label.template']
        target_scene = scene or ('traveler' if self.unit_type == 'lot' else 'sn')
        tmpl = template
        if not tmpl:
            tmpl = Template.find_matching_template(
                scene=target_scene,
                product=self.product_id,
                company=self.company_id,
            )
            if not tmpl and self.unit_type == 'lot' and target_scene == 'traveler':
                tmpl = Template.find_matching_template(
                    scene='sn',
                    product=self.product_id,
                    company=self.company_id,
                )
        if not tmpl:
            raise UserError(_('No active label template found for scene %s.', target_scene))
        barcode_val = self.external_sn if target_scene == 'nameplate' and self.external_sn else self.sn
        return tmpl.action_print_label(
            barcode_val=barcode_val,
            unit=self,
            approval_log=approval_log,
        )


class MesPackage(models.Model):
    _inherit = 'mes.package'

    sn_pool_line_ids = fields.One2many(
        'mes.sn.pool.line',
        'package_id',
        string='Bound SN Pool Entries',
    )
    label_print_log_ids = fields.One2many(
        'mes.label.print.log',
        'package_id',
        string='Label Print Logs',
    )
    label_print_count = fields.Integer(
        string='Label Prints',
        compute='_compute_label_print_count',
    )

    @api.depends('label_print_log_ids.state')
    def _compute_label_print_count(self):
        grouped = self.env['mes.label.print.log']._read_group(
            domain=[('package_id', 'in', self.ids), ('state', '=', 'printed')],
            groupby=['package_id'],
            aggregates=['__count'],
        )
        counts = {pkg.id: count for pkg, count in grouped}
        for pkg in self:
            pkg.label_print_count = counts.get(pkg.id, 0)

    def action_print_package_label(self, template=False, approval_log=False):
        """Opt-in helper to print a box or pallet label for this package."""
        self.ensure_one()
        scene = 'pallet' if self.package_type == 'pallet' else 'box'
        tmpl = template or self.env['mes.label.template'].find_matching_template(
            scene=scene,
            product=self.product_id,
            company=self.company_id,
        )
        if not tmpl:
            raise UserError(_('No active label template found for scene %s.', scene))
        return tmpl.action_print_label(
            barcode_val=self.code,
            package=self,
            approval_log=approval_log,
        )
