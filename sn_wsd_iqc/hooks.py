# Part of Odoo. See LICENSE file for full copyright and licensing details.

import logging

from odoo import fields

_logger = logging.getLogger(__name__)


def _seed_legacy_lot_rule(env):
    """Number the batch quoted when a receipt carries no lot of its own.

    The receiving flow labels and numbers its own lots; this rule only serves
    the incoming inspections opened on a transfer without a batch, so it is
    not part of the receiving numbering.
    """
    model = env['ir.model']._get('stock.lot')
    rule_model = env['sn.code.rule']
    if rule_model.search_count([
            ('model_id', '=', model.id),
            ('picking_type_id', '=', False)]):
        return
    rule_model.create({
        'name': 'Incoming Inspection Batch Coding',
        'model_id': model.id,
        'company_id': False,
        'target_field': 'name',
        'separator': '',
        'segment_ids': [
            fields.Command.create({'segment_type': 'fixed', 'text_value': '11_'}),
            fields.Command.create({
                'segment_type': 'date',
                'date_format': '%Y',
                'date_source': 'today',
            }),
            fields.Command.create({
                'segment_type': 'seq',
                'padding': 7,
                'period': 'year',
                'seq_impl': 'engine',
            }),
        ],
    })


def post_init_hook(env):
    """Fill the default GB/T 2828.1 sampling matrix once."""
    standard = env.ref(
        'sn_wsd_iqc.sampling_standard_gb2828', raise_if_not_found=False)
    if standard and not (standard.lot_range_ids and standard.plan_ids):
        ranges, _aligned_ranges, plans, _aligned_plans = \
            standard._generate_gb2828_matrix(overwrite=False)
        _logger.info(
            'sn_wsd_iqc: default sampling matrix filled with %s lot ranges and '
            '%s plans.', ranges, plans)
    _seed_legacy_lot_rule(env)
