# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class MesMslRule(models.Model):
    _name = 'mes.msl.rule'
    _description = 'MES IPC/JEDEC J-STD-033 MSL Rule'
    _order = 'msl_level, id'

    _msl_level_uniq = models.Constraint(
        'unique (msl_level)',
        'Each MSL level can only have one rule.',
    )

    name = fields.Char(string='Rule Name', required=True)
    msl_level = fields.Selection(
        [
            ('1', 'MSL-1'),
            ('2', 'MSL-2'),
            ('2a', 'MSL-2a'),
            ('3', 'MSL-3'),
            ('4', 'MSL-4'),
            ('5', 'MSL-5'),
            ('5a', 'MSL-5a'),
            ('6', 'MSL-6'),
        ],
        string='MSL Level',
        required=True,
        index=True,
    )
    floor_life_hours = fields.Float(
        string='Floor Life (Hours)',
        required=True,
        default=168.0,
        help='Allowed ambient floor life in hours; 0 means unlimited (MSL-1).',
    )
    warning_hours = fields.Float(
        string='Warning Threshold (Hours)',
        default=4.0,
        help='Trigger warning when remaining floor life drops below this threshold.',
    )
    bake_temp = fields.Float(
        string='Bake Temperature (C)',
        default=125.0,
        help='Standard baking temperature (e.g. 125C for trays, 40C for low-temp reels).',
    )
    bake_hours = fields.Float(
        string='Min Bake Duration (Hours)',
        default=24.0,
        help='Minimum baking hours required to reset floor life.',
    )
    max_bake_count = fields.Integer(
        string='Max Bake Count',
        default=2,
        help='Maximum baking cycles allowed before mandatory scrap review (oxidation risk).',
    )
    active = fields.Boolean(string='Active', default=True)
