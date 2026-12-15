import base64
import io
from collections import OrderedDict

from odoo import models


class IrActionsReport(models.Model):
    _inherit = 'ir.actions.report'

    def _render_qweb_pdf_prepare_streams(self, report_ref, data, res_ids=None):
        report = self._get_report(report_ref)
        if report.report_name != 'sn_wsd_iqc.report_sn_iqc_record' or not res_ids:
            return super()._render_qweb_pdf_prepare_streams(
                report_ref, data, res_ids=res_ids)

        inspections = self.env['qms.inspection'].browse(res_ids)
        if not any(inspections.mapped('sn_iqc_agency_certificate')):
            return super()._render_qweb_pdf_prepare_streams(
                report_ref, data, res_ids=res_ids)

        # Render each record separately so its certificate follows all its pages.
        collected_streams = OrderedDict()
        for inspection in inspections:
            streams = super()._render_qweb_pdf_prepare_streams(
                report_ref, data, res_ids=inspection.ids)
            values = streams[inspection.id]
            if inspection.sn_iqc_agency_certificate:
                original = values['stream']
                with io.BytesIO(base64.b64decode(
                        inspection.sn_iqc_agency_certificate)) as certificate:
                    with self._merge_pdfs([original, certificate]) as merged:
                        values['stream'] = io.BytesIO(merged.getvalue())
                original.close()
            collected_streams[inspection.id] = values
        return collected_streams
