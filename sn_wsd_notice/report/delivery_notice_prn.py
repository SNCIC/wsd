"""ESC/P dot-matrix output of the consolidated sales delivery note.

One 135 mm band of the 241 mm continuous form per sheet, the pitch of the
sales delivery sheet: the notice is printed on the same paper the deliveries
leave on. The sheet consolidates the lines of several delivery orders on one
form, so the column of the delivery number tells the customer which delivery
each row belongs to. Five materials are printed per band and the table keeps
the height of the form; a longer notice continues on the next band.

The physical issue seal of the company is printed above the signature line, on
the right of the form, where the paper sheet is stamped: it takes the band of
the sixth material, so the table carries five.
"""
from odoo.addons.sn_wsd_prn.escp import (
    BAND_MM_135, CELL_PADDING_MM, HORIZONTAL_DPI, INK, PRINTABLE_MM_135, Sheet,
    colour_image, data_uri, fit_text, mm, rule, stream, wrap_text)
from odoo.addons.sn_wsd_sale.models.stock_picking_prn import (
    SN_SALES_DELIVERY_TERMS)
from odoo.addons.sn_wsd_sale.report.sales_delivery_prn import (
    STAMP_HEIGHT_MM, STAMP_LEFT_MM, STAMP_TOP_MM, STAMP_WIDTH_MM, stamp)

from ..models.notice_mixin import SN_DELIVERY_NOTICE_PRN_ROWS

# Item rows of the sheet: one band carries five materials, the count the seal
# above the signature line leaves room for.
ITEM_ROWS = SN_DELIVERY_NOTICE_PRN_ROWS

TITLE_MM = 2
META_MM = 12
# Delivery code, summary and delivery address, above the item table: the
# customer reads where the goods go before the materials.
CODE_MM = 17.5
ADDRESS_MM = 21.5
REMARK_MM = 95
TABLE_TOP_MM = 26
HEAD_HEIGHT_MM = 6
ITEM_HEIGHT_MM = 8.0
TOTAL_HEIGHT_MM = 6
TERMS_MM = 80
TERMS_STEP_MM = 3.4
SIGNATURE_MM = 110

# The terms stay left of the seal, which is drawn above the signature line.
TERMS_WIDTH_MM = STAMP_LEFT_MM - 5 - 3

LOGO_LEFT_MM = 5
LOGO_TOP_MM = 2
LOGO_WIDTH_MM = 42
LOGO_HEIGHT_MM = 11

META_DATE_MM = 95
META_NUMBER_MM = 152
SIGNATURE_COLUMNS_MM = (5, 90, 150)

COLUMNS = (
    (0.05, 'No.'),
    (0.14, 'Delivery No.'),
    (0.27, 'Product Name'),
    (0.28, 'Specification'),
    (0.07, 'Unit'),
    (0.09, 'Quantity'),
    (0.10, 'Remark'),
)
TOTAL_QUANTITY_COLUMN = 5


def _date_text(value):
    """Date of the sheet as the paper forms write it: 2026/11/6."""
    return value.strftime('%Y/%m/%d') if value else ''


def _draw_band(notice, rows, is_last, page, page_count, translate,
               seal=True):
    """Draw one 135 mm band of the consolidated delivery note."""
    sheet = Sheet(BAND_MM_135, PRINTABLE_MM_135)

    company = notice.company_id
    sheet.logo(LOGO_LEFT_MM, LOGO_TOP_MM, company.logo,
               LOGO_WIDTH_MM, LOGO_HEIGHT_MM)
    sheet.title('%s  %s' % (company.name or '',
                            translate('Sales Delivery Note')))

    customer = notice.partner_id.display_name or ''
    sheet.text(5, META_MM, '%s%s' % (translate('Customer:'), customer))
    sheet.text(META_DATE_MM, META_MM,
               '%s%s' % (translate('Business Date:'),
                         _date_text(notice.date_delivery)))
    sheet.text(META_NUMBER_MM, META_MM,
               '%s%s' % (translate('Delivery Note No.:'), notice.name or ''))

    # Delivery code and site of the customer profile, then the summary: the
    # customer reads where the goods go before the materials below.
    code_text = '%s%s' % (translate('Delivery Code:'),
                          notice.sn_delivery_code or '')
    sheet.text(5, CODE_MM,
               fit_text(sheet.draw, code_text, sheet.small_font, mm(83)),
               text_font=sheet.small_font, anchor='la')
    remark_text = '%s%s' % (translate('Summary:'), notice._sn_get_remark())
    sheet.text(REMARK_MM, CODE_MM,
               fit_text(sheet.draw, remark_text, sheet.small_font, mm(100)),
               text_font=sheet.small_font, anchor='la')
    address_text = '%s%s' % (translate('Delivery Address:'),
                             notice.sn_delivery_address or '')
    sheet.text(5, ADDRESS_MM,
               fit_text(sheet.draw, address_text, sheet.small_font,
                        sheet.right - sheet.left),
               text_font=sheet.small_font, anchor='la')

    values = [(
        row['sequence'],
        row['delivery'],
        row['product_name'],
        row['specification'],
        row['uom'],
        row['quantity'],
        row['note'],
    ) for row in rows]
    values += sheet.blank_rows(len(COLUMNS), ITEM_ROWS - len(values))

    # The headers are messages of this module: they are translated here, in the
    # frame of the module that owns them.
    columns = tuple((share, translate(label)) for share, label in COLUMNS)
    geometry = sheet.table(
        TABLE_TOP_MM, HEAD_HEIGHT_MM, ITEM_HEIGHT_MM, columns, values,
        extra_height_mm=TOTAL_HEIGHT_MM if is_last else 0.0)

    if is_last:
        bounds = geometry['bounds']
        total_y = (geometry['body_bottom'] + geometry['table_bottom']) // 2
        # The total row spans the columns up to the quantity and keeps the
        # rules of the quantity and the remark columns, as on the paper form.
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

        # Terms of the delivery under the table: the customer signs against
        # them, so they are the terms of the delivery sheet itself. They stop
        # before the seal, which is drawn further right.
        terms_y = mm(TERMS_MM)
        for term in SN_SALES_DELIVERY_TERMS:
            for line in wrap_text(sheet.draw, translate(term),
                                  sheet.small_font, mm(TERMS_WIDTH_MM), 2):
                sheet.draw.text((sheet.left, terms_y), line,
                                font=sheet.small_font, fill=INK, anchor='la')
                terms_y += mm(TERMS_STEP_MM)

        # Physical issue seal of the company, above the signature line. The
        # preview of the sheet pastes its own colour seal instead.
        sheet.logo(STAMP_LEFT_MM, STAMP_TOP_MM, stamp(),
                   STAMP_WIDTH_MM, STAMP_HEIGHT_MM)

    sign_y = mm(SIGNATURE_MM)
    issued_left, page_left, customer_left = (
        mm(value) for value in SIGNATURE_COLUMNS_MM)
    sheet.draw.text((issued_left, sign_y),
                    '%s%s' % (translate('Issued by:'),
                              notice.create_uid.name or ''),
                    font=sheet.body_font, fill=INK, anchor='la')
    sheet.draw.text(
        (page_left, sign_y),
        translate('Page %(page)d of %(total)d', page=page, total=page_count),
        font=sheet.body_font, fill=INK, anchor='la')
    sheet.draw.text((customer_left, sign_y),
                    translate('Customer Signature (Stamp):'),
                    font=sheet.body_font, fill=INK, anchor='la')

    return sheet.band()


def _bands(notices):
    """Bands of the consolidated sheets of `notices`, one per form."""
    translate = notices.env._
    bands = []
    for notice in notices:
        pages = notice._sn_get_prn_pages()
        for page, rows in enumerate(pages, start=1):
            bands.append(_draw_band(notice, rows, page == len(pages), page,
                                    len(pages), translate))
    return bands


def render_delivery_notices(notices):
    """ESC/P bytes of the consolidated delivery notes."""
    return stream(_bands(notices), PRINTABLE_MM_135, 'sales delivery notice')


def preview_delivery_notices(notices):
    """Previews of the consolidated notes, for the QWeb report.

    The sheet stays grey, but the logo and the seal of the company keep their
    colours: the preview is read on a screen, where a grey mark reads as the
    one the printer puts on the paper.
    """
    translate = notices.env._
    uris = []
    for notice in notices:
        pages = notice._sn_get_prn_pages()
        count = len(pages)
        for page, rows in enumerate(pages, start=1):
            is_last = page == count
            image = _draw_band(notice, rows, is_last, page, count, translate)
            image = colour_image(image, notice.company_id.logo,
                                 LOGO_LEFT_MM, LOGO_TOP_MM,
                                 LOGO_WIDTH_MM, LOGO_HEIGHT_MM)
            if is_last:
                image = colour_image(image, stamp(), STAMP_LEFT_MM,
                                     STAMP_TOP_MM, STAMP_WIDTH_MM,
                                     STAMP_HEIGHT_MM)
            uris.append(data_uri(image))
    return uris
