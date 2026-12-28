import hashlib
import logging
from pathlib import Path

from odoo import api, fields, models

from .bom_change_log import (
    log_bom_created,
    log_bom_deleted,
    log_bom_updated,
    prepare_bom_delete,
    prepare_bom_update,
)

_logger = logging.getLogger(__name__)

# The field selection labels of this module are reflected into the database as
# source strings when any module extending the model is upgraded, which drops
# their translations. The PO file is reloaded after such a registry change so
# the Chinese labels of the BoM type stay translated.
_TRANSLATION_SIGNATURE_PARAM = 'sn_wsd_bom.zh_translation_signature'
_PO_SIGNATURE_FILE = Path(__file__).resolve().parent.parent / 'i18n' / 'zh_CN.po'


def _translation_signature(env):
    digest = hashlib.sha256()
    try:
        digest.update(_PO_SIGNATURE_FILE.read_bytes())
    except OSError:
        pass
    env.cr.execute("SELECT count(*), max(write_date) FROM ir_module_module")
    count, write_date = env.cr.fetchone()
    digest.update(('%s|%s' % (count, write_date)).encode())
    return digest.hexdigest()


class MrpBom(models.Model):
    _inherit = 'mrp.bom'

    # BOM type labels shown on the form, list and PLM lists: the standard labels
    # do not say what the type does in the account, so they name the behaviour.
    type = fields.Selection(selection_add=[
        ('phantom', 'Kit (Skip Level)'),
        ('subcontract', 'Subcontracting (Outsourced)'),
    ])

    change_log_ids = fields.One2many(
        'sn.bom.change.log',
        'bom_id',
        string='BOM Change Logs',
        readonly=True,
    )

    # Workshop of the BOM, formerly provided by sn_wsd_mrp: the ERP import
    # writes it and the BOM detail list shows it on the component lines.
    x_workshop_id = fields.Many2one(
        'sn.mrp.workshop',
        string='Workshop',
        check_company=True,
        index=True,
        help='Workshop executing this BOM.',
    )
    remark = fields.Char(
        string='Remark',
        help='Free-text remark of the bill of materials.',
    )
    # Parent and child codes, the way the ERP bill of materials list reads:
    # the parent is the product the bill builds, the child codes are the
    # materials of its component lines in line order.
    parent_code = fields.Char(
        string='Parent Code',
        related='product_tmpl_id.default_code',
        store=True,
        readonly=True,
    )
    child_code = fields.Char(
        string='Child Code',
        compute='_compute_child_code',
        store=True,
        readonly=True,
        help='Material codes of the components of the bill, in line order.',
    )

    archive_state = fields.Selection(
        selection=[
            ('active', 'Active'),
            ('archived', 'Archived'),
        ],
        string='Archive Status',
        compute='_compute_archive_state',
        store=True,
        readonly=True,
        help='Whether the bill of materials is archived, shown as a column '
             'of the list so an archived bill can be told apart.',
    )

    @api.depends('active')
    def _compute_archive_state(self):
        for bom in self:
            bom.archive_state = 'active' if bom.active else 'archived'

    @api.depends('bom_line_ids', 'bom_line_ids.product_id.default_code',
                 'bom_line_ids.sequence')
    def _compute_child_code(self):
        for bom in self:
            lines = bom.bom_line_ids.sorted(
                lambda line: (line.sequence, line.id))
            bom.child_code = ', '.join(
                line.product_id.default_code
                for line in lines
                if line.product_id.default_code
            ) or False

    def _register_hook(self):
        result = super()._register_hook()
        try:
            env = self.env
            params = env['ir.config_parameter'].sudo()
            signature = _translation_signature(env)
            if params.get_param(_TRANSLATION_SIGNATURE_PARAM) != signature:
                langs = [
                    code for code, _name in env['res.lang'].get_installed()
                    if code != 'en_US'
                ]
                if langs:
                    env['ir.module.module'].sudo()._load_module_terms(
                        ['sn_wsd_bom'], langs, overwrite=True)
                params.set_param(_TRANSLATION_SIGNATURE_PARAM, signature)
        except Exception:  # noqa: BLE001 - never keep the registry from loading
            _logger.exception("Could not reload the BOM translations")
        return result

    @api.model_create_multi
    def create(self, vals_list):
        boms = super().create(vals_list)
        log_bom_created(boms)
        return boms

    def write(self, vals):
        prepared = prepare_bom_update(self, vals)
        result = super().write(vals)
        log_bom_updated(self, prepared)
        return result

    def unlink(self):
        snapshots = prepare_bom_delete(self)
        env = self.env
        result = super(
            MrpBom, self.with_context(sn_bom_change_log_skip=True)).unlink()
        log_bom_deleted(env, snapshots)
        return result

    def copy(self, default=None):
        """Keep the waste by-product linked to the copied source component.

        The source component field is not copied by itself: the copied
        by-products start without a source, then take the matching line of the
        new bill. The records of the copied one2many keep the order of the
        originals, the same way the standard copy maps operations.
        """
        new_boms = super().copy(default)
        for old_bom, new_bom in zip(self, new_boms):
            line_mapping = {
                old_line.id: new_line.id
                for old_line, new_line in zip(
                    old_bom.bom_line_ids, new_bom.bom_line_ids)
            }
            for old_byproduct, new_byproduct in zip(
                    old_bom.byproduct_ids, new_bom.byproduct_ids):
                source = old_byproduct.source_bom_line_id
                new_byproduct.source_bom_line_id = (
                    line_mapping.get(source.id) if source else False)
        return new_boms
