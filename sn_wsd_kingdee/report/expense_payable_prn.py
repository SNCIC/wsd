"""ESC/P dot-matrix output of the expense payable bill.

The expense sheet of the account, on one of two continuous forms of the 241 mm
paper: the small 93 mm form (three lines) or the large 135 mm form (eight
lines), so a batch of bills keeps the perforation. The price column is the tax included unit price and the amount
column the tax included total of the line, the way the account reads them.
"""
from odoo.tools import LazyTranslate

from odoo.addons.sn_wsd_prn.escp import (
    BAND_MM_93, BAND_MM_135, CELL_PADDING_MM, INK, PRINTABLE_MM_93,
    PRINTABLE_MM_135, Sheet, mm, stream)

_lt = LazyTranslate(__name__)

PAGE_MM = 2.5
COUNT_MM = 8
META_MM = 14
TABLE_TOP_MM = 20
HEAD_HEIGHT_MM = 6
TOTAL_HEIGHT_MM = 7
# Gap between the bottom of the table and the signature line.
SIGNATURE_GAP_MM = 5

META_DATE_MM = 90
META_NUMBER_MM = 150
SIGNATURE_COLUMNS_MM = (5, 80, 150)

# The two continuous forms the expense sheet prints on: the small 93 mm form
# carries three expense lines, the large 135 mm form eight. A longer bill
# continues on the next form.
PAPERS = {
    'small': {'band_mm': BAND_MM_93, 'printable_mm': PRINTABLE_MM_93,
              'rows': 3, 'row_mm': 9},
    'large': {'band_mm': BAND_MM_135, 'printable_mm': PRINTABLE_MM_135,
              'rows': 8, 'row_mm': 8.5},
}
DEFAULT_PAPER = 'large'

COLUMNS = (
    (0.13, _lt('Expense Code')),
    (0.15, _lt('Expense Name')),
    (0.06, _lt('Unit')),
    (0.09, _lt('Quantity')),
    (0.10, _lt('Price with Tax')),
    (0.07, _lt('Tax %')),
    (0.10, _lt('Amount')),
    (0.19, _lt('Remark')),
    (0.11, _lt('Used By')),
)
# Columns the quantity and the amount of the total row line up with.
TOTAL_QUANTITY_COLUMN = 3
TOTAL_AMOUNT_COLUMN = 6


def _draw_band(payable, rows, is_last, page, page_count, print_count,
               translate, paper):
    """Draw one band of the expense sheet on the form of `paper`."""
    sheet = Sheet(paper['band_mm'], paper['printable_mm'])

    company = payable.company_id
    sheet.title('%s  %s' % (company.name or '',
                            translate('Expense Invoice')))
    sheet.page_label(page, page_count, PAGE_MM)
    sheet.text(195, COUNT_MM, '%s %s' % (translate('Printed:'), print_count),
               anchor='ra')

    vendor = payable.partner_id.display_name or ''
    bill_date = payable.date.strftime('%Y-%m-%d') if payable.date else ''
    number = payable.kingdee_number or payable.name or ''
    sheet.text(5, META_MM, '%s%s' % (translate('Vendor:'), vendor))
    sheet.text(META_DATE_MM, META_MM,
               '%s%s' % (translate('Bill Date:'), bill_date))
    sheet.text(META_NUMBER_MM, META_MM,
               '%s%s' % (translate('Bill No.:'), number))

    values = [(
        row['code'],
        row['name'],
        row['uom'],
        row['quantity'],
        row['unit_price'],
        row['tax_rate'],
        row['amount'],
        row['note'],
        row['department'],
    ) for row in rows]
    values += sheet.blank_rows(len(COLUMNS), paper['rows'] - len(values))

    columns = tuple((share, translate(label)) for share, label in COLUMNS)
    geometry = sheet.table(
        TABLE_TOP_MM, HEAD_HEIGHT_MM, paper['row_mm'], columns, values,
        extra_height_mm=TOTAL_HEIGHT_MM if is_last else 0.0)

    if is_last:
        totals = payable._sn_get_expense_payable_prn_totals()
        bounds = geometry['bounds']
        total_y = (geometry['body_bottom'] + geometry['table_bottom']) // 2
        sheet.draw.text((sheet.left + mm(CELL_PADDING_MM), total_y),
                        translate('Total:'), font=sheet.body_font,
                        fill=INK, anchor='lm')
        for column, value in ((TOTAL_QUANTITY_COLUMN, totals['quantity']),
                              (TOTAL_AMOUNT_COLUMN, totals['amount'])):
            sheet.draw.text(
                (bounds[column + 1] - mm(CELL_PADDING_MM), total_y), value,
                font=sheet.body_font, fill=INK, anchor='rm')

    keeper_left, prepared_left, reviewer_left = (
        mm(value) for value in SIGNATURE_COLUMNS_MM)
    sign_y = (TABLE_TOP_MM + HEAD_HEIGHT_MM + paper['row_mm'] * paper['rows']
              + TOTAL_HEIGHT_MM + SIGNATURE_GAP_MM)
    sign_y = mm(sign_y)
    for left, label, name in (
            (keeper_left, translate('Keeper Signature:'),
             payable.sn_prn_keeper_id.name or ''),
            (prepared_left, translate('Prepared by:'),
             payable.create_uid.name or ''),
            (reviewer_left, translate('Approved by:'),
             payable.sn_prn_reviewer_id.name or '')):
        sheet.draw.text((left, sign_y), '%s%s' % (label, name),
                        font=sheet.body_font, fill=INK, anchor='la')

    return sheet.band()


def render_expense_payables(payables, paper=None):
    """ESC/P bytes of the expense sheets of `payables`.

    `paper` is ``'small'`` (93 mm form, three lines) or ``'large'`` (135 mm
    form, eight lines).
    """
    paper = PAPERS.get(paper) or PAPERS[DEFAULT_PAPER]
    translate = payables.env._
    counts = payables._sn_prn_next_print_count()
    bands = []
    for payable in payables:
        pages = payable._sn_get_expense_payable_prn_pages(paper['rows'])
        for page, rows in enumerate(pages, start=1):
            bands.append(_draw_band(
                payable, rows, page == len(pages), page, len(pages),
                counts[payable.id], translate, paper))
    return stream(bands, paper['printable_mm'], 'expense payable')
