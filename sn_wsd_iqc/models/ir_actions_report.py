import base64
import io
import logging
from collections import OrderedDict

from odoo import models
from odoo.tools.pdf import NameObject, PdfFileReader, PdfFileWriter, generic

try:  # PyPDF2 2.x (Python <= 3.12)
    from PyPDF2 import Transformation
except ImportError:  # pypdf (Python >= 3.13)
    from pypdf import Transformation

_logger = logging.getLogger(__name__)

# A4 in PDF points, the paper the inspection record prints on.
A4_SHORT, A4_LONG = 595.28, 841.89
# A page within this ratio of A4 already prints as it is.
A4_TOLERANCE = 0.03


def _page_rotation(page):
    """The /Rotate of a page; a missing or broken value (scanner software
    sometimes writes a reference to nothing) counts as no rotation."""
    try:
        return int(page['/Rotate']) % 360 if '/Rotate' in page else 0
    except (TypeError, ValueError):
        return 0


def _fit_pages_to_a4(pdf_bytes):
    """Return the PDF with every page fitted on an A4 sheet.

    A scanned certificate often carries pages of any size (a scan saved at 72
    dpi makes a 1268 x 1788 pt page). A printer prints such a page at its
    actual size, so only its top-left corner reaches the paper. Each page
    that is not A4 is scaled to fit an A4 sheet of the same orientation,
    keeping its proportions, and centred on it.
    """
    reader = PdfFileReader(io.BytesIO(pdf_bytes), strict=False)
    writer = PdfFileWriter()
    changed = False
    for page in reader.pages:
        box = page.cropbox
        left, bottom = float(box.left), float(box.bottom)
        width, height = float(box.width), float(box.height)
        rotate = _page_rotation(page)
        # Orientation as the page shows, after its /Rotate.
        shown_w, shown_h = (height, width) if rotate in (90, 270) else (width, height)
        landscape = shown_w > shown_h
        sheet_w, sheet_h = (A4_LONG, A4_SHORT) if landscape else (A4_SHORT, A4_LONG)
        if (abs(shown_w - sheet_w) <= sheet_w * A4_TOLERANCE
                and abs(shown_h - sheet_h) <= sheet_h * A4_TOLERANCE) or not width or not height:
            writer.add_page(page)
            continue
        # The sheet in the unrotated coordinates of the page content.
        target_w, target_h = (sheet_h, sheet_w) if rotate in (90, 270) else (sheet_w, sheet_h)
        scale = min(target_w / width, target_h / height)
        offset_x = (target_w - width * scale) / 2
        offset_y = (target_h - height * scale) / 2
        page.add_transformation(
            Transformation().translate(-left, -bottom).scale(scale, scale)
            .translate(offset_x, offset_y))
        for name in ('/CropBox', '/TrimBox', '/BleedBox', '/ArtBox'):
            if name in page:
                del page[name]
        page[NameObject('/MediaBox')] = generic.RectangleObject([0, 0, target_w, target_h])
        writer.add_page(page)
        changed = True
    if not changed:
        return pdf_bytes
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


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
                certificate_data = base64.b64decode(inspection.sn_iqc_agency_certificate)
                try:
                    certificate_data = _fit_pages_to_a4(certificate_data)
                except Exception:  # noqa: BLE001 - an unreadable page still prints as it is
                    _logger.warning(
                        "Could not fit the agency certificate of %s on A4; merged as it is.",
                        inspection.display_name, exc_info=True)
                with io.BytesIO(certificate_data) as certificate:
                    with self._merge_pdfs([original, certificate]) as merged:
                        values['stream'] = io.BytesIO(merged.getvalue())
                original.close()
            collected_streams[inspection.id] = values
        return collected_streams
