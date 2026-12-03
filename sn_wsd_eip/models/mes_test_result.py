import logging

from odoo import api, models

_logger = logging.getLogger(__name__)


class MesTestRecordEip(models.Model):
    """Phase-2 hook: the report channel lands its test record AFTER
    the pass transaction (scan-pass / AOI call the kernel first, then
    create_from_pass writes the report with its items). Creating the
    test record links it onto the pending collection row born at the
    pass, refreshes the device chain (report device first) and re-runs
    the value extraction over the immutable item set."""
    _inherit = 'mes.test.record'

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        try:
            self.env['sn.wsd.eip.pass.record'].sudo(
            )._enrich_from_test_result(records)
        except Exception as exc:  # noqa: BLE001 -- deliberate tolerance
            _logger.warning('EIP enrichment failed: %s', exc)
        return records
