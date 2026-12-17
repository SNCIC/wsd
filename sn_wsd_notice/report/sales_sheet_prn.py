"""ESC/P dot-matrix output of the sales billing sheet of a delivery notice.

One 135 mm band of the 241 mm continuous form per page, the pitch of the sale
order sheet: the billing sheet leaves with the notice and is printed on the same
paper. Six materials are printed per band and the table keeps the height of the
form; a longer notice continues on the next band.

The customer receives this sheet with the goods and signs it: it carries the
number of the notice, the prices the notice lines were sold at and the terms of
the delivery. The prices are read on the notice lines, which already hold the
tax included price and amount of the delivered quantity, so the sheet follows
what is shipped rather than what was ordered.
"""
from odoo.addons.sn_wsd_prn.amount import amount_to_chinese
from odoo.addons.sn_wsd_prn.escp import (
    BAND_MM_135, CELL_PADDING_MM, HORIZONTAL_DPI, INK, PRINTABLE_MM_135, Sheet,
    colour_image, data_uri, fit_text, mm, rule, stream, wrap_text)
from odoo.addons.sn_wsd_sale.models.stock_picking_prn import (
    SN_SALES_DELIVERY_TERMS)

from ..models.notice_mixin import SN_SALES_SHEET_ROWS

# Item rows of the sheet: one band carries five materials with the larger type.
# The two total rows and the terms under them take the room of the sixth row of
# the delivery form.
ITEM_ROWS = SN_SALES_SHEET_ROWS

# Bands of the sheet, in millimetres from the top of the form. The printer
# already leaves 6 mm above the form, and the whole sheet has to end above
# PRINTABLE_MM_135.
TITLE_MM = 1
META_MM = 12
SUMMARY_MM = 18.5
TABLE_TOP_MM = 24
HEAD_HEIGHT_MM = 7
ITEM_HEIGHT_MM = 9
TOTAL_ROW_MM = 6
TERMS_MM = 89.5
TERMS_STEP_MM = 3.8
SIGNATURE_MM = 103

# Type of the sheet: the customer reads it at the order desk, so the sheet is
# set larger than the other dot-matrix forms, and the item rows hold two lines
# of a wrapped value.
TITLE_SIZE = 96
BODY_SIZE = 52
SMALL_SIZE = 44

LOGO_LEFT_MM = 5
LOGO_TOP_MM = 2
LOGO_WIDTH_MM = 42
LOGO_HEIGHT_MM = 11

META_DATE_MM = 95
META_NUMBER_MM = 140
SIGNATURE_COLUMNS_MM = (5, 78, 140)

# Columns of the item table: share of the width, header message. The paper form
# of the customer shows no material code here: the price and the amount take its
# place, and the customer reads the material by its name and specification.
COLUMNS = (
    (0.05, 'No.'),
    (0.22, 'Product Name'),
    (0.22, 'Specification Model'),
    (0.05, 'Unit'),
    (0.08, 'Quantity'),
    (0.11, 'Unit Price'),
    (0.12, 'Amount'),
    (0.15, 'Remark'),
)
TOTAL_QUANTITY_COLUMN = 4
TOTAL_AMOUNT_COLUMN = 6


def _date_text(value):
    """Date of the sheet as the paper forms write it: 2026/12/10."""
    return value.strftime('%Y/%m/%d') if value else ''


def _draw_totals(sheet, notice, geometry, translate):
    """Total quantity and total amount rows under the item rows."""
    bounds = geometry['bounds']
    top = geometry['body_bottom']
    bottom = geometry['table_bottom']
    middle = top + mm(TOTAL_ROW_MM)

    # The quantity row keeps the rules of its cells, as on the paper form: the
    # quantity, the unit price, the amount and the remark stay apart.
    sheet.draw.line([(sheet.left, middle), (sheet.right, middle)],
                    fill=INK, width=rule(HORIZONTAL_DPI))
    for column in range(TOTAL_QUANTITY_COLUMN, len(COLUMNS)):
        x = bounds[column]
        sheet.draw.line([(x, top), (x, middle)],
                        fill=INK, width=rule(HORIZONTAL_DPI))
    # The amount row reads across the columns: only the amount cell and the
    # remark cell keep their rules.
    for column in (TOTAL_AMOUNT_COLUMN, TOTAL_AMOUNT_COLUMN + 1):
        x = bounds[column]
        sheet.draw.line([(x, middle), (x, bottom)],
                        fill=INK, width=rule(HORIZONTAL_DPI))

    quantity_y = (top + middle) // 2
    sheet.draw.text((sheet.left + mm(CELL_PADDING_MM), quantity_y),
                    translate('Quantity Total:'), font=sheet.body_font,
                    fill=INK, anchor='lm')
    sheet.draw.text(
        ((bounds[TOTAL_QUANTITY_COLUMN] + bounds[TOTAL_QUANTITY_COLUMN + 1])
         // 2, quantity_y),
        notice._sn_get_prn_total(), font=sheet.body_font, fill=INK, anchor='mm')

    # The amount is read twice, in figures on its cell and in Chinese capitals
    # under the label: the capitals are what the signature is checked against.
    amount_total = notice._sn_get_sales_sheet_amount_total()
    amount_y = (middle + bottom) // 2
    sheet.draw.text(
        (sheet.left + mm(CELL_PADDING_MM), amount_y),
        '%s%s' % (translate('Amount Total:'), amount_to_chinese(amount_total)),
        font=sheet.small_font, fill=INK, anchor='lm')
    sheet.draw.text(
        ((bounds[TOTAL_AMOUNT_COLUMN] + bounds[TOTAL_AMOUNT_COLUMN + 1]) // 2,
         amount_y),
        notice._sn_prn_number(amount_total, 2), font=sheet.body_font, fill=INK,
        anchor='mm')


def _draw_band(notice, rows, is_last, page, page_count, translate):
    """Draw one 135 mm band of the billing sheet on the drawing grid."""
    sheet = Sheet(BAND_MM_135, PRINTABLE_MM_135, title_size=TITLE_SIZE,
                  body_size=BODY_SIZE, small_size=SMALL_SIZE)

    company = notice.company_id
    sheet.logo(LOGO_LEFT_MM, LOGO_TOP_MM, company.logo,
               LOGO_WIDTH_MM, LOGO_HEIGHT_MM)
    sheet.title('%s  %s' % (company.name or '',
                            translate('Sales Billing Sheet')), TITLE_MM)

    customer = notice.partner_id.display_name or ''
    customer_text = '%s%s' % (translate('Customer:'), customer)
    sheet.text(5, META_MM,
               fit_text(sheet.draw, customer_text, sheet.body_font,
                        mm(META_DATE_MM - 8 - 5)),
               anchor='la')
    sheet.text(META_DATE_MM, META_MM,
               '%s%s' % (translate('Business Date:'),
                         _date_text(notice.date_delivery)))
    number_text = '%s%s' % (translate('Order No.:'), notice.name or '')
    sheet.text(META_NUMBER_MM, META_MM,
               fit_text(sheet.draw, number_text, sheet.body_font,
                        sheet.right - mm(META_NUMBER_MM)),
               anchor='la')
    summary = '%s%s' % (translate('Summary:'), notice._sn_get_remark())
    sheet.text(5, SUMMARY_MM,
               fit_text(sheet.draw, summary, sheet.body_font,
                        sheet.right - sheet.left),
               anchor='la')

    currency = notice._sn_get_sales_sheet_currency()
    symbol = currency.symbol or ''
    values = [(
        row['sequence'],
        row['product_name'],
        row['specification'],
        row['uom'],
        row['quantity'],
        '%s%s' % (symbol, row['unit_price']),
        row['amount'],
        row['note'],
    ) for row in rows]
    values += sheet.blank_rows(len(COLUMNS), ITEM_ROWS - len(values))

    # The headers are messages of this module: they are translated here, in the
    # frame of the module that owns them.
    columns = tuple((share, translate(label)) for share, label in COLUMNS)
    geometry = sheet.table(
        TABLE_TOP_MM, HEAD_HEIGHT_MM, ITEM_HEIGHT_MM, columns, values,
        extra_height_mm=TOTAL_ROW_MM * 2 if is_last else 0.0)

    if is_last:
        _draw_totals(sheet, notice, geometry, translate)

        # Terms of the delivery under the table: the customer signs against
        # them, so they belong to the sheet that leaves with the goods. A term
        # longer than the line is wrapped rather than lost at the margin.
        terms_y = mm(TERMS_MM)
        limit = mm(SIGNATURE_MM - 3)
        for term in SN_SALES_DELIVERY_TERMS:
            for line in wrap_text(sheet.draw, translate(term), sheet.small_font,
                                  sheet.right - sheet.left, 2):
                if terms_y > limit:
                    break
                sheet.draw.text((sheet.left, terms_y), line,
                                font=sheet.small_font, fill=INK, anchor='la')
                terms_y += mm(TERMS_STEP_MM)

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
    """Bands of the billing sheets of `notices`, one per form of the paper."""
    translate = notices.env._
    bands = []
    for notice in notices:
        pages = notice._sn_get_sales_sheet_pages()
        for page, rows in enumerate(pages, start=1):
            bands.append(_draw_band(notice, rows, page == len(pages), page,
                                    len(pages), translate))
    return bands


def render_sales_sheets(notices):
    """ESC/P bytes of the billing sheets of `notices`."""
    return stream(_bands(notices), PRINTABLE_MM_135, 'sales billing sheet')


def preview_sales_sheets(notices):
    """Previews of the billing sheets, for the QWeb report.

    The sheet carries no seal, and it is shown as the rasters the printer
    receives, but the logo of the company keeps its colours on the screen.
    """
    translate = notices.env._
    uris = []
    for notice in notices:
        pages = notice._sn_get_sales_sheet_pages()
        for page, rows in enumerate(pages, start=1):
            image = _draw_band(notice, rows, page == len(pages), page,
                               len(pages), translate)
            image = colour_image(image, notice.company_id.logo,
                                 LOGO_LEFT_MM, LOGO_TOP_MM,
                                 LOGO_WIDTH_MM, LOGO_HEIGHT_MM)
            uris.append(data_uri(image))
    return uris
