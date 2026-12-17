"""ESC/P dot-matrix output of the sales delivery.

One 135 mm band of the 241 mm continuous form per sheet, the pitch of the sale
order form: the delivery leaves with the order and is printed on the same paper.
Five materials are printed per band and the table keeps a fixed height whatever
the delivery carries, so a short delivery fills the form with empty rows instead
of closing its table higher up. A longer delivery continues on the next band.

The sheet follows the paper form the customer receives with the goods: the code,
the name, the specification, the unit and the quantity of every material, the
remark of the delivery under the customer line, and the four names the warehouse
fills in under the table (maker, keeper, picker and approver). The terms of the
delivery are printed on the sales billing sheet of the notice, not here.

The physical issue seal of the company is printed above the names, on the right
of the form: the paper form is stamped when the goods leave the warehouse, and
the band keeps the 40 x 30 mm the seal takes under the table.
"""
import functools
import os

from odoo.modules.module import get_module_path

from odoo.addons.sn_wsd_prn.escp import (
    BAND_MM_135, CELL_PADDING_MM, HORIZONTAL_DPI, INK, PRINTABLE_MM_135, Sheet,
    colour_image, data_uri, date_text, fit_text, mm, rule, stream)

# Item rows of the sheet: one band carries seven materials; the seal of the
# physical issue is stamped over the lower right of every band, as on the paper
# form.
ITEM_ROWS = 7

# Bands of the sheet, in millimetres from the top of the form. The printer
# already leaves 6 mm above the form, and the whole sheet has to end above
# PRINTABLE_MM_135.
TITLE_MM = 2
META_MM = 12
NOTE_MM = 19
TABLE_TOP_MM = 24
HEAD_HEIGHT_MM = 7
ITEM_HEIGHT_MM = 9
TOTAL_HEIGHT_MM = 7
SIGNATURE_MM = 107

# Type of the sheet: the paper form is read at the goods ramp, so the sheet is
# set larger than the other dot-matrix forms, and the item rows hold two lines
# of a wrapped value.
TITLE_SIZE = 96
BODY_SIZE = 52
SMALL_SIZE = 44

# Seal of the physical issue, stamped on every band over the lower right of the
# form: the size is the one the company stamps on the paper form.
STAMP_LEFT_MM = 157
STAMP_TOP_MM = 82
STAMP_WIDTH_MM = 40
STAMP_HEIGHT_MM = 30
STAMP_RESOURCE = 'static/src/img/physical_issue_stamp.png'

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


@functools.lru_cache(maxsize=None)
def stamp():
    """Raster of the physical issue seal, read once per process.

    The seal is an image of the module rather than a company field: it is the
    stamp of the printed form, the same for every delivery, and the renderer
    hands it to the sheet like the logo.
    """
    module_path = get_module_path('sn_wsd_sale') or ''
    path = os.path.join(module_path, *STAMP_RESOURCE.split('/'))
    if not os.path.exists(path):
        return None
    with open(path, 'rb') as stamp_file:
        return stamp_file.read()


def _draw_band(picking, rows, is_last, page, page_count, translate):
    """Draw one 135 mm band of the delivery on the drawing grid."""
    sheet = Sheet(BAND_MM_135, PRINTABLE_MM_135, title_size=TITLE_SIZE,
                  body_size=BODY_SIZE, small_size=SMALL_SIZE)

    company = picking.company_id
    sheet.logo(LOGO_LEFT_MM, LOGO_TOP_MM, company.logo,
               LOGO_WIDTH_MM, LOGO_HEIGHT_MM)
    sheet.title(translate('Sales Delivery'))
    # Page count of the sheet at the top right, where the paper form writes it.
    sheet.draw.text((sheet.right, mm(1.5)),
                    '%s %d / %d' % (translate('Page'), page, page_count),
                    font=sheet.small_font, fill=INK, anchor='ra')

    customer = picking.partner_id.display_name or ''
    customer_text = '%s%s' % (translate('Customer:'), customer)
    sheet.text(5, META_MM,
               fit_text(sheet.draw, customer_text, sheet.body_font,
                        mm(META_DATE_MM - 8 - 5)),
               anchor='la')
    sheet.text(META_DATE_MM, META_MM,
               '%s%s' % (translate('Date:'),
                         date_text(picking, picking.scheduled_date)))
    number_text = '%s%s' % (translate('Delivery Note No.:'), picking.name or '')
    sheet.text(META_NUMBER_MM, META_MM,
               fit_text(sheet.draw, number_text, sheet.body_font,
                        sheet.right - mm(META_NUMBER_MM)),
               anchor='la')
    note_text = '%s%s' % (translate('Remark:'),
                          picking._sn_get_sales_delivery_prn_note())
    sheet.text(5, NOTE_MM,
               fit_text(sheet.draw, note_text, sheet.small_font,
                        sheet.right - sheet.left),
               text_font=sheet.small_font, anchor='la')

    values = [(
        row['sequence'],
        row['product_code'],
        row['product_name'],
        row['material_specification'],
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
            picking._sn_get_sales_delivery_prn_total(),
            font=sheet.body_font, fill=INK, anchor='mm')

    # The physical issue seal of every band: the goods leave the warehouse with
    # every sheet of the delivery, so the seal is stamped on each of them, over
    # the lower right of the form. The preview pastes its own colour seal.
    sheet.mark(STAMP_LEFT_MM, STAMP_TOP_MM, stamp(),
               STAMP_WIDTH_MM, STAMP_HEIGHT_MM)

    # The four names of the paper form: the maker, the keeper who picked the
    # goods, the picker who carries them and the approver of the delivery.
    sign_y = mm(SIGNATURE_MM)
    maker_left, keeper_left, picker_left, approver_left = (
        mm(value) for value in SIGNATURE_COLUMNS_MM)
    sheet.draw.text((maker_left, sign_y),
                    '%s%s' % (translate('Prepared by:'),
                              picking._sn_get_sales_delivery_prn_maker()),
                    font=sheet.body_font, fill=INK, anchor='la')
    sheet.draw.text((keeper_left, sign_y),
                    '%s%s' % (translate('Warehouse:'),
                              picking._sn_get_sales_delivery_prn_keeper()),
                    font=sheet.body_font, fill=INK, anchor='la')
    sheet.draw.text((picker_left, sign_y),
                    '%s%s' % (translate('Picked by:'),
                              picking._sn_get_sales_delivery_prn_picker()),
                    font=sheet.body_font, fill=INK, anchor='la')
    sheet.draw.text((approver_left, sign_y),
                    '%s%s' % (translate('Approved by:'),
                              picking._sn_get_sales_delivery_prn_approver()),
                    font=sheet.body_font, fill=INK, anchor='la')

    return sheet.band()


def _bands(pickings):
    """Bands of the sheets of `pickings`, one per form of the continuous paper."""
    translate = pickings.env._
    bands = []
    for picking in pickings:
        pages = picking._sn_get_sales_delivery_prn_pages()
        for page, rows in enumerate(pages, start=1):
            bands.append(_draw_band(picking, rows, page == len(pages), page,
                                    len(pages), translate))
    return bands


def render_sales_deliveries(pickings):
    """ESC/P bytes of the sales delivery sheets of `pickings`."""
    return stream(_bands(pickings), PRINTABLE_MM_135, 'sales delivery')


def preview_sales_deliveries(pickings):
    """Previews of the sales delivery sheets, for the QWeb report.

    The sheet is grey as on the dot-matrix printer, but the logo and the seal
    keep their colours: the preview is read on a screen, where a grey mark
    reads as the one the printer puts on the paper.
    """
    translate = pickings.env._
    uris = []
    for picking in pickings:
        pages = picking._sn_get_sales_delivery_prn_pages()
        count = len(pages)
        for page, rows in enumerate(pages, start=1):
            image = _draw_band(picking, rows, page == count, page, count,
                               translate)
            image = colour_image(image, picking.company_id.logo,
                                 LOGO_LEFT_MM, LOGO_TOP_MM,
                                 LOGO_WIDTH_MM, LOGO_HEIGHT_MM)
            image = colour_image(image, stamp(), STAMP_LEFT_MM,
                                 STAMP_TOP_MM, STAMP_WIDTH_MM,
                                 STAMP_HEIGHT_MM)
            uris.append(data_uri(image))
    return uris
