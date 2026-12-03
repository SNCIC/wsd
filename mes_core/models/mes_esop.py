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
})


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
            ('file', 'Document / PDF / Image'),
            ('html', 'Rich Text Instructions'),
            ('url', 'External Controlled URL'),
        ],
        string='Document Type',
        default='file',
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

    def _has_valid_content(self):
        self.ensure_one()
        has_html = bool(self.instruction_html and html2plaintext(self.instruction_html).strip())
        return bool(
            self.file_data
            or self.attachment_ids
            or has_html
            or (self.external_url and self.external_url.strip())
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
                    'ESOP %s must have at least one valid content (SOP file, attachment, rich text instructions, or external URL) before activation.',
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

    def _to_esop_payload(self, source, general_note=''):
        self.ensure_one()
        file_url = ''
        if self.file_data:
            file_url = f'/web/content/mes.esop/{self.id}/file_data'
            if self.file_name:
                file_url = f'{file_url}/{self.file_name}'
        return {
            'esop_id': self.id,
            'name': self.name,
            'code': self.code or '',
            'version': self.version,
            'source': source,
            'doc_type': self.doc_type,
            'file_name': self.file_name or '',
            'file_url': file_url,
            'instruction_html': self.instruction_html or '',
            'external_url': self.external_url or '',
            'general_note': general_note or '',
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
            return {
                'esop_id': False,
                'name': operation_template.name,
                'code': operation_template.code or '',
                'version': '',
                'source': 'operation_general',
                'doc_type': 'html',
                'file_name': '',
                'file_url': '',
                'instruction_html': '',
                'external_url': '',
                'general_note': general_note,
            }

        return {
            'esop_id': False,
            'name': '',
            'code': '',
            'version': '',
            'source': 'none',
            'doc_type': '',
            'file_name': '',
            'file_url': '',
            'instruction_html': '',
            'external_url': '',
            'general_note': '',
        }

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
