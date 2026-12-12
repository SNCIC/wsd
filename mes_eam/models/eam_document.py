# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, fields, models
from odoo.exceptions import UserError


class EamDocType(models.Model):
    """Equipment document type dictionary (invoice, contract, certificate...)."""

    _name = 'eam.doc.type'
    _description = 'Equipment Document Type'
    _order = 'sequence, id'

    name = fields.Char(string='Document Type', required=True)
    code = fields.Char(string='Code')
    sequence = fields.Integer(string='Sequence', default=10)
    active = fields.Boolean(default=True)
    note = fields.Text(string='Notes')


class EamEquipmentDocument(models.Model):
    """A paper archived under an equipment: invoice, contract, certificate."""

    _name = 'eam.equipment.document'
    _description = 'Equipment Document'
    _order = 'id desc'

    equipment_id = fields.Many2one(
        'maintenance.equipment',
        string='Equipment',
        required=True,
        index=True,
        ondelete='cascade',
    )
    company_id = fields.Many2one(
        related='equipment_id.company_id',
        string='Company',
        store=True,
        index=True,
    )
    name = fields.Char(string='Document Name', required=True)
    doc_type_id = fields.Many2one('eam.doc.type', string='Document Type', index=True)
    file = fields.Binary(string='File', attachment=True)
    file_name = fields.Char(string='File Name')
    note = fields.Text(string='Notes')
    archived_by = fields.Many2one(
        'res.users',
        string='Archived By',
        related='create_uid',
        store=True,
        readonly=True,
    )
    archived_at = fields.Datetime(
        string='Archived At',
        related='create_date',
        store=True,
        readonly=True,
    )

    def action_download(self):
        """Download the attached file."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_url',
            'url': (
                '/web/content?model=eam.equipment.document'
                '&id=%s&field=file&filename_field=file_name&download=true'
            ) % self.id,
            'target': 'self',
        }


class EamDocSyncWizard(models.TransientModel):
    """Copy the documents of one equipment onto another one."""

    _name = 'eam.doc.sync.wizard'
    _description = 'Equipment Document Sync'

    source_equipment_id = fields.Many2one(
        'maintenance.equipment',
        string='Source Equipment',
        required=True,
        domain=[('document_ids', '!=', False)],
    )
    target_equipment_id = fields.Many2one(
        'maintenance.equipment',
        string='Target Equipment',
        required=True,
    )
    sync_mode = fields.Selection(
        [
            ('overwrite', 'Overwrite'),
            ('skip', 'Skip Existing'),
        ],
        string='Sync Mode',
        default='skip',
        required=True,
        help='Overwrite: replace every document of the target equipment.\n'
             'Skip Existing: keep the target documents carrying the same name.',
    )
    source_document_count = fields.Integer(
        string='Source Documents',
        compute='_compute_source_document_count',
    )

    def _compute_source_document_count(self):
        for wizard in self:
            wizard.source_document_count = len(wizard.source_equipment_id.document_ids)

    def action_sync(self):
        self.ensure_one()
        source = self.source_equipment_id
        target = self.target_equipment_id
        if source == target:
            raise UserError(_('Source and target equipment must differ.'))
        if not source.document_ids:
            raise UserError(_('Source equipment has no document to sync.'))
        if self.sync_mode == 'overwrite':
            target.document_ids.unlink()
            to_copy = source.document_ids
        else:
            existing = set(target.document_ids.mapped('name'))
            to_copy = source.document_ids.filtered(
                lambda doc: doc.name not in existing)
        note = _(
            'Synced by %(user)s on %(date)s from equipment %(source)s',
            user=self.env.user.name,
            date=fields.Datetime.now(),
            source=source.equipment_code or source.name,
        )
        for doc in to_copy:
            doc.copy({'equipment_id': target.id, 'note': note})
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'title': _('Document Sync'),
                'message': _('%s document(s) synced.', len(to_copy)),
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
