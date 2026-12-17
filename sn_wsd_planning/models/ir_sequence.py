from odoo import api, models

PLANNING_SEQUENCE_CODES = (
    'sn.mrp.run',
    'sn.mrp.plan',
    'sn.stock.build.order',
)


class IrSequence(models.Model):
    _inherit = 'ir.sequence'

    @api.model
    def _sn_ensure_company_sequences(self, companies=None):
        """Create the company-specific copy of each planning sequence.

        The shared sequences shipped with the module stay as templates; every
        active company gets its own copy so its document numbering is
        independent from the other companies.
        """
        Sequence = self.sudo()
        if companies is None:
            companies = self.env['res.company'].sudo().search([])
        created = Sequence.browse()
        for code in PLANNING_SEQUENCE_CODES:
            template = Sequence.search([
                ('code', '=', code),
                ('company_id', '=', False),
            ], limit=1)
            if not template:
                template = Sequence.search([('code', '=', code)], limit=1)
            for company in companies:
                if Sequence.search_count([
                    ('code', '=', code),
                    ('company_id', '=', company.id),
                ]):
                    continue
                values = {
                    'name': '%s - %s' % (
                        template.name if template else code, company.name),
                    'code': code,
                    'company_id': company.id,
                }
                if template:
                    values.update({
                        'implementation': template.implementation,
                        'prefix': template.prefix,
                        'suffix': template.suffix,
                        'padding': template.padding,
                        'number_increment': template.number_increment,
                        'number_next': template.number_next_actual
                        or template.number_next or 1,
                        'use_date_range': template.use_date_range,
                    })
                created |= Sequence.create(values)
        return created

    @api.model
    def _sn_next_by_company(self, code, company=None):
        """Next number of the sequence owned by the given company."""
        self.browse().check_access('read')
        company = company or self.env.company
        Sequence = self.sudo()
        sequence = Sequence.search([
            ('code', '=', code),
            ('company_id', '=', company.id),
        ], limit=1)
        if not sequence:
            template = Sequence.search([
                ('code', '=', code),
                ('company_id', '=', False),
            ], limit=1)
            values = {
                'name': '%s - %s' % (
                    template.name if template else code, company.name),
                'code': code,
                'company_id': company.id,
            }
            if template:
                values.update({
                    'implementation': template.implementation,
                    'prefix': template.prefix,
                    'suffix': template.suffix,
                    'padding': template.padding,
                    'number_increment': template.number_increment,
                    'number_next': 1,
                    'use_date_range': template.use_date_range,
                })
            sequence = Sequence.create(values)
        return sequence._next()
