# Part of Odoo. See LICENSE file for full copyright and licensing details.

import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .mes_barcode_rule import BARCODE_SCENE_SELECTION

ZPL_UNSAFE_RE = re.compile(r'[\^~\x00-\x1f\x7f]')
PLACEHOLDER_RE = re.compile(r'\{\{\s*([a-zA-Z0-9_]+)\s*\}\}')

LABEL_SCENE_SELECTION = BARCODE_SCENE_SELECTION + [
    ('traveler', 'Production Traveler Card'),
    ('coc', 'Certificate of Conformance'),
]


class MesLabelTemplate(models.Model):
    _name = 'mes.label.template'
    _description = 'MES Label Template (ZPL / QWeb)'
    _order = 'scene, partner_id, product_id, id'
    _check_company_auto = True

    _code_company_uniq = models.UniqueIndex('(code, company_id)')

    name = fields.Char(string='Template Name', required=True)
    code = fields.Char(string='Template Code', required=True, copy=False, index=True)
    active = fields.Boolean(default=True)
    scene = fields.Selection(
        LABEL_SCENE_SELECTION,
        string='Business Scene',
        required=True,
        default='sn',
        index=True,
    )
    engine = fields.Selection(
        [
            ('zpl', 'ZPL (Thermal Printer)'),
            ('qweb', 'QWeb / PDF Report'),
        ],
        string='Render Engine',
        required=True,
        default='zpl',
        index=True,
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Customer Override',
        index='btree_not_null',
        help='If set, takes priority over product-level and global default templates.',
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product Override',
        index='btree_not_null',
        check_company=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    is_default = fields.Boolean(
        string='Global Default for Scene',
        default=False,
        index=True,
    )
    dpi = fields.Selection(
        [
            ('203', '203 DPI'),
            ('300', '300 DPI'),
            ('600', '600 DPI'),
        ],
        string='Printer DPI',
        default='203',
    )
    label_width_mm = fields.Float(string='Width (mm)', default=50.0)
    label_height_mm = fields.Float(string='Height (mm)', default=30.0)
    zpl_body = fields.Text(
        string='ZPL Template Body',
        default=(
            '^XA\n'
            '^FO30,30^A0N,28,28^FD{{ product_name }}^FS\n'
            '^FO30,70^BY2^BCN,60,Y,N,N^FD{{ barcode }}^FS\n'
            '^FO30,155^A0N,22,22^FDMO: {{ mo_name }}  Date: {{ print_date }}^FS\n'
            '^XZ'
        ),
        help='Use {{ variable }} placeholders such as {{ barcode }}, {{ sn }}, {{ external_sn }}, '
             '{{ product_code }}, {{ product_name }}, {{ mo_name }}, {{ package_code }}, {{ partner_name }}, {{ print_date }}.',
    )
    qweb_report_id = fields.Many2one(
        'ir.actions.report',
        string='QWeb Report Action',
        domain="[('model', '=', 'mes.label.print.log')]",
        help='Optional custom QWeb report action. Defaults to the built-in MES Label QWeb report.',
    )
    qweb_header_title = fields.Char(
        string='QWeb Label Title',
        default='MES Production Label',
    )
    enforce_unique_print = fields.Boolean(
        string='Enforce Anti-Reprint Control',
        default=True,
        help='When enabled, printing the same barcode a second time is blocked until a supervisor approves a reprint.',
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )
    sn_label_template_code = fields.Char(
        string='WSD Label Template Code',
        help='Optional code matching sn.label.template when sn_wsd_label is installed.',
    )

    @api.constrains('engine', 'zpl_body')
    def _check_zpl_body(self):
        for tmpl in self:
            if tmpl.engine == 'zpl' and not (tmpl.zpl_body or '').strip():
                raise ValidationError(_('ZPL templates must define a non-empty ZPL body.'))

    @api.model
    def find_matching_template(self, scene, partner=False, product=False, engine=False, company=False):
        """Resolve template by priority:
        1. scene + partner + product
        2. scene + partner (no product)
        3. scene + product (no partner)
        4. scene + is_default (no partner, no product)
        """
        company_id = (company or self.env.company).id
        base_domain = [
            ('scene', '=', scene),
            ('active', '=', True),
            ('company_id', '=', company_id),
        ]
        if engine:
            base_domain.append(('engine', '=', engine))

        candidates = []
        if partner and product:
            candidates.append(base_domain + [('partner_id', '=', partner.id), ('product_id', '=', product.id)])
        if partner:
            candidates.append(base_domain + [('partner_id', '=', partner.id), ('product_id', '=', False)])
        if product:
            candidates.append(base_domain + [('partner_id', '=', False), ('product_id', '=', product.id)])
        candidates.append(base_domain + [('partner_id', '=', False), ('product_id', '=', False), ('is_default', '=', True)])

        for dom in candidates:
            tmpl = self.search(dom, limit=1)
            if tmpl:
                return tmpl
        return self.browse()

    def _build_render_context(self, values=None, unit=False, package=False, lot=False, barcode_val=False):
        self.ensure_one()
        today_str = fields.Date.to_string(fields.Date.context_today(self))
        ctx = {
            'barcode': barcode_val or '',
            'sn': '',
            'external_sn': '',
            'package_code': '',
            'lot_name': '',
            'product_code': '',
            'product_name': '',
            'mo_name': '',
            'partner_name': self.partner_id.name or '',
            'partner_ref': self.partner_id.ref or '',
            'qty': '',
            'print_date': today_str,
            'template_code': self.code or '',
        }
        if unit:
            ctx.update({
                'sn': unit.sn or '',
                'external_sn': unit.external_sn or '',
                'barcode': barcode_val or unit.external_sn or unit.sn or '',
                'product_code': unit.product_id.default_code or '',
                'product_name': unit.product_id.name or '',
                'mo_name': unit.mo_id.name or '',
                'package_code': unit.package_id.code if unit.package_id else '',
            })
            if unit.unit_type == 'lot':
                ctx['qty'] = str(int(unit.qty) if float(unit.qty).is_integer() else unit.qty)
        if package:
            ctx.update({
                'package_code': package.code or '',
                'barcode': barcode_val or package.code or '',
                'product_code': package.product_id.default_code or '',
                'product_name': package.product_id.name or '',
                'mo_name': package.mo_id.name if package.mo_id else '',
                'qty': str(package.packed_qty),
            })
        if lot:
            ctx.update({
                'lot_name': lot.name or '',
                'barcode': barcode_val or lot.name or '',
                'product_code': lot.product_id.default_code or '',
                'product_name': lot.product_id.name or '',
            })
        if values:
            for key, val in values.items():
                ctx[str(key)] = '' if val is False or val is None else str(val)
        return ctx

    # ------------------------------------------------------------------
    # Optional bridge to the sn_wsd_label rendering engine
    # ------------------------------------------------------------------
    def _get_sn_label_template(self):
        """Resolve the optional bridged sn_wsd_label template.

        sn_wsd_label identifies its templates by record ``name`` (it has no
        dedicated code field), so ``sn_label_template_code`` is matched
        against it; company-specific templates win over globally shared
        ones. Returns ``False`` when the bridge is not configured or
        sn_wsd_label is not installed, and raises a UserError when the code
        matches no active template (an explicit misconfiguration must never
        silently print a different label).
        """
        self.ensure_one()
        code = (self.sn_label_template_code or '').strip()
        if not code or 'sn.label.template' not in self.env:
            return False
        candidates = self.env['sn.label.template'].search([
            ('name', '=', code),
            ('active', '=', True),
        ])
        for template in candidates:
            if not template.company_id or template.company_id == self.company_id:
                return template
        raise UserError(_(
            'Bridged WSD label template "%(code)s" was not found among the active '
            'sn.label.template records (matched by name).',
            code=code,
        ))

    def _render_sn_label_output(self, output='zpl', unit=False, package=False, lot=False, copies=1):
        """Render this label through the sn_wsd_label engine (ZPL / CPCL / PNG).

        Lightweight optional bridge: returns ``False`` when it does not
        apply (no bridging code configured, or sn_wsd_label is not
        installed) so the caller falls back to the built-in ZPL/QWeb
        engines. When the bridge is configured, the sn.label.template
        layout is rendered for the provided record (unit / package / lot)
        whose model matches the bridged template's model.
        """
        self.ensure_one()
        sn_template = self._get_sn_label_template()
        if sn_template is False:
            return False
        record = next(
            (candidate for candidate in (unit, package, lot)
             if candidate and candidate._name == sn_template.model_name),
            False,
        )
        if not record:
            raise UserError(_(
                'Bridged WSD label template "%(template)s" renders records of model '
                '%(model)s, which does not match the printed unit / package / lot record.',
                template=sn_template.name,
                model=sn_template.model_name,
            ))
        renderer = self.env['sn.label.renderer']
        layout = sn_template._to_layout_dict()
        if output == 'zpl':
            return renderer.render_zpl(layout, record, copies=copies)
        if output == 'cpcl':
            return renderer.render_cpcl_json(layout, record, copies=copies)
        if output == 'png':
            return renderer.render_png(layout, record)
        raise UserError(_('Unknown bridged label output format: %s', output))

    def render_zpl(self, values=None, unit=False, package=False, lot=False, barcode_val=False):
        """Render ZPL commands by safe regex placeholder substitution.

        Optional bridge hook: when ``sn_label_template_code`` is configured
        and sn_wsd_label is installed, generation is delegated to the
        sn.label.renderer dialect instead of the regex substitution below.
        """
        self.ensure_one()
        bridged_output = self._render_sn_label_output(
            output='zpl', unit=unit, package=package, lot=lot)
        if bridged_output is not False:
            return bridged_output
        if not self.zpl_body:
            raise UserError(_('Template %s does not have a ZPL body configured.', self.name))
        ctx = self._build_render_context(
            values=values,
            unit=unit,
            package=package,
            lot=lot,
            barcode_val=barcode_val,
        )

        def _replace(match):
            key = match.group(1)
            # Strip ZPL control chars (^ ~) and control/newline chars to prevent command injection
            return ZPL_UNSAFE_RE.sub('', ctx.get(key, ''))

        return PLACEHOLDER_RE.sub(_replace, self.zpl_body)

    def _get_qweb_report(self):
        self.ensure_one()
        if self.qweb_report_id:
            return self.qweb_report_id
        return self.env.ref('mes_barcode_label.action_report_mes_label')

    def action_print_label(
        self,
        barcode_val,
        values=None,
        unit=False,
        package=False,
        lot=False,
        approval_log=False,
    ):
        """Print a label with automatic first-print logging and hard anti-reprint enforcement."""
        self.ensure_one()
        clean_barcode = (barcode_val or '').strip()
        if not clean_barcode:
            raise UserError(_('Barcode value is required for label printing.'))

        PrintLog = self.env['mes.label.print.log']
        prior_count = PrintLog.search_count([
            ('barcode_val', '=', clean_barcode),
            ('scene', '=', self.scene),
            ('state', '=', 'printed'),
            ('company_id', '=', self.company_id.id),
        ])

        if prior_count > 0 and self.enforce_unique_print:
            if not approval_log:
                raise UserError(_(
                    'Anti-reprint block: barcode %(code)s (scene: %(scene)s) was already printed %(cnt)s time(s). '
                    'Submit a reprint request with a reason and obtain supervisor approval first.',
                    code=clean_barcode,
                    scene=self.scene,
                    cnt=prior_count,
                ))
            approval_log.ensure_one()
            if approval_log.barcode_val != clean_barcode or approval_log.template_id != self:
                raise UserError(_('Approval log does not match the requested barcode or template.'))
            return approval_log.action_execute_reprint(values=values)

        zpl_output = False
        if self.engine == 'zpl':
            zpl_output = self.render_zpl(
                values=values,
                unit=unit,
                package=package,
                lot=lot,
                barcode_val=clean_barcode,
            )

        now = fields.Datetime.now()
        log = PrintLog.create({
            'template_id': self.id,
            'barcode_val': clean_barcode,
            'unit_id': unit.id if unit else False,
            'package_id': package.id if package else False,
            'lot_id': lot.id if lot else False,
            'print_seq': prior_count + 1,
            'is_reprint': prior_count > 0,
            'state': 'printed',
            'requested_by': self.env.user.id,
            'requested_at': now,
            'printed_by': self.env.user.id,
            'printed_at': now,
            'zpl_output': zpl_output,
            'company_id': self.company_id.id,
        })

        report_action = False
        if self.engine == 'qweb':
            report_action = self._get_qweb_report().report_action(log)

        return {
            'log_id': log.id,
            'barcode_val': clean_barcode,
            'print_seq': log.print_seq,
            'is_reprint': log.is_reprint,
            'engine': self.engine,
            'zpl_output': zpl_output,
            'report_action': report_action,
        }
