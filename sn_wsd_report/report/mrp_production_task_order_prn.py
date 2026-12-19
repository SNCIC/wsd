"""ESC/P dot-matrix output of the production task order sheet.

The sheet keeps the content and the layout of the production task order: the
workshop, the document date and the document number over the item table, the
product row, the remark row filled with the print remark of the order, and the
three signature fields under the table. One 135 mm band of the 241 mm
continuous form carries one task order, the same form and printer as the
material issue sheets, so the bands of a batch follow the perforation.

The sheet is drawn on the 360 dpi grid of the shared dot-matrix engine and
handed over as ESC/P graphics by ``stream``: the paper of the LQ-630KII only
reaches the top PRINTABLE_MM_135 of the band, so every line stays above it.
"""
from odoo import fields

from odoo.addons.sn_wsd_prn.escp import (
    BAND_MM_135, CELL_PADDING_MM, HORIZONTAL_DPI, INK, PRINTABLE_MM_135,
    Sheet, VERTICAL_DPI, data_uri, mm, rule, stream, wrap_text)

TITLE_MM = 2
META_MM = 12
TABLE_TOP_MM = 20
HEAD_HEIGHT_MM = 6.5
ITEM_HEIGHT_MM = 9.5
NOTE_HEIGHT_MM = 14
FOOTER_MM = 54

META_DEPARTMENT_MM = 5
META_DATE_MM = 75
META_NUMBER_MM = 140

FOOTER_ISSUED_MM = 5
FOOTER_PRINTED_MM = 80
FOOTER_PREPARED_MM = 150

# Shares of the item table: the seven columns of the paper form. The
# specification keeps the widest share because its values wrap over two lines.
COLUMNS = (
    (0.15, 'Material Code'),
    (0.17, 'Product Name'),
    (0.24, 'Specification'),
    (0.07, 'Unit'),
    (0.11, 'Production Qty'),
    (0.13, 'Work Start Date'),
    (0.13, 'Completion Date'),
)


def _date(record, value, date_format='%Y-%m-%d'):
    """Date of the sheet in the time zone of the user who prints it."""
    if not value:
        return ''
    return fields.Datetime.context_timestamp(record, value).strftime(
        date_format)


def _draw_note_row(sheet, bounds, top, height_mm, note, translate):
    """Draw the remark row under the item table across all seven columns.

    The remark row of the paper form is one open box with the label in its
    first cell, which the item table primitive cannot draw as its cells keep
    their own columns: the box is ruled here from the borders the table already
    drew, and the print remark of the order wraps inside the open space.
    """
    bottom = top + mm(height_mm)
    left, right = bounds[0], bounds[-1]
    split = bounds[1]
    for x in (left, right):
        sheet.draw.line([(x, top), (x, bottom)], fill=INK,
                        width=rule(HORIZONTAL_DPI))
    sheet.draw.line([(split, top), (split, bottom)], fill=INK,
                    width=rule(HORIZONTAL_DPI))
    sheet.draw.line([(left, bottom), (right, bottom)], fill=INK,
                    width=rule(VERTICAL_DPI))
    sheet.draw.text(((left + split) // 2, (top + bottom) // 2),
                    translate('Remark'), font=sheet.body_font, fill=INK,
                    anchor='mm')
    if note:
        step = int(round(sheet.body_font.size * 1.2))
        lines = wrap_text(
            sheet.draw, note, sheet.body_font,
            right - split - 2 * mm(CELL_PADDING_MM),
            max(1, (mm(height_mm) - 2 * mm(CELL_PADDING_MM)) // step))
        for index, line in enumerate(lines):
            sheet.draw.text(
                (split + mm(CELL_PADDING_MM),
                 top + mm(CELL_PADDING_MM) + index * step),
                line, font=sheet.body_font, fill=INK, anchor='la')


def _draw_band(record, translate):
    """Draw the 135 mm band of the production task order."""
    sheet = Sheet(BAND_MM_135, PRINTABLE_MM_135)
    sheet.title(translate('Production Task Order'), TITLE_MM)

    sheet.text(META_DEPARTMENT_MM, META_MM, '%s%s' % (
        translate('Workshop:'), record.picking_type_id.name or ''))
    sheet.text(META_DATE_MM, META_MM, '%s%s' % (
        translate('Document Date:'),
        _date(record, record.create_date, '%Y/%m/%d')))
    sheet.text(META_NUMBER_MM, META_MM, '%s%s' % (
        translate('Document No.:'), record.name or ''))

    product = record.product_id
    values = [(
        product.default_code or '',
        product.name or '',
        product.material_specification or '',
        record.product_uom_id.name or '',
        record._sn_prn_number(record.product_qty),
        _date(record, record.date_start),
        _date(record, record.mes_planned_date_finished
              or record.date_finished),
    )]
    columns = tuple((share, translate(label)) for share, label in COLUMNS)
    geometry = sheet.table(
        TABLE_TOP_MM, HEAD_HEIGHT_MM, ITEM_HEIGHT_MM, columns, values)
    _draw_note_row(
        sheet, geometry['bounds'], geometry['body_bottom'], NOTE_HEIGHT_MM,
        record.sn_prn_note, translate)

    printed_at = fields.Datetime.context_timestamp(
        record, fields.Datetime.now()).strftime('%Y-%m-%d %H:%M')
    sheet.text(FOOTER_ISSUED_MM, FOOTER_MM, '%s%s' % (
        translate('Issued By:'), record.user_id.name or ''))
    sheet.text(FOOTER_PRINTED_MM, FOOTER_MM, '%s%s' % (
        translate('Printed At:'), printed_at))
    sheet.text(FOOTER_PREPARED_MM, FOOTER_MM, '%s%s' % (
        translate('Prepared By:'), record.create_uid.name or ''))
    return sheet.band()


def render_task_orders(records):
    """ESC/P bytes of the task order sheets of `records`."""
    translate = records.env._
    records._sn_prn_next_print_count()
    bands = [_draw_band(record, translate) for record in records]
    return stream(bands, PRINTABLE_MM_135, 'production task order')


def preview_task_orders(records):
    """Rasters of the task order sheets, for the QWeb preview page."""
    translate = records.env._
    return [data_uri(_draw_band(record, translate)) for record in records]
