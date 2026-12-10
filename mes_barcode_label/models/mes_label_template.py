# Part of Odoo. See LICENSE file for full copyright and licensing details.

import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

from .mes_barcode_rule import BARCODE_SCENE_SELECTION

ZPL_UNSAFE_RE = re.compile(r'[\^~\x00-\x1f\x7f]')
RAW_UNSAFE_RE = re.compile(r'[\x00-\x1f\x7f]')
PLACEHOLDER_RE = re.compile(r'\{\{\s*([a-zA-Z0-9_]+)\s*\}\}')
RAW_ENGINES = ('zpl', 'cpcl', 'tspl')
# Upper bound for PDA label copies in a single Bluetooth print job.
MAX_PDA_COPIES = 999
# Engine preference for PDA Bluetooth printing: portable CPCL first, then
# TSPL, then desktop ZPL. QWeb/PDF templates are useless over Bluetooth.
PDA_ENGINE_PREFERENCE = ('cpcl', 'tspl', 'zpl')
# Dots per millimeter per printer DPI class (203 dpi -> 8 dots/mm CPCL norm).
CPCL_DOTS_PER_MM = {'203': 8, '300': 12, '600': 24}


def _format_label_qty(qty):
    """Normalize a quantity for {{ qty }} template rendering (350.0 -> '350', 12.5 -> '12.5')."""
    try:
        qty_float = float(qty)
    except (TypeError, ValueError):
        return str(qty or '')
    if qty_float.is_integer():
        return str(int(qty_float))
    return str(qty_float)


def _cpcl_text_size(dpi, height_mm):
    """Native TEXT "bold" multiplier for a text row of ``height_mm`` mm.

    CPCL built-in font 7 renders a 24-dot high bitmap; the JSON ``bold``
    field acts as its size multiplier (vendor printer_sdk.js contract, same
    as sn_wsd_label's sn.label.renderer).
    """
    dots = int(round((height_mm or 0) * CPCL_DOTS_PER_MM.get(str(dpi), 8)))
    return max(1, min(10, dots // 24))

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
    print_rotation = fields.Selection(
        [
            ('0', 'None (as designed)'),
            ('90', '90 degrees clockwise'),
            ('180', '180 degrees'),
            ('270', '270 degrees clockwise'),
        ],
        string='Print Rotation',
        default='0',
        help='Rotate the whole label when translating CPCL to PrintServer JSON. '
             'Design the label in its natural orientation (e.g. landscape 80x60), '
             'then print it rotated onto portrait-fed media (60mm head x 80mm length).',
    )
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
            'product_barcode': '',
            'material_specification': '',
            'mo_name': '',
            'picking_name': '',
            'doc_name': '',
            'workshop_name': '',
            'uom_name': '',
            'partner_name': self.partner_id.name or '',
            'partner_ref': self.partner_id.ref or '',
            'qty': '',
            'print_qty': '',
            'copies': '1',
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
                'product_barcode': unit.product_id.barcode or '',
                'material_specification': unit.product_id.material_specification or '',
                'mo_name': unit.mo_id.name or '',
                'package_code': unit.package_id.code if unit.package_id else '',
            })
            if unit.unit_type == 'lot':
                qty_str = _format_label_qty(unit.qty)
                ctx['qty'] = qty_str
                ctx['print_qty'] = qty_str
        if package:
            qty_str = _format_label_qty(package.packed_qty)
            ctx.update({
                'package_code': package.code or '',
                'barcode': barcode_val or package.code or '',
                'product_code': package.product_id.default_code or '',
                'product_name': package.product_id.name or '',
                'product_barcode': package.product_id.barcode or '',
                'material_specification': package.product_id.material_specification or '',
                'mo_name': package.mo_id.name if package.mo_id else '',
                'qty': qty_str,
                'print_qty': qty_str,
            })
        if lot:
            ctx.update({
                'lot_name': lot.name or '',
                'barcode': barcode_val or lot.name or '',
                'product_code': lot.product_id.default_code or '',
                'product_name': lot.product_id.name or '',
                'product_barcode': lot.product_id.barcode or '',
                'material_specification': lot.product_id.material_specification or '',
                'uom_name': lot.product_id.uom_id.name or '',
            })
        if values:
            for key, val in values.items():
                ctx[str(key)] = '' if val is False or val is None else str(val)
            if ctx.get('print_qty') and not ctx.get('qty'):
                ctx['qty'] = ctx['print_qty']
            elif ctx.get('qty') and not ctx.get('print_qty'):
                ctx['print_qty'] = ctx['qty']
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

    def render_raw_command(self, values=None, unit=False, package=False, lot=False, barcode_val=False, copies=1):
        """Render ZPL / CPCL / TSPL raw printer commands by safe regex placeholder substitution.

        Optional bridge hook: for ZPL templates, when ``sn_label_template_code``
        is configured and sn_wsd_label is installed, generation is delegated
        to the sn.label.renderer dialect instead of the regex substitution below.

        ``copies`` repeats the command body when the body has no ``{{ copies }}``
        placeholder (CPCL bodies end with a single-label PRINT command), and is
        substituted as ``{{ copies }}`` otherwise.
        """
        self.ensure_one()
        if self.engine == 'zpl':
            bridged_output = self._render_sn_label_output(
                output='zpl', unit=unit, package=package, lot=lot, copies=copies)
            if bridged_output is not False:
                return bridged_output
        if not self.zpl_body:
            raise UserError(_('Template %s does not have a command body configured.', self.name))
        copies_int = int(copies or 1)
        if copies_int < 1 or copies_int > MAX_PDA_COPIES:
            raise UserError(_('Copies must be between 1 and %s.', MAX_PDA_COPIES))
        merged_values = dict(values or {})
        merged_values.setdefault('copies', str(copies_int))
        ctx = self._build_render_context(
            values=merged_values,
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

        rendered = PLACEHOLDER_RE.sub(_replace, self.zpl_body)
        has_copies_placeholder = any(
            m.group(1) == 'copies' for m in PLACEHOLDER_RE.finditer(self.zpl_body)
        )
        if copies_int > 1 and not has_copies_placeholder:
            return '\n'.join([rendered] * copies_int)
        return rendered

    def render_zpl(self, values=None, unit=False, package=False, lot=False, barcode_val=False):
        """Render ZPL commands by safe regex placeholder substitution."""
        return self.render_raw_command(
            values=values,
            unit=unit,
            package=package,
            lot=lot,
            barcode_val=barcode_val,
        )

    def render_cpcl_json(self, values=None, unit=False, package=False, lot=False,
                         barcode_val=False, copies=1):
        """Render this CPCL template as vendor PrintServer JSON commands.

        The rendered CPCL text body (placeholder substitution, shared with
        render_raw_command) is translated line by line into the K300/K329
        PrintServer APP JSON contract (``INIT`` / ``PAGE-WIDTH`` / ``TEXT`` /
        ``BARCODE`` / ``BITMAP`` / ``PRINT``), matching the vendor
        printer_sdk.js demo pages and the sn_wsd_label CPCL channel. The
        payload is what the browser base64-encodes into
        ``printserver:cpcl?content=``.

        Non-ASCII text (Chinese product names, ...) is rasterized server-side
        into a BITMAP command: portable CPCL font 0/7 have no CJK glyphs.
        ASCII text keeps the native firmware font for crisp small print.

        :return: list of JSON-serializable command dicts, one label per body
            repetition (multi-copy jobs already repeat the body).
        """
        self.ensure_one()
        if self.engine != 'cpcl':
            raise UserError(_(
                'CPCL JSON rendering requires a CPCL template (got %s).',
                self.engine,
            ))
        rendered = self.render_raw_command(
            values=values,
            unit=unit,
            package=package,
            lot=lot,
            barcode_val=barcode_val,
            copies=copies,
        )
        return self._translate_cpcl_body_to_json(rendered)

    def _translate_cpcl_body_to_json(self, rendered_body):
        """Translate a rendered CPCL text body into PrintServer JSON commands."""
        dpi = self.dpi or '203'
        dots_per_mm = CPCL_DOTS_PER_MM.get(str(dpi), 8)
        rotation = int(self.print_rotation or 0) % 360
        label_height = max(1, int(round((self.label_height_mm or 30.0) * dots_per_mm)))
        page_width = max(1, int(round((self.label_width_mm or 60.0) * dots_per_mm)))
        page_width = min(page_width, 640)  # print head limit: 72mm (576) K300 / 80mm (640) media
        # The design canvas is page_width x label_height; a 90/270 rotation
        # prints it on media whose head direction carries the design height.
        if rotation in (90, 270):
            feed_width, feed_height = label_height, page_width
        else:
            feed_width, feed_height = page_width, label_height

        # One label per repetition: render_raw_command joins multi-copy bodies
        # with '\n' and each body ends with its own PRINT command. When the
        # body carries no PRINT line, treat the whole body as one label.
        label_blocks = []
        current_block = []
        for raw_line in (rendered_body or '').splitlines():
            line = raw_line.strip()
            if not line:
                continue
            current_block.append(line)
            if line.upper() == 'PRINT':
                label_blocks.append(current_block)
                current_block = []
        if current_block:
            label_blocks.append(current_block + ['PRINT'])

        commands = []
        for block in label_blocks:
            # CPCL header: "! offset h-pitch v-pitch height copies" (the
            # rendered {{ copies }} placeholder lands on the last token).
            copies = 1
            for line in block:
                tokens = line.split()
                if tokens and tokens[0] == '!':
                    last = tokens[-1]
                    if last.isdigit():
                        try:
                            copies = max(1, min(int(last), MAX_PDA_COPIES))
                        except ValueError:
                            copies = 1
                    break
            commands.append({'tag': 'INIT', 'height': feed_height,
                             'offset': 0, 'copies': copies})
            commands.append({'tag': 'PAGE-WIDTH', 'width': feed_width})
            commands.extend(self._translate_cpcl_block(block, page_width, rotation, label_height))
            commands.append({'tag': 'PRINT'})
        return commands

    @staticmethod
    def _cpcl_rotate_point(x, y, rotation, design_w, design_h):
        """Map a design-space point onto the rotated canvas (clockwise)."""
        if rotation == 90:
            return design_h - y, x
        if rotation == 180:
            return design_w - x, design_h - y
        if rotation == 270:
            return y, design_w - x
        return x, y

    @classmethod
    def _cpcl_rotate_top_left(cls, x, y, elem_w, elem_h, rotation, design_w, design_h):
        """Map the top-left corner of an element of size elem_w x elem_h."""
        if rotation == 90:
            return design_h - y - elem_h, x
        if rotation == 180:
            return design_w - x - elem_w, design_h - y - elem_h
        if rotation == 270:
            return y, design_w - x - elem_w
        return x, y

    @staticmethod
    def _cpcl_rotate_bitmap(image, rotation):
        """Rotate a rasterized label bitmap clockwise by ``rotation`` degrees."""
        from PIL import Image

        transposes = {90: Image.Transpose.ROTATE_270,
                      180: Image.Transpose.ROTATE_180,
                      270: Image.Transpose.ROTATE_90}
        return image.transpose(transposes[rotation])

    @staticmethod
    def _cpcl_qr_est_size(value, unit):
        """Rough QR side in dots (byte-mode module count x module unit)."""
        modules = 21 + 4 * max(0, (int(len(value or '') ** 0.5) - 1) // 2)
        return modules * max(1, unit)

    def _translate_cpcl_block(self, block, page_width, rotation=0, design_h=0):
        """Translate one CPCL label block (token lines) into JSON commands."""
        commands = []
        for line in block:
            tokens = line.split()
            if not tokens:
                continue
            keyword = tokens[0].upper()
            args = tokens[1:]
            if keyword in ('PRINT', '!'):
                continue  # PRINT is emitted per block; '!' parsed by the caller
            if keyword == 'TEXT':
                commands.extend(self._cpcl_json_text(args, page_width, rotation, design_h))
            elif keyword == 'BARCODE':
                commands.extend(self._cpcl_json_barcode(args))
            elif keyword == 'QRCODE':
                commands.extend(self._cpcl_json_qrcode(args, rotation, page_width, design_h))
            elif keyword == 'BOX':
                commands.extend(self._cpcl_json_box(args, rotation, page_width, design_h))
            elif keyword == 'LINE':
                commands.extend(self._cpcl_json_line(args, rotation, page_width, design_h))
        return commands

    @staticmethod
    def _cpcl_split_text_args(args):
        """Split TEXT args into (font, size, x, y, text).

        CPCL TEXT syntax: ``TEXT font size x y {options} text``; options
        like rotation keywords are skipped until the two coordinate ints are
        found, everything after them is the printable text.
        """
        if len(args) < 4:
            return None
        try:
            font = int(args[0])
            size = int(args[1])
        except (TypeError, ValueError):
            return None
        x, y = None, None
        rest = []
        for arg in args[2:]:
            if x is None:
                x = int(arg)
            elif y is None:
                y = int(arg)
            else:
                rest.append(arg)
            # keep scanning until both coordinates are found
        if x is None or y is None:
            return None
        return font, size, x, y, ' '.join(rest)

    def _cpcl_json_text(self, args, page_width, rotation=0, design_h=0):
        """Translate one CPCL TEXT line to JSON TEXT / BITMAP commands."""
        parsed = self._cpcl_split_text_args(args)
        if not parsed:
            return []
        font, size, x, y, text = parsed
        if not text:
            return []
        if text.isascii() and not rotation:
            bold = max(1, min(10, size if 1 <= size <= 10 else 1))
            return [{'tag': 'TEXT', 'font': font, 'bold': bold, 'x': x, 'y': y,
                     'value': text}]
        # Chinese / mixed text (or a rotated print): rasterize server-side
        # into a BITMAP command; rotation also transposes the bitmap.
        image = self._cpcl_render_text_bitmap(text, page_width - x)
        if image is None:
            return []
        elem_w, elem_h = image.size
        if rotation:
            x, y = self._cpcl_rotate_top_left(
                x, y, elem_w, elem_h, rotation, page_width, design_h)
            image = self._cpcl_rotate_bitmap(image, rotation)
        return [{'tag': 'BITMAP', 'x': x, 'y': y, 'width': image.width,
                 'threshold': 127,
                 'value': self._cpcl_image_base64_png(image)}]

    def _cpcl_json_barcode(self, args):
        """Translate one CPCL BARCODE line to a JSON BARCODE command.

        CPCL syntax: ``BARCODE type width ratio height x y text``.
        """
        if len(args) < 7:
            return []
        try:
            width = int(args[1])
            ratio = int(args[2]) if args[2].isdigit() else 1
            height = int(args[3])
            x = int(args[4])
            y = int(args[5])
        except (TypeError, ValueError):
            return []
        return [{'tag': 'BARCODE', 'type': args[0], 'width': max(1, width),
                 'ratio': max(0, ratio), 'height': height, 'x': x, 'y': y,
                 'value': ' '.join(args[6:])}]

    def _cpcl_json_qrcode(self, args, rotation=0, design_w=0, design_h=0):
        """Translate one CPCL QRCODE line to a JSON QRCODE command.

        CPCL Urovo syntax: ``QRCODE level mode x y [vert hor] [cell height]
        text``: two optional numeric geometry pairs may follow the
        coordinates; the first non-numeric token starts the encoded text.
        Vendor JSON wants level, mode, x, y, n (spec, 2), u (module unit).
        """
        if not args:
            return []
        level = args[0] if len(args) > 0 else 'M'
        mode = args[1] if len(args) > 1 else 'A'
        if len(args) < 3:
            return []
        try:
            x = int(args[2])
            y = int(args[3])
        except (TypeError, ValueError):
            return []
        # Skip up to two numeric geometry pairs, remember the last numeric
        # value in the 1..32 range as the module unit (cell height).
        unit = 4
        text_index = len(args)
        skipped = 0
        for index, arg in enumerate(args[4:], start=4):
            if not arg.isdigit() or skipped >= 4:
                text_index = index
                break
            candidate = int(arg)
            if 1 <= candidate <= 32:
                unit = candidate
            skipped += 1
        else:
            text_index = len(args)
        value = ' '.join(args[text_index:]) if text_index < len(args) else ''
        if not value:
            return []
        if rotation:
            est = self._cpcl_qr_est_size(value, unit)
            x, y = self._cpcl_rotate_top_left(
                x, y, est, est, rotation, design_w, design_h)
        return [{'tag': 'QRCODE', 'level': level, 'mode': mode, 'x': x, 'y': y,
                 'n': 2, 'u': unit, 'value': value}]

    def _cpcl_json_box(self, args, rotation=0, design_w=0, design_h=0):
        """Translate one CPCL BOX line to a JSON BOX command.

        CPCL syntax: ``BOX x0 y0 x1 y1 thickness``.
        """
        if len(args) < 4:
            return []
        try:
            x0, y0, x1, y1 = (int(a) for a in args[:4])
        except (TypeError, ValueError):
            return []
        if rotation:
            x0, y0 = self._cpcl_rotate_point(x0, y0, rotation, design_w, design_h)
            x1, y1 = self._cpcl_rotate_point(x1, y1, rotation, design_w, design_h)
            x0, x1 = min(x0, x1), max(x0, x1)
            y0, y1 = min(y0, y1), max(y0, y1)
        thickness = int(args[4]) if len(args) > 4 and args[4].isdigit() else 2
        return [{'tag': 'BOX', 'x': x0, 'y': y0, 'xEnd': max(x1, x0 + 1),
                 'yEnd': max(y1, y0 + 1), 'width': max(1, thickness)}]

    def _cpcl_json_line(self, args, rotation=0, design_w=0, design_h=0):
        """Translate one CPCL LINE line to a JSON LINE command.

        CPCL syntax: ``LINE x0 y0 x1 y1 thickness``.
        """
        if len(args) < 4:
            return []
        try:
            x0, y0, x1, y1 = (int(a) for a in args[:4])
        except (TypeError, ValueError):
            return []
        if rotation:
            x0, y0 = self._cpcl_rotate_point(x0, y0, rotation, design_w, design_h)
            x1, y1 = self._cpcl_rotate_point(x1, y1, rotation, design_w, design_h)
        thickness = int(args[4]) if len(args) > 4 and args[4].isdigit() else 2
        return [{'tag': 'LINE', 'x': x0, 'y': y0, 'xEnd': x1, 'yEnd': y1,
                 'width': max(1, thickness)}]

    @staticmethod
    def _cpcl_font_path():
        """CJK font for server-side text raster: NotoSansSC shipped by
        sn_wsd_label when installed, else the OS font directory."""
        from pathlib import Path

        from odoo.modules.module import get_module_path
        for module in ('sn_wsd_label', 'mes_barcode_label'):
            module_path = get_module_path(module)
            if module_path:
                font_path = Path(module_path) / 'static' / 'fonts' / 'NotoSansSC-VF.ttf'
                if font_path.exists():
                    return str(font_path)
        fallback = Path('C:/Windows/Fonts/msyh.ttc')
        return str(fallback) if fallback.exists() else None

    @classmethod
    def _cpcl_render_text_bitmap(cls, text, max_width, font_size=28, max_lines=2):
        """Rasterize non-ASCII label text into a 1-bit PIL image (CJK glyphs)."""
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            return None
        font_path = cls._cpcl_font_path()
        if not font_path:
            return None
        lines = None
        while font_size >= 16 and not lines:
            font = ImageFont.truetype(font_path, font_size)
            lines = cls._cpcl_split_lines(text, font, max_width, max_lines)
            if not lines:
                font_size -= 2
        if not lines:
            return None
        boxes = [font.getbbox(line) for line in lines]
        line_height = max(1, max(box[3] - box[1] for box in boxes))
        spacing = 3 if len(lines) > 1 else 0
        height = line_height * len(lines) + spacing * (len(lines) - 1)
        width = max(1, max(box[2] - box[0] for box in boxes))
        image = Image.new('1', (width + 4, height + 4), 1)
        draw = ImageDraw.Draw(image)
        for index, line in enumerate(lines):
            box = boxes[index]
            draw.text((2 - box[0], 2 + index * (line_height + spacing) - box[1]),
                      line, font=font, fill=0)
        return image

    @staticmethod
    def _cpcl_split_lines(text, font, max_width, max_lines):
        """Greedy char-level wrap of ``text`` within ``max_width`` dots."""
        lines = []
        current = ''
        for char in text:
            candidate = current + char
            if current and font.getlength(candidate) > max_width:
                lines.append(current)
                current = char
            else:
                current = candidate
        if current:
            lines.append(current)
        return lines if len(lines) <= max_lines else None

    @staticmethod
    def _cpcl_image_base64_png(image):
        import base64
        import io
        buffer = io.BytesIO()
        image.save(buffer, format='PNG')
        return 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')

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
        return self._execute_print_label(
            barcode_val=barcode_val,
            values=values,
            unit=unit,
            package=package,
            lot=lot,
            approval_log=approval_log,
            qty=qty,
            copies=copies,
            allow_reprint=False,
        )

    def _execute_print_label(
        self,
        barcode_val,
        values=None,
        unit=False,
        package=False,
        lot=False,
        move_line=False,
        product=False,
        approval_log=False,
        copies=1,
        qty=False,
        print_qty=0.0,
        reprint_note=False,
        allow_reprint=False,
    ):
        """Shared print engine behind action_print_label and the PDA workshop RPCs.

        ``allow_reprint`` lets the print-only PDA workshop flows bypass the
        anti-reprint block (they never modify stock, only log); ``move_line`` /
        ``product`` / ``print_qty`` / ``reprint_note`` enrich the audit log for
        those flows.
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
        if copies_int > MAX_PDA_COPIES:
            raise UserError(_('Copies must be between 1 and %s.', MAX_PDA_COPIES))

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

        if prior_count > 0 and self.enforce_unique_print and not allow_reprint:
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
        cpcl_json_commands = False
        if self.engine in RAW_ENGINES:
            # Multi-copy PDA jobs repeat the whole command body: CPCL bodies
            # end with a single-label PRINT command and TSPL with PRINT n.
            zpl_output = self.render_raw_command(
                values=render_values,
                unit=unit,
                package=package,
                lot=lot,
                barcode_val=clean_barcode,
                copies=copies_int,
            )
            if self.engine == 'cpcl':
                cpcl_json_commands = self._translate_cpcl_body_to_json(zpl_output)

        resolved_product = (
            product
            or (unit.product_id if unit else False)
            or (package.product_id if package else False)
            or (lot.product_id if lot else False)
            or (move_line.product_id if move_line else False)
        )
        label_qty = self._resolve_label_qty(qty, unit=unit, package=package)

        now = fields.Datetime.now()
        log_vals = {
            'template_id': self.id,
            'barcode_val': clean_barcode,
            'unit_id': unit.id if unit else False,
            'package_id': package.id if package else False,
            'lot_id': lot.id if lot else False,
            'move_line_id': move_line.id if move_line else False,
            'product_id': resolved_product.id if resolved_product else False,
            'print_seq': prior_count + 1,
            'is_reprint': prior_count > 0,
            'qty': label_qty,
            'print_qty': float(print_qty or 0.0),
            'copies': copies_int,
            'state': 'printed',
            'requested_by': self.env.user.id,
            'requested_at': now,
            'printed_by': self.env.user.id,
            'printed_at': now,
            'zpl_output': zpl_output,
            'company_id': self.company_id.id,
        }
        if reprint_note:
            log_vals['reprint_note'] = reprint_note
        log = PrintLog.create(log_vals)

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
            'print_qty': float(print_qty or 0.0),
            'zpl_output': zpl_output,
            'raw_command': zpl_output,
            'cpcl_json_commands': cpcl_json_commands,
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
    # PDA Bluetooth print RPC (low-level entry point)
    # ------------------------------------------------------------------

    def _pda_print_label_internal(
        self,
        scene,
        barcode_val,
        values=None,
        unit_id=False,
        package_id=False,
        lot_id=False,
        product_id=False,
        partner_id=False,
        move_line_id=False,
        engine=False,
        copies=1,
        qty=None,
        reprint_note=False,
        allow_reprint=False,
        fallback_scenes=(),
    ):
        """Resolve a template (with optional scene fallbacks) and execute a print job."""
        unit = self.env['mes.unit'].browse(unit_id) if unit_id else False
        package = self.env['mes.package'].browse(package_id) if package_id else False
        lot = self.env['stock.lot'].browse(lot_id) if lot_id else False
        move_line = self.env['stock.move.line'].browse(move_line_id) if move_line_id else False
        product = (
            self.env['product.product'].browse(product_id) if product_id
            else (
                unit.product_id if unit
                else (
                    package.product_id if package
                    else (
                        lot.product_id if lot
                        else (move_line.product_id if move_line else False)
                    )
                )
            )
        )
        partner = self.env['res.partner'].browse(partner_id) if partner_id else False

        tmpl = self.browse()
        for candidate_scene in (scene, *fallback_scenes):
            tmpl = self.find_matching_template(
                scene=candidate_scene,
                partner=partner,
                product=product,
                engine=engine,
            )
            if tmpl:
                break
        if not tmpl:
            raise UserError(_(
                'No active label template found for scene %(scene)s (engine: %(engine)s).',
                scene=scene,
                engine=engine or 'any',
            ))

        merged_values = dict(values or {})
        has_qty = qty is not None and qty is not False and qty != ''
        if has_qty:
            qty_str = _format_label_qty(qty)
            merged_values.setdefault('qty', qty_str)
            merged_values.setdefault('print_qty', qty_str)
        merged_values.setdefault('copies', str(int(copies or 1)))

        return tmpl._execute_print_label(
            barcode_val=barcode_val,
            values=merged_values,
            unit=unit,
            package=package,
            lot=lot,
            move_line=move_line,
            product=product,
            copies=copies,
            qty=qty if has_qty else False,
            print_qty=float(qty) if has_qty else 0.0,
            reprint_note=reprint_note,
            allow_reprint=allow_reprint,
        )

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
        copies=1,
        qty=None,
        move_line_id=False,
    ):
        """PDA RPC entry point: resolve template and return raw ZPL/CPCL/TSPL command payload for Bluetooth printing."""
        return self._pda_print_label_internal(
            scene=scene,
            barcode_val=barcode_val,
            values=values,
            unit_id=unit_id,
            package_id=package_id,
            lot_id=lot_id,
            product_id=product_id,
            partner_id=partner_id,
            move_line_id=move_line_id,
            engine=engine,
            copies=copies,
            qty=qty,
            allow_reprint=False,
        )

    # ------------------------------------------------------------------
    # PDA Workshop Label Printing (Finished Goods Receipt & Raw Material)
    # ------------------------------------------------------------------

    def _get_pda_workshop_context(self, picking_type_id=False):
        user = self.env.user
        company = self.env.company
        bound_types = user.mes_workshop_picking_type_ids.filtered(
            lambda pt: pt.active and (not pt.company_id or pt.company_id == company)
        ).sorted(key=lambda pt: (pt.sequence, pt.id))

        requested_id = int(picking_type_id) if picking_type_id else 0
        if bound_types:
            scope_mode = 'single' if len(bound_types) == 1 else 'multi'
            allowed_types = bound_types
            selected_type = (
                allowed_types.filtered(lambda pt: pt.id == requested_id)[:1]
                if requested_id
                else self.env['stock.picking.type']
            )
            if not selected_type:
                selected_type = allowed_types[:1]
        else:
            scope_mode = 'all'
            allowed_types = self.env['stock.picking.type'].search(
                [
                    ('company_id', 'in', [company.id, False]),
                    ('code', 'in', ('mrp_operation', 'internal', 'incoming')),
                ],
                order='sequence, id',
            )
            selected_type = (
                allowed_types.filtered(lambda pt: pt.id == requested_id)[:1]
                if requested_id
                else self.env['stock.picking.type']
            )

        ctx = {
            'user_id': user.id,
            'user_name': user.name or '',
            'scope_mode': scope_mode,
            'selected_picking_type_id': selected_type.id if selected_type else 0,
            'selected_picking_type_name': selected_type.display_name if selected_type else '',
            'picking_types': [
                {
                    'id': pt.id,
                    'name': pt.name or '',
                    'display_name': pt.display_name or pt.name or '',
                    'code': pt.code or '',
                    'warehouse_name': pt.warehouse_id.name or '',
                }
                for pt in allowed_types
            ],
        }
        return ctx, selected_type, bound_types

    def _get_workshop_location_ids(self, picking_type):
        if not picking_type:
            return []
        locs = self.env['stock.location']
        if picking_type.code == 'mrp_operation':
            if picking_type.default_location_src_id and picking_type.default_location_src_id.usage == 'internal':
                locs |= picking_type.default_location_src_id
            elif picking_type.warehouse_id.pbm_loc_id and picking_type.warehouse_id.pbm_loc_id.usage == 'internal':
                locs |= picking_type.warehouse_id.pbm_loc_id
        else:
            if picking_type.default_location_dest_id and picking_type.default_location_dest_id.usage == 'internal':
                locs |= picking_type.default_location_dest_id
            elif picking_type.default_location_src_id and picking_type.default_location_src_id.usage == 'internal':
                locs |= picking_type.default_location_src_id
        if not locs and picking_type.warehouse_id.lot_stock_id:
            locs |= picking_type.warehouse_id.lot_stock_id
        return locs.ids

    def _move_line_matches_picking_types(self, line, picking_types):
        pt_ids = set(picking_types.ids)
        candidates = [
            line.picking_id.picking_type_id.id,
            line.move_id.picking_type_id.id,
            line.move_id.production_id.picking_type_id.id,
            line.move_id.production_id.bom_id.picking_type_id.id,
        ]
        for orig_mo in line.move_id.move_orig_ids.production_id:
            candidates.append(orig_mo.picking_type_id.id)
            candidates.append(orig_mo.bom_id.picking_type_id.id)
        return any(cid in pt_ids for cid in candidates if cid)

    def _build_fg_receipt_domain(self, selected_type, search='', include_printed=False):
        domain = (
            Domain('company_id', '=', self.env.company.id)
            & Domain('state', '=', 'done')
            & Domain('quantity', '>', 0)
            & Domain('location_dest_id.usage', '=', 'internal')
            & Domain('move_id.raw_material_production_id', '=', False)
        )
        if selected_type:
            pt_id = selected_type.id
            domain &= (
                Domain('picking_id.picking_type_id', '=', pt_id)
                | Domain('move_id.picking_type_id', '=', pt_id)
                | Domain('move_id.production_id.picking_type_id', '=', pt_id)
                | Domain('move_id.production_id.bom_id.picking_type_id', '=', pt_id)
                | Domain('move_id.move_orig_ids.production_id.picking_type_id', '=', pt_id)
                | Domain('move_id.move_orig_ids.production_id.bom_id.picking_type_id', '=', pt_id)
            )
        else:
            domain &= (
                Domain('move_id.production_id', '!=', False)
                | Domain('move_id.move_orig_ids.production_id', '!=', False)
                | Domain('picking_id.picking_type_id.code', '=', 'incoming')
            )

        clean_search = (search or '').strip()
        if not include_printed and not clean_search:
            domain &= Domain('mes_label_print_count', '=', 0)
        if clean_search:
            domain &= (
                Domain('reference', 'ilike', clean_search)
                | Domain('picking_id.name', 'ilike', clean_search)
                | Domain('move_id.production_id.name', 'ilike', clean_search)
                | Domain('product_id.name', 'ilike', clean_search)
                | Domain('product_id.default_code', 'ilike', clean_search)
                | Domain('product_id.barcode', 'ilike', clean_search)
                | Domain('lot_id.name', 'ilike', clean_search)
                | Domain('lot_name', 'ilike', clean_search)
            )
        return domain

    @api.model
    def action_pda_get_fg_receipt_lines(self, picking_type_id=False, search='', include_printed=False, limit=50):
        """Return finished goods / production receipt stock.move.line records for PDA label printing."""
        workshop_ctx, selected_type, _bound = self._get_pda_workshop_context(picking_type_id)
        safe_limit = min(max(int(limit or 50), 1), 200)
        domain = self._build_fg_receipt_domain(
            selected_type=selected_type,
            search=search,
            include_printed=bool(include_printed),
        )
        lines = self.env['stock.move.line'].search(domain, order='date desc, id desc', limit=safe_limit)
        items = []
        for line in lines:
            mo = line.move_id.production_id or line.move_id.move_orig_ids.production_id[:1]
            picking = line.picking_id
            doc_name = picking.name if picking else (mo.name if mo else (line.reference or ''))
            pt = (
                (mo.picking_type_id if mo else False)
                or (picking.picking_type_id if picking else False)
                or line.picking_type_id
            )
            lot_name = line.lot_id.name if line.lot_id else (line.lot_name or '')
            barcode_val = (
                lot_name
                or line.product_id.barcode
                or line.product_id.default_code
                or doc_name
            )
            items.append({
                'move_line_id': line.id,
                'doc_name': doc_name,
                'mo_name': mo.name if mo else '',
                'picking_name': picking.name if picking else '',
                'picking_type_id': pt.id if pt else 0,
                'picking_type_name': pt.display_name if pt else '',
                'product_id': line.product_id.id,
                'product_name': line.product_id.name or '',
                'product_code': line.product_id.default_code or '',
                'product_barcode': line.product_id.barcode or '',
                'lot_id': line.lot_id.id if line.lot_id else 0,
                'lot_name': lot_name,
                'barcode_val': barcode_val,
                'quantity': line.quantity,
                'qty_display': _format_label_qty(line.quantity),
                'uom_name': line.product_uom_id.name or line.product_id.uom_id.name or '',
                'date': fields.Datetime.to_string(line.date) if line.date else '',
                'print_count': line.mes_label_print_count,
            })
        return {
            'workshop': workshop_ctx,
            'lines': items,
        }

    @api.model
    def action_pda_print_fg_receipt_label(self, move_line_id, copies=1, engine=False):
        """Print Bluetooth label for a finished goods receipt move line without modifying inventory."""
        line = self.env['stock.move.line'].browse(int(move_line_id or 0))
        if not line.exists():
            raise UserError(_('Stock move line not found.'))
        if line.company_id and line.company_id != self.env.company:
            raise AccessError(_('You cannot print labels for another company.'))
        line.check_access('read')

        _workshop_ctx, _selected, bound_types = self._get_pda_workshop_context()
        if bound_types and not self._move_line_matches_picking_types(line, bound_types):
            raise AccessError(_('This receipt line does not belong to your assigned workshop.'))

        copies = int(copies or 1)
        if copies < 1 or copies > MAX_PDA_COPIES:
            raise UserError(_('Copies must be between 1 and %s.', MAX_PDA_COPIES))

        mo = line.move_id.production_id or line.move_id.move_orig_ids.production_id[:1]
        picking = line.picking_id
        doc_name = picking.name if picking else (mo.name if mo else (line.reference or ''))
        pt = (
            (mo.picking_type_id if mo else False)
            or (picking.picking_type_id if picking else False)
            or line.picking_type_id
        )
        lot_name = line.lot_id.name if line.lot_id else (line.lot_name or '')
        barcode_val = (
            lot_name
            or line.product_id.barcode
            or line.product_id.default_code
            or doc_name
        )
        qty_str = _format_label_qty(line.quantity)
        values = {
            'product_code': line.product_id.default_code or '',
            'product_name': line.product_id.name or '',
            'product_barcode': line.product_id.barcode or '',
            'lot_name': lot_name,
            'mo_name': mo.name if mo else '',
            'picking_name': picking.name if picking else '',
            'doc_name': doc_name,
            'workshop_name': pt.display_name if pt else '',
            'uom_name': line.product_uom_id.name or line.product_id.uom_id.name or '',
            'qty': qty_str,
            'print_qty': qty_str,
            'copies': str(copies),
        }
        result = self._pda_print_label_internal(
            scene='lot',
            barcode_val=barcode_val,
            values=values,
            lot_id=line.lot_id.id if line.lot_id else False,
            product_id=line.product_id.id,
            move_line_id=line.id,
            engine=engine,
            copies=copies,
            qty=line.quantity,
            allow_reprint=True,
        )

        # Shopfloor operators may only have read access on done stock.move.line records;
        # use minimal sudo strictly to increment the print counter without touching stock.
        new_count = line.mes_label_print_count + 1
        line.sudo().write({'mes_label_print_count': new_count})

        result.update({
            'move_line_id': line.id,
            'print_count': new_count,
            'doc_name': doc_name,
            'product_name': line.product_id.name or '',
            'lot_name': lot_name,
        })
        return result

    def _build_raw_issue_domain(self, selected_type, workshop_loc_ids, search=''):
        domain = (
            Domain('company_id', '=', self.env.company.id)
            & Domain('state', '=', 'done')
            & Domain('quantity', '>', 0)
            & Domain('move_id.production_id', '=', False)
            & (
                Domain('picking_id.picking_type_id.code', '=', 'internal')
                | Domain('move_id.raw_material_production_id', '!=', False)
            )
        )
        if selected_type:
            pt_id = selected_type.id
            scope_dom = (
                Domain('picking_id.picking_type_id', '=', pt_id)
                | Domain('move_id.raw_material_production_id.picking_type_id', '=', pt_id)
                | Domain('move_id.raw_material_production_id.bom_id.picking_type_id', '=', pt_id)
            )
            if workshop_loc_ids:
                scope_dom |= Domain('location_dest_id', 'child_of', workshop_loc_ids)
            domain &= scope_dom

        clean_search = (search or '').strip()
        if clean_search:
            domain &= (
                Domain('reference', 'ilike', clean_search)
                | Domain('picking_id.name', 'ilike', clean_search)
                | Domain('move_id.raw_material_production_id.name', 'ilike', clean_search)
                | Domain('product_id.name', 'ilike', clean_search)
                | Domain('product_id.default_code', 'ilike', clean_search)
                | Domain('product_id.barcode', 'ilike', clean_search)
                | Domain('lot_id.name', 'ilike', clean_search)
                | Domain('lot_name', 'ilike', clean_search)
            )
        return domain

    def _get_workshop_lot_qty_map(self, workshop_loc_ids, lot_ids):
        if not lot_ids:
            return {}
        quant_domain = [
            ('company_id', '=', self.env.company.id),
            ('lot_id', 'in', list(lot_ids)),
            ('quantity', '>', 0),
        ]
        if workshop_loc_ids:
            quant_domain.append(('location_id', 'child_of', workshop_loc_ids))
        else:
            quant_domain.append(('location_id.usage', '=', 'internal'))
        groups = self.env['stock.quant']._read_group(
            quant_domain,
            groupby=['lot_id'],
            aggregates=['quantity:sum'],
        )
        return {lot.id: qty for lot, qty in groups if lot}

    @api.model
    def action_pda_get_raw_material_issues(self, picking_type_id=False, search='', limit=50):
        """Return recent raw material issue lines scoped to the selected workshop."""
        workshop_ctx, selected_type, _bound = self._get_pda_workshop_context(picking_type_id)
        safe_limit = min(max(int(limit or 50), 1), 200)
        workshop_loc_ids = self._get_workshop_location_ids(selected_type)
        domain = self._build_raw_issue_domain(selected_type, workshop_loc_ids, search=search)
        lines = self.env['stock.move.line'].search(domain, order='date desc, id desc', limit=safe_limit)

        lot_ids = [line.lot_id.id for line in lines if line.lot_id]
        qty_map = self._get_workshop_lot_qty_map(workshop_loc_ids, lot_ids)

        items = []
        for line in lines:
            raw_mo = line.move_id.raw_material_production_id
            picking = line.picking_id
            doc_name = picking.name if picking else (raw_mo.name if raw_mo else (line.reference or ''))
            lot_name = line.lot_id.name if line.lot_id else (line.lot_name or '')
            workshop_qty = qty_map.get(line.lot_id.id, 0.0) if line.lot_id else 0.0
            items.append({
                'move_line_id': line.id,
                'doc_name': doc_name,
                'product_id': line.product_id.id,
                'product_name': line.product_id.name or '',
                'product_code': line.product_id.default_code or '',
                'product_barcode': line.product_id.barcode or '',
                'lot_id': line.lot_id.id if line.lot_id else 0,
                'lot_name': lot_name,
                'barcode_val': lot_name or line.product_id.barcode or line.product_id.default_code or doc_name,
                'issued_qty': line.quantity,
                'issued_qty_display': _format_label_qty(line.quantity),
                'workshop_qty': workshop_qty,
                'workshop_qty_display': _format_label_qty(workshop_qty),
                'uom_name': line.product_uom_id.name or line.product_id.uom_id.name or '',
                'location_dest_name': line.location_dest_id.display_name or '',
                'date': fields.Datetime.to_string(line.date) if line.date else '',
                'print_count': line.mes_label_print_count,
            })
        return {
            'workshop': workshop_ctx,
            'lines': items,
        }

    @api.model
    def action_pda_search_raw_material_lots(self, picking_type_id=False, search='', product_id=False, limit=50):
        """Search raw material lots ranked by: workshop stock > recent workshop issues > other history."""
        workshop_ctx, selected_type, _bound = self._get_pda_workshop_context(picking_type_id)
        safe_limit = min(max(int(limit or 50), 1), 200)
        workshop_loc_ids = self._get_workshop_location_ids(selected_type)
        clean_search = (search or '').strip()
        target_product_id = int(product_id) if product_id else 0

        lot_domain = Domain('company_id', '=', self.env.company.id)
        if target_product_id:
            lot_domain &= Domain('product_id', '=', target_product_id)
        if clean_search:
            lot_domain &= (
                Domain('name', 'ilike', clean_search)
                | Domain('product_id.name', 'ilike', clean_search)
                | Domain('product_id.default_code', 'ilike', clean_search)
                | Domain('product_id.barcode', 'ilike', clean_search)
            )

        candidate_lots = self.env['stock.lot'].search(lot_domain, order='id desc', limit=200)
        if not candidate_lots:
            return {
                'workshop': workshop_ctx,
                'products': [],
                'lots': [],
            }

        lot_ids = candidate_lots.ids
        qty_map = self._get_workshop_lot_qty_map(workshop_loc_ids, lot_ids)

        issue_domain = (
            self._build_raw_issue_domain(selected_type, workshop_loc_ids, search='')
            & Domain('lot_id', 'in', lot_ids)
        )
        issue_lines = self.env['stock.move.line'].search(issue_domain, order='date desc, id desc', limit=400)
        recent_issue_by_lot = {}
        for line in issue_lines:
            if line.lot_id and line.lot_id.id not in recent_issue_by_lot:
                recent_issue_by_lot[line.lot_id.id] = line

        # Also check general internal issues if no workshop-specific issue found for a lot
        missing_lot_ids = [lid for lid in lot_ids if lid not in recent_issue_by_lot]
        general_issue_by_lot = {}
        if missing_lot_ids and selected_type:
            gen_domain = (
                self._build_raw_issue_domain(self.env['stock.picking.type'], [], search='')
                & Domain('lot_id', 'in', missing_lot_ids)
            )
            gen_lines = self.env['stock.move.line'].search(gen_domain, order='date desc, id desc', limit=200)
            for line in gen_lines:
                if line.lot_id and line.lot_id.id not in general_issue_by_lot:
                    general_issue_by_lot[line.lot_id.id] = line

        ranked_rows = []
        products_map = {}
        for lot in candidate_lots:
            prod = lot.product_id
            if prod.id not in products_map:
                products_map[prod.id] = {
                    'id': prod.id,
                    'name': prod.name or '',
                    'code': prod.default_code or '',
                }
            workshop_qty = qty_map.get(lot.id, 0.0)
            issue_line = recent_issue_by_lot.get(lot.id) or general_issue_by_lot.get(lot.id)
            if workshop_qty > 0:
                tier = 1
                tier_label = 'workshop_stock'
            elif lot.id in recent_issue_by_lot:
                tier = 2
                tier_label = 'recent_issue'
            else:
                tier = 3
                tier_label = 'history'

            issue_dt = issue_line.date if issue_line else False
            issue_ts = issue_dt.timestamp() if issue_dt else 0.0
            issue_doc = ''
            if issue_line:
                raw_mo = issue_line.move_id.raw_material_production_id
                issue_doc = (
                    issue_line.picking_id.name if issue_line.picking_id
                    else (raw_mo.name if raw_mo else (issue_line.reference or ''))
                )
            issued_qty = issue_line.quantity if issue_line else 0.0
            default_qty = workshop_qty if workshop_qty > 0 else (issued_qty if issued_qty > 0 else 1.0)

            ranked_rows.append((
                (tier, -workshop_qty, -issue_ts, -lot.id),
                {
                    'lot_id': lot.id,
                    'lot_name': lot.name or '',
                    'product_id': prod.id,
                    'product_name': prod.name or '',
                    'product_code': prod.default_code or '',
                    'product_barcode': prod.barcode or '',
                    'uom_name': prod.uom_id.name or '',
                    'tier': tier,
                    'tier_label': tier_label,
                    'workshop_qty': workshop_qty,
                    'workshop_qty_display': _format_label_qty(workshop_qty),
                    'issued_qty': issued_qty,
                    'issued_qty_display': _format_label_qty(issued_qty),
                    'default_print_qty': default_qty,
                    'default_print_qty_display': _format_label_qty(default_qty),
                    'last_issue_doc': issue_doc,
                    'last_issue_date': fields.Datetime.to_string(issue_dt) if issue_dt else '',
                    'move_line_id': issue_line.id if issue_line else 0,
                },
            ))

        ranked_rows.sort(key=lambda pair: pair[0])
        sorted_lots = [row for _sort_key, row in ranked_rows[:safe_limit]]
        products_list = sorted(products_map.values(), key=lambda p: (p['code'], p['name'], p['id']))
        return {
            'workshop': workshop_ctx,
            'products': products_list[:30],
            'lots': sorted_lots,
        }

    @api.model
    def action_pda_reprint_raw_material_label(
        self,
        product_id,
        lot_id=False,
        barcode_val='',
        print_qty=0.0,
        copies=1,
        move_line_id=False,
        engine=False,
    ):
        """Reprint a raw material label with custom print_qty without modifying any stock move or inventory."""
        product = self.env['product.product'].browse(int(product_id or 0))
        if not product.exists():
            raise UserError(_('Product not found.'))
        qty_val = float(print_qty or 0.0)
        if qty_val <= 0:
            raise UserError(_('Label quantity must be greater than zero.'))
        copies = int(copies or 1)
        if copies < 1 or copies > MAX_PDA_COPIES:
            raise UserError(_('Copies must be between 1 and %s.', MAX_PDA_COPIES))

        lot = self.env['stock.lot'].browse(int(lot_id)) if lot_id else self.env['stock.lot']
        if lot and not lot.exists():
            raise UserError(_('Lot not found.'))
        move_line = self.env['stock.move.line'].browse(int(move_line_id)) if move_line_id else self.env['stock.move.line']
        if move_line and move_line.exists():
            if move_line.company_id and move_line.company_id != self.env.company:
                raise AccessError(_('You cannot reference a stock move line from another company.'))
            move_line.check_access('read')
        else:
            move_line = self.env['stock.move.line']

        lot_name = lot.name if lot else (move_line.lot_name if move_line else '')
        doc_name = ''
        if move_line:
            raw_mo = move_line.move_id.raw_material_production_id
            doc_name = (
                move_line.picking_id.name if move_line.picking_id
                else (raw_mo.name if raw_mo else (move_line.reference or ''))
            )
        clean_barcode = (barcode_val or '').strip() or lot_name or product.barcode or product.default_code or doc_name
        qty_str = _format_label_qty(qty_val)
        values = {
            'product_code': product.default_code or '',
            'product_name': product.name or '',
            'product_barcode': product.barcode or '',
            'lot_name': lot_name,
            'picking_name': move_line.picking_id.name if move_line and move_line.picking_id else '',
            'doc_name': doc_name,
            'uom_name': product.uom_id.name or '',
            'qty': qty_str,
            'print_qty': qty_str,
            'copies': str(copies),
        }
        result = self._pda_print_label_internal(
            scene='reel',
            fallback_scenes=('lot',),
            barcode_val=clean_barcode,
            values=values,
            lot_id=lot.id if lot else False,
            product_id=product.id,
            move_line_id=move_line.id if move_line else False,
            engine=engine,
            copies=copies,
            qty=qty_val,
            reprint_note=_('PDA raw material reprint (label qty: %s)', qty_str),
            allow_reprint=True,
        )
        result.update({
            'product_name': product.name or '',
            'lot_name': lot_name,
            'print_qty': qty_val,
            'print_qty_display': qty_str,
        })
        return result
