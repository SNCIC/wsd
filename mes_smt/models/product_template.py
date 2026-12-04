# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models

MSL_LEVEL_SELECTION = [
    ('none', 'Non-MSD'),
    ('1', 'MSL-1 (Unlimited)'),
    ('2', 'MSL-2 (1 Year)'),
    ('2a', 'MSL-2a (4 Weeks)'),
    ('3', 'MSL-3 (168 Hours)'),
    ('4', 'MSL-4 (72 Hours)'),
    ('5', 'MSL-5 (48 Hours)'),
    ('5a', 'MSL-5a (24 Hours)'),
    ('6', 'MSL-6 (Mandatory Bake)'),
]


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    msl_level = fields.Selection(
        MSL_LEVEL_SELECTION,
        string='MSL Level',
        default='none',
        help='IPC/JEDEC J-STD-033 Moisture Sensitivity Level for SMD components.',
    )
    is_solder_paste = fields.Boolean(
        string='Is Solder Paste / Glue',
        default=False,
        help='Marks this product as shelf-life controlled solder paste or red glue.',
    )
    is_floor_stock = fields.Boolean(
        string='Line-Side Floor Stock',
        default=False,
        help='Bulk low-cost components kept at line-side without per-MO kitting.',
    )
