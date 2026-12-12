"""ESC/P dot-matrix output of the consolidated internal transfer notice.

One 135 mm band of the 241 mm continuous form per sheet, the pitch of the
warehouse sheets: the notice is printed on the same paper the other receipts
and deliveries leave on. The sheet consolidates the material of the transfers
the notice created on one form, so the column of the transfer number tells the
keeper which transfer each row belongs to. A longer notice continues on the
next band.
"""
from odoo.addons.sn_wsd_prn.escp import (
    BAND_MM_135, CELL_PADDING_MM, HORIZONTAL_DPI, INK, PRINTABLE_MM_135, Sheet,
    mm, rule, stream)

from ..models.notice_mixin import SN_NOTICE_PRN_ROWS

# Item rows of the sheet: one band carries six materials, as the transfer form.
ITEM_ROWS = SN_NOTICE_PRN_ROWS

TITLE_MM = 2
META_MM = 14
LOCATION_MM = 20.5
TABLE_TOP_MM = 26
HEAD_HEIGHT_MM = 6
ITEM_HEIGHT_MM = 8.5
TOTAL_HEIGHT_MM = 6
SIGNATURE_MM = 104

LOGO_LEFT_MM = 5
LOGO_TOP_MM = 2
LOGO_WIDTH_MM = 42
LOGO_HEIGHT_MM = 11

META_DATE_MM = 95
META_NUMBER_MM = 152
REMARK_MM = 110
SIGNATURE_COLUMNS_MM = (5, 80, 145)

COLUMNS = (
    (0.05, 'No.'),
    (0.11, 'Transfer No.'),
    (0.14, 'Material Code'),
    (0.17, 'Material Name'),
    (0.26, 'Specification'),
    (0.06, 'Unit'),
    (0.09, 'Quantity'),
    (0.12, 'Remark'),
)
TOTAL_QUANTITY_COLUMN = 6


def _date_text(value):
    """Date of the sheet as the paper forms write it: 2026/11/6."""
    return value.strftime('%Y/%m/%d') if value else ''


def _draw_band(notice, rows, is_last, page, page_count, translate):
    """Draw one 135 mm band of the consolidated transfer notice."""
    sheet = Sheet(BAND_MM_135, PRINTABLE_MM_135)

    company = notice.company_id
    sheet.logo(LOGO_LEFT_MM, LOGO_TOP_MM, company.logo,
               LOGO_WIDTH_MM, LOGO_HEIGHT_MM)
    sheet.title('%s  %s' % (company.name or '',
                            translate('Internal Transfer Notice')))
    # Page count of the sheet at the top right, with the label of the paper
    # form: the other sheets of the module write it the same way.
    sheet.draw.text((sheet.right, mm(1.5)),
                    '%s %d / %d' % (translate('Page'), page, page_count),
                    font=sheet.small_font, fill=INK, anchor='ra')

    sheet.text(5, META_MM, '%s%s' % (
        translate('From:'), notice.source_location_id.display_name or ''))
    sheet.text(META_DATE_MM, META_MM,
               '%s%s' % (translate('Business Date:'),
                         _date_text(notice.date_transfer)))
    sheet.text(META_NUMBER_MM, META_MM,
               '%s%s' % (translate('Transfer Note No.:'), notice.name or ''))
    sheet.text(5, LOCATION_MM, '%s%s' % (
        translate('To:'), notice.destination_location_id.display_name or ''))
    sheet.text(REMARK_MM, LOCATION_MM, '%s%s' % (
        translate('Summary:'), notice._sn_get_remark()))

    values = [(
        row['sequence'],
        row['transfer'],
        row['product_code'],
        row['product_name'],
        row['specification'],
        row['uom'],
        row['quantity'],
        row['note'],
    ) for row in rows]
    values += sheet.blank_rows(len(COLUMNS), ITEM_ROWS - len(values))

    columns = tuple((share, translate(label)) for share, label in COLUMNS)
    geometry = sheet.table(
        TABLE_TOP_MM, HEAD_HEIGHT_MM, ITEM_HEIGHT_MM, columns, values,
        extra_height_mm=TOTAL_HEIGHT_MM if is_last else 0.0)

    if is_last:
        bounds = geometry['bounds']
        total_y = (geometry['body_bottom'] + geometry['table_bottom']) // 2
        for column in (TOTAL_QUANTITY_COLUMN, TOTAL_QUANTITY_COLUMN + 1):
            x = bounds[column]
            sheet.draw.line([(x, geometry['body_bottom']),
                             (x, geometry['table_bottom'])],
                            fill=INK, width=rule(HORIZONTAL_DPI))
        sheet.draw.text((sheet.left + mm(CELL_PADDING_MM), total_y),
                        translate('Total:'), font=sheet.body_font, fill=INK,
                        anchor='lm')
        sheet.draw.text(
            (bounds[TOTAL_QUANTITY_COLUMN + 1] - mm(CELL_PADDING_MM), total_y),
            notice._sn_get_prn_total(),
            font=sheet.body_font, fill=INK, anchor='rm')

    sign_y = mm(SIGNATURE_MM)
    issued_left, keeper_left, receiver_left = (
        mm(value) for value in SIGNATURE_COLUMNS_MM)
    sheet.draw.text((issued_left, sign_y),
                    '%s%s' % (translate('Issued by:'),
                              notice.create_uid.name or ''),
                    font=sheet.body_font, fill=INK, anchor='la')
    sheet.draw.text((keeper_left, sign_y),
                    '%s%s' % (translate('Warehouse Keeper:'),
                              notice._sn_get_keeper_name()),
                    font=sheet.body_font, fill=INK, anchor='la')
    sheet.draw.text((receiver_left, sign_y),
                    translate('Received by:'),
                    font=sheet.body_font, fill=INK, anchor='la')

    return sheet.band()


def render_transfer_notices(notices):
    """ESC/P bytes of the consolidated transfer notices."""
    translate = notices.env._
    bands = []
    for notice in notices:
        pages = notice._sn_get_prn_pages()
        for page, rows in enumerate(pages, start=1):
            bands.append(_draw_band(notice, rows, page == len(pages), page,
                                    len(pages), translate))
    return stream(bands, PRINTABLE_MM_135, 'transfer notice')
