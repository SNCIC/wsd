# Part of Odoo. See LICENSE file for full copyright and licensing details.

import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .mes_barcode_rule import BARCODE_SCENE_SELECTION

ZPL_UNSAFE_RE = re.compile(r'[\^~\x00-\x1f\x7f]')
RAW_UNSAFE_RE = re.compile(r'[\x00-\x1f\x7f]')
PLACEHOLDER_RE = re.compile(r'\{\{\s*([a-zA-Z0-9_]+)\s*\}\}')
RAW_ENGINES = ('zpl', 'cpcl', 'tspl')
# Engine preference for PDA Bluetooth printing: portable CPCL first, then
# TSPL, then desktop ZPL. QWeb/PDF templates are useless over Bluetooth.
PDA_ENGINE_PREFERENCE = ('cpcl', 'tspl', 'zpl')


def _format_label_qty(qty):
    """Normalize a quantity for {{ qty }} template rendering (350.0 -> '350', 12.5 -> '12.5')."""
    try:
        qty_float = float(qty)
    except (TypeError, ValueError):
        return str(qty or '')
    if qty_float.is_integer():
        return str(int(qty_float))
    return str(qty_float)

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
            ('cpcl', 'CPCL (Portable Bluetooth)'),
            ('tspl', 'TSPL (Thermal / Portable)'),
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
             '{{ product_code }}, {{ product_name }}, {{ mo_name }}, {{ material_specification }}, '
             '{{ package_code }}, {{ lot_name }}, {{ qty }}, {{ partner_name }}, {{ print_date }}.',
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
            if tmpl.engine in RAW_ENGINES and not (tmpl.zpl_body or '').strip():
                raise ValidationError(_('Thermal/Bluetooth templates (%s) must define a non-empty command body.', tmpl.engine.upper()))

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
            'material_specification': '',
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
                'material_specification': unit.product_id.material_specification or '',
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
                'material_specification': package.product_id.material_specification or '',
                'mo_name': package.mo_id.name if package.mo_id else '',
                'qty': str(package.packed_qty),
            })
        if lot:
            ctx.update({
                'lot_name': lot.name or '',
                'barcode': barcode_val or lot.name or '',
                'product_code': lot.product_id.default_code or '',
                'product_name': lot.product_id.name or '',
                'material_specification': lot.product_id.material_specification or '',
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

    def render_raw_command(self, values=None, unit=False, package=False, lot=False, barcode_val=False):
        """Render ZPL / CPCL / TSPL raw printer commands by safe regex placeholder substitution.

        Optional bridge hook: for ZPL templates, when ``sn_label_template_code``
        is configured and sn_wsd_label is installed, generation is delegated
        to the sn.label.renderer dialect instead of the regex substitution below.
        """
        self.ensure_one()
        if self.engine == 'zpl':
            bridged_output = self._render_sn_label_output(
                output='zpl', unit=unit, package=package, lot=lot)
            if bridged_output is not False:
                return bridged_output
        if not self.zpl_body:
            raise UserError(_('Template %s does not have a command body configured.', self.name))
        ctx = self._build_render_context(
            values=values,
            unit=unit,
            package=package,
            lot=lot,
            barcode_val=barcode_val,
        )
        unsafe_re = ZPL_UNSAFE_RE if self.engine == 'zpl' else RAW_UNSAFE_RE

        def _replace(match):
            key = match.group(1)
            # Strip ZPL control chars (^ ~) and control/newline chars to prevent command injection
            return unsafe_re.sub('', ctx.get(key, ''))

        return PLACEHOLDER_RE.sub(_replace, self.zpl_body)

    def render_zpl(self, values=None, unit=False, package=False, lot=False, barcode_val=False):
        """Render ZPL commands by safe regex placeholder substitution."""
        return self.render_raw_command(
            values=values,
            unit=unit,
            package=package,
            lot=lot,
            barcode_val=barcode_val,
        )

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
        qty=False,
        copies=1,
    ):
        """Print a label with automatic first-print logging and hard anti-reprint enforcement.

        ``qty`` is the material quantity rendered into the {{ qty }} template
        variable (PDA "改数重打" edits it), ``copies`` repeats the raw printer
        command for multi-copy print jobs; both are logged on the print log.
        """
        self.ensure_one()
        clean_barcode = (barcode_val or '').strip()
        if not clean_barcode:
            raise UserError(_('Barcode value is required for label printing.'))

        try:
            copies_int = int(copies)
        except (TypeError, ValueError):
            copies_int = 1
        if copies_int < 1:
            raise UserError(_('The number of label copies must be a positive integer.'))

        render_values = dict(values or {})
        if qty is not False and qty is not None and 'qty' not in render_values:
            render_values['qty'] = _format_label_qty(qty)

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
            return approval_log.action_execute_reprint(
                values=render_values, qty=qty, copies=copies_int)

        zpl_output = False
        if self.engine in RAW_ENGINES:
            single_output = self.render_raw_command(
                values=render_values,
                unit=unit,
                package=package,
                lot=lot,
                barcode_val=clean_barcode,
            )
            # Multi-copy PDA jobs repeat the whole command body: CPCL bodies
            # end with a single-label PRINT command and TSPL with PRINT n.
            zpl_output = single_output * copies_int if copies_int > 1 else single_output

        label_qty = self._resolve_label_qty(qty, unit=unit, package=package)

        now = fields.Datetime.now()
        log = PrintLog.create({
            'template_id': self.id,
            'barcode_val': clean_barcode,
            'unit_id': unit.id if unit else False,
            'package_id': package.id if package else False,
            'lot_id': lot.id if lot else False,
            'print_seq': prior_count + 1,
            'is_reprint': prior_count > 0,
            'qty': label_qty,
            'copies': copies_int,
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
            'qty': label_qty,
            'copies': copies_int,
            'zpl_output': zpl_output,
            'raw_command': zpl_output,
            'report_action': report_action,
        }

    @api.model
    def _resolve_label_qty(self, qty, unit=False, package=False):
        """Effective logged qty: explicit parameter first, else the record context qty."""
        if qty is not False and qty is not None:
            try:
                return float(qty)
            except (TypeError, ValueError):
                return 0.0
        if unit and unit.unit_type == 'lot':
            return float(unit.qty or 0.0)
        if package:
            return float(package.packed_qty or 0.0)
        return 0.0

    # ------------------------------------------------------------------
    # PDA Quick Print screen (OWL client action) backend support
    # ------------------------------------------------------------------

    @api.model
    def _pda_template_candidate_domains(self, scene, product=False):
        """Template priority levels for the PDA auto-match: product-specific
        first, then the scene global default."""
        base_domain = [
            ('scene', '=', scene),
            ('active', '=', True),
            ('company_id', '=', self.env.company.id),
        ]
        domains = []
        if product:
            domains.append(base_domain + [('product_id', '=', product.id)])
        domains.append(base_domain + [('is_default', '=', True)])
        return domains

    @api.model
    def _pda_resolve_template(self, scene, product=False, engine=False):
        """Auto-match a Bluetooth-ready template for the PDA screen.

        Priority: product-specific template > scene default template; within
        each level prefer portable engines (CPCL > TSPL > ZPL) unless an
        explicit engine was requested. QWeb/PDF templates never match here.
        """
        engines = [engine] if engine else list(PDA_ENGINE_PREFERENCE)
        for domain in self._pda_template_candidate_domains(scene, product=product):
            for candidate_engine in engines:
                tmpl = self.search(
                    domain + [('engine', '=', candidate_engine)], limit=1)
                if tmpl:
                    return tmpl
        return self.browse()

    @api.model
    def _pda_template_info(self, tmpl):
        """Serialize a template for the PDA screen (matched badge + gear switcher)."""
        if not tmpl:
            return False
        return {
            'id': tmpl.id,
            'name': tmpl.name,
            'code': tmpl.code,
            'scene': tmpl.scene,
            'engine': tmpl.engine,
            'is_product_specific': bool(tmpl.product_id),
            'is_default': bool(tmpl.is_default),
            'enforce_unique_print': bool(tmpl.enforce_unique_print),
        }

    @api.model
    def action_pda_list_templates(self, scene, product_id=False, engine=False):
        """PDA RPC: auto-matched template + the scene candidates for the gear switcher.

        :param scene: business scene key (e.g. 'traveler' for MO completion, 'lot' for reprints)
        :param product_id: optional product.product for product-specific matching
        :param engine: optional explicit engine filter (cpcl / tspl / zpl)
        :return: {'matched': template info or False, 'candidates': [template info]}
        """
        product = self.env['product.product'].browse(product_id) if product_id else False
        matched = self._pda_resolve_template(scene, product=product, engine=engine)
        candidates = []
        if not engine:
            # Offer every raw-engine template of the scene (QWeb cannot print over Bluetooth)
            candidates = self.search([
                ('scene', '=', scene),
                ('active', '=', True),
                ('company_id', '=', self.env.company.id),
                ('engine', 'in', list(RAW_ENGINES)),
            ], order='is_default, product_id desc, id')
        else:
            candidates = self.search([
                ('scene', '=', scene),
                ('active', '=', True),
                ('company_id', '=', self.env.company.id),
                ('engine', '=', engine),
            ], order='is_default, product_id desc, id')
        return {
            'matched': self._pda_template_info(matched),
            'candidates': [self._pda_template_info(t) for t in candidates],
        }

    @api.model
    def action_pda_list_mos(self, term='', limit=20, mo_id=False):
        """PDA RPC (Mode A): active manufacturing orders for scan / pick.

        :param term: scan text matched against MO name / product code / product name
        :param limit: max rows (default 20)
        :param mo_id: when given, fetch exactly this MO (document button pre-fill)
        :return: list of MO dicts with product / spec / lot / qty for auto-fill
        """
        domain = [('state', 'in', ('confirmed', 'progress', 'to_close'))]
        if mo_id:
            domain = [('id', '=', int(mo_id))]
        else:
            term = (term or '').strip()
            if term:
                domain = domain + [
                    '|', '|',
                    ('name', 'ilike', term),
                    ('product_id.default_code', 'ilike', term),
                    ('product_id.name', 'ilike', term),
                ]
        productions = self.env['mrp.production'].search(domain, limit=limit)
        result = []
        for mo in productions:
            lot = mo.lot_producing_ids[:1]
            qty = mo.qty_producing or mo.product_qty
            result.append({
                'id': mo.id,
                'name': mo.name,
                'state': mo.state,
                'product_id': mo.product_id.id,
                'product_code': mo.product_id.default_code or '',
                'product_name': mo.product_id.name or '',
                'material_specification': mo.product_id.material_specification or '',
                'lot_id': lot.id or False,
                'lot_name': lot.name or '',
                'qty': qty,
                'uom': mo.product_id.uom_id.name or '',
            })
        return result

    @api.model
    def action_pda_search_material(self, term='', limit=20):
        """PDA RPC (Mode B): fuzzy search products (default_code / name) and stock lots.

        :param term: scanned barcode or fuzzy text; empty term returns no rows
        :return: {'products': [...], 'lots': [...]} for the result list
        """
        term = (term or '').strip()
        if not term:
            return {'products': [], 'lots': []}
        products = self.env['product.product'].search(
            ['|', ('default_code', 'ilike', term), ('name', 'ilike', term)],
            limit=limit,
        )
        lots = self.env['stock.lot'].search(
            [('name', 'ilike', term)], limit=limit,
        )
        product_lines = [{
            'kind': 'product',
            'product_id': product.id,
            'product_code': product.default_code or '',
            'product_name': product.name or '',
            'material_specification': product.material_specification or '',
            'tracking': product.tracking,
            'uom': product.uom_id.name or '',
            'lot_id': False,
            'lot_name': '',
            'on_hand': False,
        } for product in products]
        lot_lines = [{
            'kind': 'lot',
            'product_id': lot.product_id.id,
            'product_code': lot.product_id.default_code or '',
            'product_name': lot.product_id.name or '',
            'material_specification': lot.product_id.material_specification or '',
            'tracking': lot.product_id.tracking,
            'uom': lot.product_id.uom_id.name or '',
            'lot_id': lot.id,
            'lot_name': lot.name or '',
            'on_hand': lot.product_qty,
        } for lot in lots]
        return {'products': product_lines, 'lots': lot_lines}

    @api.model
    def action_pda_recent_prints(self, limit=5):
        """PDA RPC: the current user's last printed labels for quick reprint.

        :param limit: number of history rows (default 5)
        :return: list of print log dicts (barcode, qty, copies, template, records)
        """
        try:
            limit_int = max(1, int(limit))
        except (TypeError, ValueError):
            limit_int = 5
        logs = self.env['mes.label.print.log'].search([
            ('state', '=', 'printed'),
            ('printed_by', '=', self.env.user.id),
        ], order='printed_at desc, id desc', limit=limit_int)
        return [{
            'log_id': log.id,
            'barcode_val': log.barcode_val,
            'scene': log.scene,
            'engine': log.engine,
            'qty': log.qty,
            'copies': log.copies,
            'is_reprint': log.is_reprint,
            'printed_at': fields.Datetime.to_string(log.printed_at) if log.printed_at else '',
            'template_id': log.template_id.id,
            'template_name': log.template_id.name,
            'unit_id': log.unit_id.id or False,
            'package_id': log.package_id.id or False,
            'lot_id': log.lot_id.id or False,
        } for log in logs]

    @api.model
    def action_pda_print_label(
        self,
        scene,
        barcode_val,
        values=None,
        unit_id=False,
        package_id=False,
        lot_id=False,
        product_id=False,
        partner_id=False,
        engine=False,
        template_id=False,
        qty=False,
        copies=1,
    ):
        """PDA RPC entry point: resolve template and return raw ZPL/CPCL/TSPL
        command payload for Bluetooth printing.

        The template is auto-matched (product-specific > scene default, CPCL/
        TSPL first) unless ``template_id`` or an explicit ``engine`` forces a
        choice. ``qty`` is rendered into the {{ qty }} template variable and
        logged together with ``copies`` (both editable on the PDA screen so a
        reprint can change the printed quantity without touching the copies).
        """
        try:
            copies_int = int(copies)
        except (TypeError, ValueError):
            copies_int = 1
        if copies_int < 1:
            raise UserError(_('The number of label copies must be a positive integer.'))

        unit = self.env['mes.unit'].browse(unit_id) if unit_id else False
        package = self.env['mes.package'].browse(package_id) if package_id else False
        lot = self.env['stock.lot'].browse(lot_id) if lot_id else False
        product = (
            self.env['product.product'].browse(product_id) if product_id
            else (unit.product_id if unit else (package.product_id if package else (lot.product_id if lot else False)))
        )
        partner = self.env['res.partner'].browse(partner_id) if partner_id else False

        if template_id:
            tmpl = self.env['mes.label.template'].browse(int(template_id)).exists()
            if not tmpl or not tmpl.active:
                raise UserError(_('The selected label template no longer exists or is archived.'))
            if tmpl.engine not in RAW_ENGINES:
                raise UserError(_(
                    'Template %(name)s uses the %(engine)s engine which cannot print over '
                    'Bluetooth; pick a CPCL / TSPL / ZPL template instead.',
                    name=tmpl.name,
                    engine=tmpl.engine,
                ))
        else:
            tmpl = self._pda_resolve_template(
                scene=scene,
                product=product,
                engine=engine,
            )
            if not tmpl:
                raise UserError(_(
                    'No Bluetooth-ready (CPCL / TSPL / ZPL) label template found for scene '
                    '%(scene)s. Maintain one in Label Templates or switch the engine with the '
                    'gear icon.',
                    scene=scene,
                ))
        res = tmpl.action_print_label(
            barcode_val=barcode_val,
            values=values,
            unit=unit,
            package=package,
            lot=lot,
            qty=qty,
            copies=copies_int,
        )
        res['scene'] = tmpl.scene
        res['template_id'] = tmpl.id
        res['template_name'] = tmpl.name
        return res
