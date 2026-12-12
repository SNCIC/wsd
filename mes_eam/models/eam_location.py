# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models


class EamLocation(models.Model):
    """Physical location tree of the equipment: factory > workshop > line > station."""

    _name = 'eam.location'
    _description = 'Equipment Location'
    _order = 'parent_path, id'
    _parent_store = True
    _rec_name = 'complete_name'

    name = fields.Char(string='Location Name', required=True)
    code = fields.Char(string='Location Code')
    parent_id = fields.Many2one(
        'eam.location',
        string='Parent Location',
        index=True,
        ondelete='restrict',
    )
    parent_path = fields.Char(index=True)
    child_ids = fields.One2many('eam.location', 'parent_id', string='Child Locations')
    kind = fields.Selection(
        [
            ('factory', 'Factory'),
            ('workshop', 'Workshop'),
            ('line', 'Production Line'),
            ('station', 'Work Station'),
        ],
        string='Location Kind',
    )
    active = fields.Boolean(default=True)
    complete_name = fields.Char(
        string='Complete Name',
        compute='_compute_complete_name',
        recursive=True,
        store=True,
    )
    equipment_count = fields.Integer(
        string='Equipment Count',
        compute='_compute_equipment_count',
    )

    @api.depends('name', 'parent_id.complete_name')
    def _compute_complete_name(self):
        for location in self:
            if location.parent_id:
                location.complete_name = _(
                    '%(parent)s / %(own)s',
                    parent=location.parent_id.complete_name,
                    own=location.name,
                )
            else:
                location.complete_name = location.name

    def _compute_equipment_count(self):
        groups = self.env['maintenance.equipment']._read_group(
            [('eam_location_id', 'in', self.ids)], ['eam_location_id'], ['__count'])
        counts = {location.id: count for location, count in groups}
        for location in self:
            location.equipment_count = counts.get(location.id, 0)

    def action_open_equipment(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Equipment'),
            'res_model': 'maintenance.equipment',
            'view_mode': 'list,form',
            'domain': [('eam_location_id', '=', self.id)],
            'context': {'default_eam_location_id': self.id},
        }
