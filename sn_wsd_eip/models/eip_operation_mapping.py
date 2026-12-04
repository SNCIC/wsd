from odoo import _, fields, models


class EipOperationMapping(models.Model):
    """Process node -> EIP interface code (INFO_TYPE_CODE).

    Only route nodes mapped here produce EIP collection rows at station
    pass. One node may carry SEVERAL codes: real stations feed more
    than one interface from one scan (the DIP board-test station reports
    1003 FCT and 1005 battery current; meter calibration reports 1006
    and 1007), so a pass spawns one collection row per mapped code. The
    mapping carries the spec family dimension: the same node (an
    AOI station, say) gets 1001 on the electricity-meter line and 2001
    on the collection-device line, chosen per product at capture time.
    Legacy single-family setups keep one meter row.
    """
    _name = 'sn.wsd.eip.operation.mapping'
    _description = 'EIP Operation Code Mapping'
    _order = 'info_code, id'
    _check_company_auto = True

    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    node_id = fields.Many2one(
        'mes.route.node',
        string='Process Node',
        required=True,
        index=True,
        ondelete='cascade',
        help='Route node whose station passes are collected. Capture '
             'follows node clones too (route new versions / MO override '
             'forks carry the same route code + node code), so a mapping '
             'kept on the standard node keeps feeding the forked ones.',
    )
    family = fields.Selection(
        selection=[
            ('meter', 'Electricity Meter'),
            ('collector', 'Collection Device'),
        ],
        string='Device Category', required=True, default='meter', index=True,
        help='Production-data spec the code belongs to: electricity '
             'meter (1xxx) or collection device (2xxx).')
    info_code = fields.Char(
        string='EIP Info Type Code',
        required=True,
        index=True,
        help='INFO_TYPE_CODE: electricity meters 1001 AOI, 1002 '
             'withstand voltage, 1003 FCT, 1004 daily timing error, '
             '1005 battery current, 1006 basic error, 1007 basic error '
             'detail, 1008 parameter setting, 1009 reflow, 1010 wave '
             'soldering, 1011 high-temp aging; collection devices '
             '2001..2010 mirror the same stations.')
    active = fields.Boolean(default=True, index=True)
    note = fields.Char(string='Notes')

    _operation_uniq = models.Constraint(
        'unique(company_id, node_id, family, info_code)',
        'The process node already has this EIP code mapping for this '
        'spec family.',
    )
