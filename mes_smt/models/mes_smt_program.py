# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, fields, models
from odoo.exceptions import UserError


class MesSmtProgram(models.Model):
    _name = 'mes.smt.program'
    _description = 'MES SMT Feeder Table Program'
    _inherit = ['mail.thread']
    _order = 'code, version desc, id desc'
    _check_company_auto = True

    _code_version_company_uniq = models.Constraint(
        'unique (code, version, company_id)',
        'SMT program code and version must be unique per company.',
    )

    name = fields.Char(string='Program Name', required=True, tracking=True)
    code = fields.Char(string='Program Code', required=True, index=True, tracking=True)
    version = fields.Char(string='Version', default='1.0', required=True, tracking=True)
    product_id = fields.Many2one(
        'product.product',
        string='PCBA Product',
        required=True,
        index=True,
        check_company=True,
        tracking=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    bom_id = fields.Many2one(
        'mrp.bom',
        string='Bill of Materials',
        check_company=True,
    )
    mount_side = fields.Selection(
        [
            ('top', 'SMT TOP (A-Side)'),
            ('bot', 'SMT BOT (B-Side)'),
        ],
        string='Mount Side',
        default='top',
        required=True,
        tracking=True,
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Target SMT Line / Machine',
        check_company=True,
    )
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
    )
    slot_ids = fields.One2many(
        'mes.smt.slot',
        'program_id',
        string='Feeder Slots',
        copy=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )
    note = fields.Text(string='Notes')

    def action_open_slot_import(self):
        """Open the feeder-slot table import wizard on this program."""
        if len(self) != 1:
            raise UserError(_('Please select exactly one SMT program to import feeder slots.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Import Feeder Slots'),
            'res_model': 'mes.smt.slot.import.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_program_id': self.id},
        }

    def action_validate_against_bom(self):
        """Verify that every BOM reel component for this mount_side is covered by a slot."""
        self.ensure_one()
        bom = self.bom_id
        if not bom:
            bom = self.env['mrp.bom'].search([
                '|',
                ('product_id', '=', self.product_id.id),
                '&', ('product_id', '=', False), ('product_tmpl_id', '=', self.product_id.product_tmpl_id.id),
                ('company_id', 'in', [self.company_id.id, False]),
            ], limit=1)
        if not bom:
            raise UserError(_('No Bill of Materials found for product %s.', self.product_id.display_name))
        side_lines = bom.bom_line_ids.filtered(
            lambda l: l.mount_side == self.mount_side and l.feed_mode == 'reel'
        )
        required_products = side_lines.mapped('product_id')
        covered_products = self.slot_ids.mapped('product_id') | self.slot_ids.mapped('substitute_product_ids')
        missing = required_products - covered_products
        if missing:
            raise UserError(_(
                'SMT program %(prog)s (%(side)s) is missing BOM components: %(missing)s.',
                prog=self.code,
                side=self.mount_side.upper(),
                missing=', '.join(missing.mapped('display_name')),
            ))
        return True

    def action_activate(self):
        for program in self:
            if not program.slot_ids:
                raise UserError(_('SMT program %s must have at least one feeder slot before activation.', program.code))
        self.write({'state': 'active'})

    def action_set_obsolete(self):
        self.write({'state': 'obsolete'})

    def action_set_draft(self):
        self.write({'state': 'draft'})


class MesSmtSlot(models.Model):
    _name = 'mes.smt.slot'
    _description = 'MES SMT Feeder Slot'
    _order = 'sequence, slot_no, id'

    _program_slot_uniq = models.Constraint(
        'unique (program_id, slot_no)',
        'Feeder slot number must be unique within an SMT program.',
    )

    program_id = fields.Many2one(
        'mes.smt.program',
        string='SMT Program',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Sequence', default=10)
    slot_no = fields.Char(string='Slot No.', required=True, index=True)
    feeder_type = fields.Char(string='Feeder Type', help='e.g. 8mm, 12mm, Tray')
    product_id = fields.Many2one(
        'product.product',
        string='Primary Component',
        required=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    substitute_product_ids = fields.Many2many(
        'product.product',
        'mes_smt_slot_substitute_rel',
        'slot_id',
        'product_id',
        string='Approved Substitutes',
    )
    designators = fields.Text(string='Designators')
    qty_per_board = fields.Float(string='Qty per Board', default=1.0)

    def _is_product_allowed(self, product):
        self.ensure_one()
        return bool(product) and (product == self.product_id or product in self.substitute_product_ids)
