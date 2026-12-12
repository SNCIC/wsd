# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""ESC/P sheet of the incoming inspection request.

The PDF request is rasterised at the dot size of the printer driver, which
turns the Chinese strokes into dots and loses them; the dot-matrix printer
prints the sheet better when the print bridge hands it the dots to put on the
paper. The layout follows the 93 mm part of the three-part continuous form:
five materials per part, the same columns the paper request has always had.
"""

from odoo.addons.sn_wsd_prn import escp


ITEM_ROWS = 5
COLUMNS = (
    (0.04, 'No.'),
    (0.13, 'Material Code'),
    (0.15, 'Material Name'),
    (0.18, 'Specification'),
    (0.06, 'Weight'),
    (0.09, 'Batch'),
    (0.05, 'Unit'),
    (0.09, 'Qty Received'),
    (0.09, 'Warehouse'),
    (0.12, 'Source Document'),
)
TITLE_MM = 1
PAGE_MM = 2.5
META_MM = 10
TABLE_TOP_MM = 15
HEAD_HEIGHT_MM = 5
ITEM_HEIGHT_MM = 10.2
SIGNATURE_MM = 72.5
SIGNATURE_COLUMNS_MM = (5, 55, 110, 160)
WAIVER_BOX_MM = (92, 106)


def _sheet(picking, lines, page, page_count):
    env = picking.env
    sheet = escp.Sheet(band_mm=escp.BAND_MM_93,
                       printable_mm=escp.PRINTABLE_MM_93)
    company = picking.company_id.name or ''
    sheet.title(env._('%(company)s Incoming Inspection Request', company=company),
                y_mm=TITLE_MM)
    sheet.page_label(page, page_count, y_mm=PAGE_MM)
    sheet.text(5, META_MM,
               env._('Supplier: %s', picking.partner_id.name or ''))
    scheduled = escp.date_text(picking, picking.scheduled_date)
    sheet.text(105, META_MM, env._('Date: %s', scheduled))
    sheet.text(150, META_MM, env._('Document No.: %s', picking.name or ''))
    header = [
        (share, env._(label)) for share, label in COLUMNS
    ]
    rows = []
    for line in lines[:ITEM_ROWS]:
        rows.append([
            line['sequence'],
            line['product_code'],
            line['product_name'],
            line['product_spec'],
            line['weight'],
            line['lot_name'],
            line['uom'],
            line['quantity'],
            line['warehouse'],
            line['origin'],
        ])
    rows += sheet.blank_rows(len(COLUMNS), ITEM_ROWS - len(rows))
    sheet.table(TABLE_TOP_MM, HEAD_HEIGHT_MM, ITEM_HEIGHT_MM, header, rows)
    sheet.text(SIGNATURE_COLUMNS_MM[0], SIGNATURE_MM,
               env._('Warehouse Keeper:'))
    sheet.text(SIGNATURE_COLUMNS_MM[1], SIGNATURE_MM,
               env._('QC Inspector:'))
    sheet.text(SIGNATURE_COLUMNS_MM[2], SIGNATURE_MM,
               env._('Prepared by: %s', picking.create_uid.name or ''))
    sheet.text(SIGNATURE_COLUMNS_MM[3], SIGNATURE_MM,
               env._('Reviewed by: %s',
                     picking.sn_iqc_request_reviewer_id.name or ''))
    if picking._qms_is_inspection_request_waived(
            picking._qms_get_inspection_request_lines()):
        left, right = (escp.mm(value) for value in WAIVER_BOX_MM)
        sheet.draw.rectangle(
            [left, escp.mm(SIGNATURE_MM - 1), right, escp.mm(SIGNATURE_MM + 5)],
            outline=escp.INK, width=escp.rule(escp.VERTICAL_DPI))
        sheet.text((WAIVER_BOX_MM[0] + WAIVER_BOX_MM[1]) / 2.0,
                   SIGNATURE_MM + 2, env._('WAIVED'), anchor='mm')
    return sheet


def render_inspection_request(picking):
    """ESC/P bytes of the inspection request of a receipt."""
    picking.ensure_one()
    lines = picking._qms_get_inspection_request_lines()
    pages = [lines[start:start + ITEM_ROWS]
             for start in range(0, max(len(lines), 1), ITEM_ROWS)]
    bands = []
    for page, page_lines in enumerate(pages, start=1):
        bands.append(_sheet(picking, page_lines, page, len(pages)).band())
    return escp.stream(bands, escp.PRINTABLE_MM_93,
                       label='inspection request')
