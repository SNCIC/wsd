"""ESC/P dot-matrix output of the consolidated sales delivery note.

One 135 mm band of the 241 mm continuous form per sheet, the layout of the
sales delivery sheet: the notice is printed on the same paper the deliveries
leave on, and the customer and the carrier read one form. The sheet
consolidates the lines of the delivery orders of the notice on one form; a
longer notice continues on the next band.

The physical issue seal of the company is printed above the names of the form,
on the right, in the box the delivery sheet uses for it.
"""
from odoo.addons.sn_wsd_prn.escp import (
    BAND_MM_135, CELL_PADDING_MM, HORIZONTAL_DPI, INK, PRINTABLE_MM_135, Sheet,
    colour_image, data_uri, fit_text, mm, rule, stream)
from odoo.addons.sn_wsd_sale.report.sales_delivery_prn import (
    BODY_SIZE, HEAD_HEIGHT_MM, ITEM_HEIGHT_MM, SIGNATURE_MM, SMALL_SIZE,
    STAMP_HEIGHT_MM, STAMP_LEFT_MM, STAMP_TOP_MM, STAMP_WIDTH_MM,
    TABLE_TOP_MM, TITLE_SIZE, TOTAL_HEIGHT_MM, stamp)

from ..models.notice_mixin import SN_DELIVERY_NOTICE_PRN_ROWS

# Item rows of the sheet: one band carries four materials with the larger type,
# the count the seal above the names of the form leaves room for.
ITEM_ROWS = SN_DELIVERY_NOTICE_PRN_ROWS

# Bands of the sheet, in millimetres from the top of the form: the grid of the
# delivery sheet, so both forms sit on the same paper the same way.
TITLE_MM = 2
META_MM = 12
NOTE_MM = 19

LOGO_LEFT_MM = 5
LOGO_TOP_MM = 2
LOGO_WIDTH_MM = 42
LOGO_HEIGHT_MM = 11

META_DATE_MM = 95
META_NUMBER_MM = 140
# The four names of the form stay left of the seal, which is stamped over the
# lower right corner of every band.
SIGNATURE_COLUMNS_MM = (5, 48, 92, 124)

COLUMNS = (
    (0.05, 'No.'),
    (0.16, 'Product Code'),
    (0.24, 'Product Name'),
    (0.19, 'Specification Model'),
    (0.06, 'Unit'),
    (0.10, 'Quantity'),
    (0.20, 'Remark'),
)
TOTAL_QUANTITY_COLUMN = 5


def _date_text(value):
    """Date of the sheet as the paper forms write it: 2026/11/6."""
    return value.strftime('%Y/%m/%d') if value else ''


def _draw_band(notice, rows, is_last, page, page_count, translate):
    """Draw one 135 mm band of the consolidated delivery note."""
    sheet = Sheet(BAND_MM_135, PRINTABLE_MM_135, title_size=TITLE_SIZE,
                  body_size=BODY_SIZE, small_size=SMALL_SIZE)

    company = notice.company_id
    sheet.logo(LOGO_LEFT_MM, LOGO_TOP_MM, company.logo,
               LOGO_WIDTH_MM, LOGO_HEIGHT_MM)
    sheet.title(translate('Sales Delivery'))
    # Page count of the sheet at the top right, where the paper form writes it.
    sheet.draw.text((sheet.right, mm(1.5)),
                    '%s %d / %d' % (translate('Page'), page, page_count),
                    font=sheet.small_font, fill=INK, anchor='ra')

    customer = notice.partner_id.display_name or ''
    customer_text = '%s%s' % (translate('Customer:'), customer)
    sheet.text(5, META_MM,
               fit_text(sheet.draw, customer_text, sheet.body_font,
                        mm(META_DATE_MM - 8 - 5)),
               anchor='la')
    sheet.text(META_DATE_MM, META_MM,
               '%s%s' % (translate('Date:'),
                         _date_text(notice.date_delivery)))
    number_text = '%s%s' % (translate('Delivery Note No.:'), notice.name or '')
    sheet.text(META_NUMBER_MM, META_MM,
               fit_text(sheet.draw, number_text, sheet.body_font,
                        sheet.right - mm(META_NUMBER_MM)),
               anchor='la')
    note_text = '%s%s' % (translate('Remark:'), notice._sn_get_remark())
    sheet.text(5, NOTE_MM,
               fit_text(sheet.draw, note_text, sheet.small_font,
                        sheet.right - sheet.left),
               text_font=sheet.small_font, anchor='la')

    values = [(
        row['sequence'],
        row['product_code'],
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
        # The total row spans the columns up to the quantity and keeps the rules
        # of the quantity and the remark columns, as on the paper form.
        for column in (TOTAL_QUANTITY_COLUMN, TOTAL_QUANTITY_COLUMN + 1):
            x = bounds[column]
            sheet.draw.line([(x, geometry['body_bottom']),
                             (x, geometry['table_bottom'])],
                            fill=INK, width=rule(HORIZONTAL_DPI))
        sheet.draw.text((sheet.left + mm(CELL_PADDING_MM), total_y),
                        translate('Total:'), font=sheet.body_font, fill=INK,
                        anchor='lm')
        sheet.draw.text(
            ((bounds[TOTAL_QUANTITY_COLUMN]
              + bounds[TOTAL_QUANTITY_COLUMN + 1]) // 2, total_y),
            notice._sn_get_prn_total(),
            font=sheet.body_font, fill=INK, anchor='mm')

    # Physical issue seal of the company, stamped over the lower right corner of
    # every band of the notice.
    sheet.mark(STAMP_LEFT_MM, STAMP_TOP_MM, stamp(),
               STAMP_WIDTH_MM, STAMP_HEIGHT_MM)

    # The four names of the paper form: the maker, the keeper who picked the
    # goods, the picker who carries them and the approver of the notice.
    sign_y = mm(SIGNATURE_MM)
    maker_left, keeper_left, picker_left, approver_left = (
        mm(value) for value in SIGNATURE_COLUMNS_MM)
    sheet.draw.text((maker_left, sign_y),
                    '%s%s' % (translate('Prepared by:'),
                              notice._sn_get_prn_maker()),
                    font=sheet.body_font, fill=INK, anchor='la')
    sheet.draw.text((keeper_left, sign_y),
                    '%s%s' % (translate('Warehouse:'),
                              notice._sn_get_keeper_name()),
                    font=sheet.body_font, fill=INK, anchor='la')
    sheet.draw.text((picker_left, sign_y),
                    translate('Picked by:'),
                    font=sheet.body_font, fill=INK, anchor='la')
    sheet.draw.text((approver_left, sign_y),
                    '%s%s' % (translate('Approved by:'),
                              notice._sn_get_prn_approver()),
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
            image = _draw_band(notice, rows, page == count, page, count,
                               translate)
            image = colour_image(image, notice.company_id.logo,
                                 LOGO_LEFT_MM, LOGO_TOP_MM,
                                 LOGO_WIDTH_MM, LOGO_HEIGHT_MM)
            image = colour_image(image, stamp(), STAMP_LEFT_MM,
                                 STAMP_TOP_MM, STAMP_WIDTH_MM,
                                 STAMP_HEIGHT_MM)
            uris.append(data_uri(image))
    return uris
