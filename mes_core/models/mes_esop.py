# Part of Odoo. See LICENSE file for full copyright and licensing details.

import re
from urllib.parse import urlparse

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import html2plaintext


_ESOP_LOCKED_CONTENT_FIELDS = frozenset({
    'product_tmpl_id',
    'product_id',
    'operation_template_id',
    'doc_type',
    'file_data',
    'file_name',
    'instruction_html',
    'external_url',
    'step_ids',
})

_KEY_PARAM_SEPARATORS = ('|', ';', '；', '\n')
_KEY_PARAM_VALUE_SEPARATORS = (':', '：')


def parse_key_params(raw):
    """Parse '炉温:245±5℃ | 链速:85cm/min' into [{label, value}] card data."""
    result = []
    for chunk in re.split('|'.join(map(re.escape, _KEY_PARAM_SEPARATORS)), raw or ''):
        chunk = chunk.strip()
        if not chunk:
            continue
        label, value = chunk, ''
        for sep in _KEY_PARAM_VALUE_SEPARATORS:
            if sep in chunk:
                label, _, value = chunk.partition(sep)
                label = label.strip()
                value = value.strip()
                break
        result.append({'label': label, 'value': value})
    return result


class MesEsop(models.Model):
    _name = 'mes.esop'
    _description = 'MES Product x Operation ESOP'
    _inherit = ['mail.thread']
    _order = 'product_tmpl_id, operation_template_id, version desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='ESOP Title', required=True, tracking=True)
    code = fields.Char(string='ESOP Code', index=True, tracking=True)
    version = fields.Char(string='Version', default='1.0', required=True, tracking=True)
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('active', 'Active'),
            ('obsolete', 'Obsolete'),
        ],
        string='Status',
        default='draft',
        required=True,
        tracking=True,
        index=True,
    )
    product_tmpl_id = fields.Many2one(
        'product.template',
        string='Product Template',
        required=True,
        index=True,
        check_company=True,
        tracking=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product Variant',
        domain="[('product_tmpl_id', '=', product_tmpl_id)]",
        index=True,
        check_company=True,
        tracking=True,
        help='Optional specific variant. When set, takes priority over template-level ESOP; leave empty to apply to all variants.',
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_tmpl_id.material_specification',
        readonly=True,
    )
    operation_template_id = fields.Many2one(
        'mes.operation.template',
        string='Operation Template',
        required=True,
        index=True,
        check_company=True,
        tracking=True,
    )
    doc_type = fields.Selection(
        [
            ('steps', 'Structured Steps'),
            ('file', 'Document / PDF / Image'),
            ('html', 'Rich Text Instructions'),
            ('url', 'External Controlled URL'),
        ],
        string='Document Type',
        default='steps',
        required=True,
        tracking=True,
    )
    file_data = fields.Binary(string='Main SOP File', attachment=True)
    file_name = fields.Char(string='File Name')
    attachment_ids = fields.Many2many(
        'ir.attachment',
        'mes_esop_attachment_rel',
        'esop_id',
        'attachment_id',
        string='Additional Attachments',
    )
    instruction_html = fields.Html(string='Work Instructions & Parameters')
    external_url = fields.Char(string='External Document URL')
    step_ids = fields.One2many(
        'mes.esop.step',
        'esop_id',
        string='Structured Steps',
        copy=False,
    )
    step_count = fields.Integer(string='Steps', compute='_compute_step_count')
    is_pdf = fields.Boolean(string='Is PDF Document', compute='_compute_is_pdf')
    effective_date = fields.Datetime(string='Effective Date', readonly=True, copy=False)
    change_note = fields.Text(string='Version Change Notes')
    source_esop_id = fields.Many2one(
        'mes.esop',
        string='Source ESOP',
        readonly=True,
        copy=False,
        ondelete='set null',
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        required=True,
        index=True,
    )

    @api.depends('step_ids')
    def _compute_step_count(self):
        for rec in self:
            rec.step_count = len(rec.step_ids)

    @api.depends('file_data', 'file_name')
    def _compute_is_pdf(self):
        for rec in self:
            rec.is_pdf = bool(rec.file_data and (rec.file_name or '').lower().endswith('.pdf'))

    @api.onchange('product_tmpl_id', 'product_id', 'operation_template_id')
    def _onchange_auto_name(self):
        for rec in self:
            if rec.product_id and rec.product_id.product_tmpl_id != rec.product_tmpl_id:
                rec.product_id = False
            if not rec.name and rec.product_tmpl_id and rec.operation_template_id:
                prod_label = rec.product_id.display_name if rec.product_id else rec.product_tmpl_id.display_name
                rec.name = f'{prod_label} - {rec.operation_template_id.name}'

    @api.constrains('product_tmpl_id', 'product_id')
    def _check_product_variant_matches_template(self):
        for rec in self:
            if rec.product_id and rec.product_id.product_tmpl_id != rec.product_tmpl_id:
                raise ValidationError(_(
                    'Product variant %(variant)s does not belong to product template %(tmpl)s.',
                    variant=rec.product_id.display_name,
                    tmpl=rec.product_tmpl_id.display_name,
                ))

    @api.constrains('company_id', 'product_tmpl_id', 'product_id', 'operation_template_id', 'version')
    def _check_unique_dimension_version(self):
        for rec in self:
            domain = [
                ('id', '!=', rec.id),
                ('company_id', '=', rec.company_id.id),
                ('product_tmpl_id', '=', rec.product_tmpl_id.id),
                ('product_id', '=', rec.product_id.id if rec.product_id else False),
                ('operation_template_id', '=', rec.operation_template_id.id),
                ('version', '=', rec.version),
            ]
            if self.search_count(domain):
                raise ValidationError(_(
                    'An ESOP with version %(ver)s already exists for this product and operation in %(company)s.',
                    ver=rec.version,
                    company=rec.company_id.name,
                ))

    @api.constrains('external_url')
    def _check_external_url_scheme(self):
        for rec in self:
            if not rec.external_url:
                continue
            parsed = urlparse(rec.external_url.strip())
            if parsed.scheme not in ('http', 'https') or not parsed.netloc:
                raise ValidationError(_(
                    'External Document URL must be a valid http:// or https:// URL.'
                ))

    def write(self, vals):
        if not self.env.context.get('mes_skip_esop_lock') and (_ESOP_LOCKED_CONTENT_FIELDS & set(vals)):
            locked = self.filtered(lambda r: r.state in ('active', 'obsolete'))
            if locked:
                raise UserError(_(
                    'ESOP %(name)s (v%(ver)s) is %(state)s and its core content cannot be modified directly. '
                    'Please use "New Version" to create an editable draft revision.',
                    name=locked[0].name,
                    ver=locked[0].version,
                    state=locked[0].state,
                ))
        return super().write(vals)

    def copy(self, default=None):
        """Deep-copy structured steps onto the new (always draft) ESOP."""
        new_records = super().copy(default)
        for old_record, new_record in zip(self, new_records):
            if old_record.step_ids:
                step_commands = old_record.step_ids._to_step_copy_commands()
                new_record.with_context(mes_skip_esop_lock=True).write({
                    'step_ids': step_commands,
                })
        return new_records

    def _has_valid_content(self):
        self.ensure_one()
        has_html = bool(self.instruction_html and html2plaintext(self.instruction_html).strip())
        return bool(
            self.file_data
            or self.attachment_ids
            or has_html
            or (self.external_url and self.external_url.strip())
            or self.step_ids
        )

    def _get_next_version(self):
        self.ensure_one()
        existing = set(self.search([
            ('company_id', '=', self.company_id.id),
            ('product_tmpl_id', '=', self.product_tmpl_id.id),
            ('product_id', '=', self.product_id.id if self.product_id else False),
            ('operation_template_id', '=', self.operation_template_id.id),
        ]).mapped('version'))
        match = re.match(r'^(\d+)(?:\.(\d+))?$', (self.version or '').strip())
        if match:
            major = int(match.group(1))
            has_minor = match.group(2) is not None
            while True:
                major += 1
                candidate = f'{major}.0' if has_minor else str(major)
                if candidate not in existing:
                    return candidate
        idx = 2
        while True:
            candidate = f'{self.version or "1.0"}-v{idx}'
            if candidate not in existing:
                return candidate
            idx += 1

    def action_activate(self):
        now = fields.Datetime.now()
        for rec in self:
            if not rec._has_valid_content():
                raise UserError(_(
                    'ESOP %s must have at least one valid content (structured steps, SOP file, attachment, rich text instructions, or external URL) before activation.',
                    rec.name,
                ))
            old_active = self.search([
                ('id', '!=', rec.id),
                ('company_id', '=', rec.company_id.id),
                ('product_tmpl_id', '=', rec.product_tmpl_id.id),
                ('product_id', '=', rec.product_id.id if rec.product_id else False),
                ('operation_template_id', '=', rec.operation_template_id.id),
                ('state', '=', 'active'),
            ])
            if old_active:
                old_active.write({'state': 'obsolete'})
            rec.write({
                'state': 'active',
                'effective_date': now,
            })
        return True

    def action_set_obsolete(self):
        self.write({'state': 'obsolete'})
        return True

    def action_new_version(self):
        self.ensure_one()
        next_ver = self._get_next_version()
        new_esop = self.copy({
            'version': next_ver,
            'state': 'draft',
            'effective_date': False,
            'source_esop_id': self.id,
        })
        return {
            'type': 'ir.actions.act_window',
            'name': _('ESOP v%s', next_ver),
            'res_model': 'mes.esop',
            'res_id': new_esop.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def action_preview_board(self):
        """Open the dark industrial Station ESOP board on this record (any state)."""
        self.ensure_one()
        return {
            'type': 'ir.actions.client',
            'tag': 'mes_core_esop_board',
            'name': _('ESOP Board Preview'),
            'target': 'fullscreen',
            'params': {'esop_id': self.id},
        }

    # ------------------------------------------------------------------
    # ESOP resolution & shopfloor payloads
    # ------------------------------------------------------------------
    def _to_step_payloads(self):
        self.ensure_one()
        return [step._to_step_payload() for step in self.step_ids.sorted(key=lambda s: (s.sequence, s.id))]

    def _to_esop_payload(self, source, general_note=''):
        self.ensure_one()
        file_url = ''
        if self.file_data:
            file_url = f'/web/content/mes.esop/{self.id}/file_data'
            if self.file_name:
                file_url = f'{file_url}/{self.file_name}'
        steps = self._to_step_payloads()
        return {
            'esop_id': self.id,
            'name': self.name,
            'code': self.code or '',
            'version': self.version,
            'source': source,
            'doc_type': self.doc_type,
            'file_name': self.file_name or '',
            'file_url': file_url,
            'is_pdf': bool(self.is_pdf),
            'pdf_url': file_url if self.is_pdf else '',
            'has_file': bool(self.file_data),
            'instruction_html': self.instruction_html or '',
            'external_url': self.external_url or '',
            'general_note': general_note or '',
            'state': self.state,
            'product_name': (self.product_id or self.product_tmpl_id).display_name,
            'material_specification': self.material_specification or '',
            'effective_date': self.effective_date.strftime('%Y-%m-%d') if self.effective_date else '',
            'operation_name': self.operation_template_id.name or '',
            'operation_code': self.operation_template_id.code or '',
            'steps': steps,
            'step_count': len(steps),
            'has_steps': bool(steps),
        }

    @api.model
    def _empty_esop_payload(self, source, name='', code='', general_note='',
                            operation_name='', operation_code='', doc_type=''):
        return {
            'esop_id': False,
            'name': name,
            'code': code,
            'version': '',
            'source': source,
            'doc_type': doc_type,
            'file_name': '',
            'file_url': '',
            'is_pdf': False,
            'pdf_url': '',
            'has_file': False,
            'instruction_html': '',
            'external_url': '',
            'general_note': general_note,
            'state': '',
            'product_name': '',
            'material_specification': '',
            'effective_date': '',
            'operation_name': operation_name,
            'operation_code': operation_code,
            'steps': [],
            'step_count': 0,
            'has_steps': False,
        }

    @api.model
    def resolve_esop(self, product, operation_template=None, route_node=None, company=None):
        """Resolve effective ESOP with priority:
        1. Variant-specific active ESOP (product_variant_esop)
        2. Product-template active ESOP (product_template_esop)
        3. Operation template general work instructions (operation_general)
        4. None (none)
        """
        if not operation_template and route_node:
            operation_template = route_node.template_id
        general_note = (operation_template.note or '').strip() if operation_template else ''
        comp = company or self.env.company

        if product and operation_template:
            product_tmpl = product.product_tmpl_id if product._name == 'product.product' else product
            product_variant = product if product._name == 'product.product' else False

            if product_variant:
                variant_esop = self.search([
                    ('company_id', '=', comp.id),
                    ('product_id', '=', product_variant.id),
                    ('operation_template_id', '=', operation_template.id),
                    ('state', '=', 'active'),
                ], limit=1)
                if variant_esop:
                    return variant_esop._to_esop_payload('product_variant_esop', general_note=general_note)

            tmpl_esop = self.search([
                ('company_id', '=', comp.id),
                ('product_tmpl_id', '=', product_tmpl.id),
                ('product_id', '=', False),
                ('operation_template_id', '=', operation_template.id),
                ('state', '=', 'active'),
            ], limit=1)
            if tmpl_esop:
                return tmpl_esop._to_esop_payload('product_template_esop', general_note=general_note)

        if general_note:
            return self._empty_esop_payload(
                'operation_general',
                name=operation_template.name,
                code=operation_template.code or '',
                general_note=general_note,
                operation_name=operation_template.name,
                operation_code=operation_template.code or '',
                doc_type='html',
            )

        return self._empty_esop_payload('none')

    @api.model
    def get_workbench_esop(self, mo_id=False, node_id=False, product_id=False, operation_template_id=False):
        """RPC helper for shopfloor workbenches to fetch resolved ESOP payload."""
        product = self.env['product.product'].browse(int(product_id)).exists() if product_id else False
        company = self.env.company
        if mo_id:
            mo = self.env['mrp.production'].browse(int(mo_id)).exists()
            if mo:
                product = product or mo.product_id
                company = mo.company_id or company
        node = self.env['mes.route.node'].browse(int(node_id)).exists() if node_id else False
        op_tpl = (
            self.env['mes.operation.template'].browse(int(operation_template_id)).exists()
            if operation_template_id else False
        )
        return self.resolve_esop(product=product, operation_template=op_tpl, route_node=node, company=company)

    # ------------------------------------------------------------------
    # Station ESOP board (fullscreen shopfloor display)
    # ------------------------------------------------------------------
    @api.model
    def _get_station_current_node(self, workcenter, mo):
        """Best-effort current process node for a station: first route node
        listing this workcenter as a default (fallback: node using a template the station supports)."""
        route = mo.mes_route_id
        if not route:
            return self.env['mes.route.node']
        candidates = route.node_ids.filtered(
            lambda n: workcenter in n.workcenter_ids and n.node_type != 'repair'
        ).sorted(key=lambda n: (n.sequence, n.id))
        if not candidates:
            templates = workcenter.operation_template_ids
            candidates = route.node_ids.filtered(
                lambda n: n.template_id and n.template_id in templates
            ).sorted(key=lambda n: (n.sequence, n.id))
        return candidates[:1]

    @api.model
    def get_station_esop_board_data(self, workcenter_id=False):
        """Full payload for the Station ESOP board: station list, current MO,
        current process node and the auto-resolved ESOP (structured steps included)."""
        company_ids = self.env.companies.ids
        stations = self.env['mrp.workcenter'].search([
            ('wc_type', '=', 'station'),
            ('company_id', 'in', company_ids + [False]),
        ], order='sequence, id')
        station_rows = []
        for wc in stations:
            mo = wc.current_mo_id
            station_rows.append({
                'id': wc.id,
                'name': wc.name,
                'station_code': wc.station_code or '',
                'current_mo_name': mo.name or '',
                'product_name': mo.product_id.display_name if mo and mo.product_id else '',
            })
        selected = stations.filtered(lambda w: w.id == int(workcenter_id or 0)) if workcenter_id else stations[:0]
        if not selected:
            selected = stations[:1]

        station_payload = False
        mo_payload = False
        node_payload = False
        esop_payload = self._empty_esop_payload('none')
        if selected:
            wc = selected
            station_payload = {
                'id': wc.id,
                'name': wc.name,
                'station_code': wc.station_code or '',
            }
            mo = wc.current_mo_id
            if mo:
                mo_payload = {
                    'id': mo.id,
                    'name': mo.name or '',
                    'product_name': mo.product_id.display_name,
                    'material_specification': mo.product_id.material_specification or '',
                    'product_qty': mo.product_qty or 0.0,
                    'state': mo.state or '',
                }
            node = self._get_station_current_node(wc, mo) if mo else self.env['mes.route.node']
            if node:
                node_payload = {
                    'id': node.id,
                    'code': node.code or '',
                    'name': node.name or '',
                    'node_type': node.node_type or '',
                }
            op_tpl = (node.template_id if node and node.template_id else wc.operation_template_ids[:1])
            if op_tpl:
                esop_payload = self.resolve_esop(
                    product=mo.product_id if mo else False,
                    operation_template=op_tpl,
                    route_node=node,
                    company=wc.company_id or self.env.company,
                )
            else:
                esop_payload = self._empty_esop_payload('none')
        return {
            'stations': station_rows,
            'station': station_payload,
            'mo': mo_payload,
            'node': node_payload,
            'esop': esop_payload,
            'generated_at': fields.Datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        }

    @api.model
    def get_esop_preview_data(self, esop_id):
        """ESOP board payload for one specific record (any state) - form 'Preview Board' button."""
        esop = self.browse(int(esop_id)).exists()
        if not esop:
            raise UserError(_('ESOP record not found.'))
        payload = esop._to_esop_payload('preview')
        payload['station'] = False
        payload['mo'] = False
        payload['node'] = {
            'id': False,
            'code': esop.operation_template_id.code or '',
            'name': esop.operation_template_id.name or '',
            'node_type': '',
        }
        return payload


class MesEsopStep(models.Model):
    _name = 'mes.esop.step'
    _description = 'MES ESOP Structured Step'
    _order = 'sequence, id'

    esop_id = fields.Many2one(
        'mes.esop',
        string='ESOP',
        required=True,
        ondelete='cascade',
        index=True,
        readonly=True,
    )
    sequence = fields.Integer(
        string='Sequence',
        default=10,
        required=True,
        help='Execution order inside the ESOP. Drag the handle in the steps list to reorder.',
    )
    title = fields.Char(string='Step Title', required=True)
    instruction = fields.Text(string='Operation Instruction')
    image_1920 = fields.Image(
        string='Illustration',
        max_width=1920,
        max_height=1920,
        help='High-resolution step illustration shown on shopfloor terminals.',
    )
    key_params = fields.Char(
        string='Key Process Parameters',
        help='Separator-separated parameters, e.g. "炉温:245±5℃ | 链速:85cm/min". Rendered as badges on the board.',
    )
    caution_note = fields.Text(
        string='Quality Caution (Poka-yoke)',
        help='Displayed as a prominent red banner on shopfloor terminals for mistake-proofing.',
    )
    std_seconds = fields.Integer(string='Standard Time (Seconds)', default=0)
    is_critical = fields.Boolean(
        string='Critical Step',
        default=False,
        help='Critical quality control steps are highlighted on the board.',
    )
    esop_state = fields.Selection(
        related='esop_id.state',
        string='ESOP Status',
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        related='esop_id.company_id',
        store=True,
        index=True,
    )

    # ------------------------------------------------------------------
    # Controlled-document tamper protection
    # ------------------------------------------------------------------
    def _check_esop_unlocked(self):
        """Raise when the parent ESOP is effective/obsolete: steps are locked content."""
        if self.env.context.get('mes_skip_esop_lock'):
            return
        for step in self:
            esop = step.esop_id
            if esop and esop.id and esop.state != 'draft':
                raise UserError(_(
                    'ESOP step "%(step)s" belongs to ESOP %(name)s (v%(ver)s) which is %(state)s. '
                    'Structured steps are locked controlled content: use "New Version" on the ESOP '
                    'to create an editable draft revision.',
                    step=step.title,
                    name=esop.name,
                    ver=esop.version,
                    state=esop.state,
                ))

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.context.get('mes_skip_esop_lock'):
            for vals in vals_list:
                esop_id = vals.get('esop_id')
                if not esop_id or not isinstance(esop_id, int):
                    continue
                esop = self.env['mes.esop'].browse(esop_id).exists()
                if esop and esop.state != 'draft':
                    raise UserError(_(
                        'Cannot add steps to ESOP %(name)s (v%(ver)s) because it is %(state)s. '
                        'Structured steps are locked controlled content: use "New Version" on the ESOP '
                        'to create an editable draft revision.',
                        name=esop.name,
                        ver=esop.version,
                        state=esop.state,
                    ))
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.context.get('mes_skip_esop_lock'):
            target_esop = False
            if 'esop_id' in vals:
                target_esop = self.env['mes.esop'].browse(vals['esop_id'] or 0).exists()
            self._check_esop_unlocked()
            if target_esop:
                self.env['mes.esop.step']._raise_locked_esop_error(target_esop)
        return super().write(vals)

    def unlink(self):
        self._check_esop_unlocked()
        return super().unlink()

    @api.model
    def _raise_locked_esop_error(self, esop):
        raise UserError(_(
            'Cannot move steps to ESOP %(name)s (v%(ver)s) because it is %(state)s. '
            'Structured steps are locked controlled content: use "New Version" on the ESOP '
            'to create an editable draft revision.',
            name=esop.name,
            ver=esop.version,
            state=esop.state,
        ))

    # ------------------------------------------------------------------
    # Payloads & copy
    # ------------------------------------------------------------------
    def _to_step_payload(self):
        self.ensure_one()
        return {
            'id': self.id,
            'sequence': self.sequence,
            'title': self.title or '',
            'instruction': self.instruction or '',
            'image_url': f'/web/image/mes.esop.step/{self.id}/image_1920' if self.image_1920 else '',
            'key_params': self.key_params or '',
            'key_params_list': parse_key_params(self.key_params),
            'caution_note': self.caution_note or '',
            'std_seconds': self.std_seconds or 0,
            'is_critical': bool(self.is_critical),
        }

    def _to_step_copy_commands(self):
        self = self.sorted(key=lambda s: (s.sequence, s.id))
        return [(0, 0, {
            'sequence': step.sequence,
            'title': step.title,
            'instruction': step.instruction,
            'image_1920': step.image_1920,
            'key_params': step.key_params,
            'caution_note': step.caution_note,
            'std_seconds': step.std_seconds,
            'is_critical': step.is_critical,
        }) for step in self]
