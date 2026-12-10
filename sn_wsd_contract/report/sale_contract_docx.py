"""Word output of the sales contracts.

The document repeats the printed A4 contract of ``sale_contract_templates.xml``
with the real page geometry (A4, 8 mm margins, SimSun 10.5 pt), so that the
sales team can retype a value, print the file and sign it. Every label is an
English message translated with the language of the user, like the labels of
the printed contract.

The document is streamed by ``controllers/contract_docx.py`` on request of the
button of the sale order; it is not a report action, so it does not depend on
the report machinery of the other modules.
"""

import io

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt

FONT_NAME = 'SimSun'
BODY_SIZE = 10.5
TITLE_SIZE = 20
TITLE_LETTER_SPACING_PT = 8
FOOTER_SIZE = 9
MARGIN_MM = 8
CONTENT_WIDTH_MM = 210 - 2 * MARGIN_MM
LOGO_HEIGHT_MM = 12
TWIPS_PER_MM = 1440 / 25.4

# Columns of the head, of the parties block and of the products table, in
# millimetres, following the proportions of the QWeb template.
HEADER_COLUMNS = (60.0, 74.0, 60.0)
PARTY_COLUMNS = (58.2, 48.5, 87.3)

# Labels of the three columns of a party row: (label, value key, bold value).
# The middle column of each row stays empty, as in the printed contract.
PARTY_ROWS = (
    (('Signing Date:', 'signing_date', False),
     ('Signing Place:', 'signing_location', False),
     ('Contract No.:', 'contract_number', False)),
    (('Supplier:', 'seller_name', True), None,
     ('Customer:', 'customer_name', True)),
    (('Address:', 'seller_address', False), None,
     ('Address:', 'customer_address', False)),
    (('Phone:', 'seller_phone', False), None,
     ('Phone:', 'customer_phone', False)),
    (('Email:', 'seller_email', False), None,
     ('Email:', 'customer_email', False)),
    (('Bank:', 'seller_bank', False), None,
     ('Bank:', 'customer_bank', False)),
    (('Account:', 'seller_account', False), None,
     ('Account:', 'customer_account', False)),
)

# Columns of the products table: (value key, header lines, alignment, width).
# The widths are the proportions of the QWeb template and are scaled to the
# width of the sheet, so that the table stays aligned when the tax rate or the
# untaxed price column is switched off on the contract template.
PRODUCT_COLUMNS_START = (
    ('index', ('No.',), 'center', 10.0),
    ('name', ('Product Name',), 'left', 36.0),
    ('specification', ('Specification',), 'left', 36.0),
    ('unit', ('Unit',), 'center', 12.0),
    ('quantity', ('Quantity',), 'center', 18.0),
)
PRODUCT_COLUMNS_OPTIONAL = (
    ('price_excluded', ('Unit Price (excl. tax)',), 'center', 22.0,
     'show_tax_excluded_price'),
    ('tax_rate', ('Tax Rate',), 'center', 12.0, 'show_tax_rate'),
)
PRODUCT_COLUMNS_END = (
    ('price_included', ('Unit Price (incl. tax)',), 'center', 22.0),
    ('amount', ('Amount', '(incl. tax)'), 'center', 26.0),
)

# Run properties that follow the letter spacing in the schema: it has to be
# inserted before them, otherwise Word ignores the whole run properties block.
SPACING_SUCCESSORS = (
    'w:w', 'w:kern', 'w:position', 'w:sz', 'w:szCs', 'w:highlight', 'w:u',
    'w:effect', 'w:bdr', 'w:shd', 'w:fitText', 'w:vertAlign', 'w:rtl', 'w:cs',
    'w:em', 'w:lang', 'w:eastAsianLayout', 'w:specVanish', 'w:oMath',
)

ALIGNMENTS = {
    'left': WD_ALIGN_PARAGRAPH.LEFT,
    'center': WD_ALIGN_PARAGRAPH.CENTER,
    'right': WD_ALIGN_PARAGRAPH.RIGHT,
}


def build_sale_contract_docx(orders):
    """Return the .docx bytes of the sales contracts of `orders`."""
    translate = orders.env._
    values_list = [contract_values(order, translate) for order in orders]
    document = Document()
    _setup_page(document)
    _add_footer(document.sections[0], translate)
    for index, values in enumerate(values_list):
        if index:
            document.add_page_break()
        _add_contract(document, values, translate)
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def contract_values(order, translate):
    """Return the values the contract of `order` is built from."""
    order.ensure_one()
    company = order.company_id
    seller = company.partner_id
    customer = order.partner_id
    template = order._get_contract_template()
    seller_bank = order._contract_first_bank(seller)
    customer_bank = order._contract_first_bank(customer)
    lines = []
    for index, line in enumerate(order._get_contract_lines(), start=1):
        lines.append({
            'index': index,
            'name': line.product_name or line.name or '',
            'specification': line.material_specification or '',
            'unit': line.product_uom_id.name or '',
            'quantity': order._format_contract_quantity(line.product_uom_qty),
            'price_excluded': order._format_contract_unit_price(
                order._contract_unit_price_tax_excluded(line)),
            'tax_rate': order._contract_tax_rates(line),
            'price_included': order._format_contract_unit_price(
                order._contract_unit_price_tax_included(line)),
            'amount': order._format_contract_amount(line.price_total),
        })
    return {
        'title': template.title or translate('Sales Contract'),
        'intro': template.intro or '',
        'template': template,
        'signing_date': order._format_contract_date(
            order.signing_date or order.date_order),
        'signing_location': order.signing_location or '',
        'contract_number': order.contract_number or order.name,
        'company_name': company.display_name,
        'logo': company.logo,
        'seller_name': seller.name,
        'customer_name': customer.name,
        'seller_address': order._get_contract_address(seller),
        'customer_address': order._get_contract_address(customer),
        'seller_phone': seller.phone or '',
        'customer_phone': customer.phone or '',
        'seller_email': seller.email or '',
        'customer_email': customer.email or '',
        'seller_bank': seller_bank.bank_id.name if seller_bank.bank_id else '',
        'customer_bank': customer_bank.bank_id.name if customer_bank.bank_id else '',
        'seller_account': seller_bank.acc_number or '',
        'customer_account': customer_bank.acc_number or '',
        'lines': lines,
        'totals': _totals(order, translate),
        'clauses': [(clause.name, clause.content or '')
                    for clause in template.clause_ids],
    }


def _totals(order, translate):
    """Rows below the products: (label, amount in words, amount)."""
    return (
        (translate('Untaxed Amount'), order.amount_untaxed_chinese,
         order._format_contract_yuan(order.amount_untaxed)),
        (translate('Tax Amount'), order.amount_tax_chinese,
         order._format_contract_yuan(order.amount_tax)),
        (translate('Total Amount (incl. tax)'), order.amount_total_chinese,
         order._format_contract_total(order.amount_total)),
    )


def _product_columns(template):
    """Columns of the products table, scaled to the width of the sheet."""
    columns = list(PRODUCT_COLUMNS_START)
    for key, labels, align, width, switch in PRODUCT_COLUMNS_OPTIONAL:
        if getattr(template, switch):
            columns.append((key, labels, align, width))
    columns.extend(PRODUCT_COLUMNS_END)
    total_width = sum(column[3] for column in columns)
    scale = CONTENT_WIDTH_MM / total_width
    return [(key, labels, align, width * scale)
            for key, labels, align, width in columns]


def _add_contract(document, values, translate):
    _add_heading(document, values)
    # Word joins two tables that follow each other without a paragraph between
    # them: the narrow spacer keeps the head and the parties block apart.
    _spacer(document)
    _add_parties(document, values, translate)
    if values['intro']:
        _write(_paragraph(document, line_spacing=1.3), values['intro'])
    _write(_paragraph(document, space_before=4), translate(
        '1. Sales Product Details'), bold=True)
    _add_product_table(document, values, translate)
    _add_clauses(document, values)
    _add_signatures(document, values, translate)


def _add_heading(document, values):
    """Company mark on the left, contract title in the middle."""
    table = document.add_table(rows=1, cols=len(HEADER_COLUMNS))
    _set_table_grid(table, HEADER_COLUMNS)
    logo_cell, title_cell, _unused = table.rows[0].cells
    logo_cell.vertical_alignment = WD_ALIGN_VERTICAL.BOTTOM
    mark_paragraph = _cell_paragraph(logo_cell)
    if values['logo']:
        try:
            mark_paragraph.add_run().add_picture(
                io.BytesIO(values['logo']), height=Mm(LOGO_HEIGHT_MM))
        except Exception:  # noqa: BLE001 - python-docx only reads raster images
            # A PDF or a vector logo cannot be embedded: fall back on the name.
            _write(mark_paragraph, values['company_name'], bold=True, size=15)
    else:
        _write(mark_paragraph, values['company_name'], bold=True, size=15)

    title_paragraph = _cell_paragraph(title_cell, align='center')
    title_run = _write(title_paragraph, values['title'],
                       bold=True, size=TITLE_SIZE)
    title_run._element.get_or_add_rPr().insert_element_before(
        _run_spacing(TITLE_LETTER_SPACING_PT), *SPACING_SUCCESSORS)


def _add_parties(document, values, translate):
    """Dates, contract number, both companies and their contact details."""
    table = document.add_table(rows=len(PARTY_ROWS), cols=len(PARTY_COLUMNS))
    _set_table_grid(table, PARTY_COLUMNS)
    for row, columns in zip(table.rows, PARTY_ROWS):
        for cell, column in zip(row.cells, columns):
            if column is None:
                continue
            label, key, bold_value = column
            _set_cell(cell, translate(label), values[key], bold_label=True,
                      bold_value=bold_value)


def _add_product_table(document, values, translate):
    """Products of the order and the totals rows below them."""
    columns = _product_columns(values['template'])
    table = document.add_table(rows=1, cols=len(columns))
    table.style = 'Table Grid'
    _set_table_grid(table, [width for _key, _labels, _align, width in columns])
    _set_cell_margins(table)

    for cell, (_key, labels, _align, _width) in zip(table.rows[0].cells,
                                                    columns):
        _set_cell(cell, translate(labels[0]), bold_label=True, align='center')
        for label in labels[1:]:
            _write(_add_cell_paragraph(cell, align='center'), translate(label),
                   bold=True)

    for line in values['lines']:
        cells = table.add_row().cells
        for cell, (key, _labels, align, _width) in zip(cells, columns):
            _set_cell(cell, line[key], align=align)

    last = len(columns) - 1
    for label, text, amount in values['totals']:
        cells = table.add_row().cells
        # The label spans the leading columns, the amount in words the columns
        # up to the amount one, like the footer of the QWeb template.
        _set_cell(cells[0].merge(cells[1]), label, bold_label=True)
        _set_cell(cells[2].merge(cells[last - 1]), text)
        _set_cell(cells[last], amount, align='center')


def _add_clauses(document, values):
    """Wording of the contract, read on its template."""
    for heading, content in values['clauses']:
        _write(_paragraph(document, space_before=4, keep_with_next=True),
               heading, bold=True)
        if content:
            _write(_paragraph(document, line_spacing=1.45), content)


def _add_signatures(document, values, translate):
    """Signature columns of the supplier and of the customer."""
    table = document.add_table(rows=1, cols=2)
    _set_table_grid(table, (CONTENT_WIDTH_MM / 2, CONTENT_WIDTH_MM / 2))
    for cell, label, name in (
            (table.rows[0].cells[0], translate('Supplier:'),
             values['seller_name']),
            (table.rows[0].cells[1], translate('Customer:'),
             values['customer_name'])):
        cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
        paragraph = _cell_paragraph(cell, space_before=6)
        _write(paragraph, label, bold=True)
        _write(paragraph, name)
        _write(paragraph, translate('(Seal)'))
        _write(_add_cell_paragraph(cell), translate('Authorized Representative:'))
        _add_cell_paragraph(cell)
        _write(_add_cell_paragraph(cell), translate('Date:'))


def _setup_page(document):
    """A4 portrait with the 8 mm margins of the paperformat of the report."""
    section = document.sections[0]
    section.orientation = WD_ORIENT.PORTRAIT
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.left_margin = Mm(MARGIN_MM)
    section.right_margin = Mm(MARGIN_MM)
    section.top_margin = Mm(MARGIN_MM)
    section.bottom_margin = Mm(MARGIN_MM)
    section.footer_distance = Mm(4)

    style = document.styles['Normal']
    style.font.name = FONT_NAME
    style.font.size = Pt(BODY_SIZE)
    _force_east_asia(style.element.get_or_add_rPr())
    style.paragraph_format.space_before = Pt(0)
    style.paragraph_format.space_after = Pt(1)
    style.paragraph_format.line_spacing = 1.15


def _add_footer(section, translate):
    """Centred page number, with the two Word page fields."""
    paragraph = section.footer.paragraphs[0]
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    label = translate('Page %s of %s')
    parts = label.split('%s')
    if len(parts) != 3:
        # Translators may drop a placeholder: keep the plain text then.
        _write(paragraph, label, size=FOOTER_SIZE)
        return
    _write(paragraph, parts[0], size=FOOTER_SIZE)
    _add_field(paragraph, 'PAGE')
    _write(paragraph, parts[1], size=FOOTER_SIZE)
    _add_field(paragraph, 'NUMPAGES')
    _write(paragraph, parts[2], size=FOOTER_SIZE)


def _add_field(paragraph, instruction):
    """Append a Word field (page number) to `paragraph`."""
    field = OxmlElement('w:fldSimple')
    field.set(qn('w:instr'), instruction)
    run = OxmlElement('w:r')
    run_properties = OxmlElement('w:rPr')
    run_properties.append(_fonts_element())
    size = OxmlElement('w:sz')
    size.set(qn('w:val'), str(int(FOOTER_SIZE * 2)))
    run_properties.append(size)
    run.append(run_properties)
    text = OxmlElement('w:t')
    text.text = '1'
    run.append(text)
    field.append(run)
    paragraph._p.append(field)


def _paragraph(container, align=None, space_before=0, space_after=1,
               line_spacing=1.15, keep_with_next=False):
    paragraph = container.add_paragraph()
    return _configure_paragraph(paragraph, align, space_before, space_after,
                                line_spacing, keep_with_next)


def _spacer(document):
    """Nearly empty paragraph of 4 points, used between two tables."""
    paragraph = _paragraph(document, space_after=0)
    paragraph.paragraph_format.line_spacing = Pt(4)
    return paragraph


def _configure_paragraph(paragraph, align=None, space_before=0, space_after=1,
                         line_spacing=1.15, keep_with_next=False):
    fmt = paragraph.paragraph_format
    fmt.space_before = Pt(space_before)
    fmt.space_after = Pt(space_after)
    fmt.line_spacing = line_spacing
    fmt.keep_with_next = keep_with_next
    if align is not None:
        paragraph.alignment = ALIGNMENTS[align]
    return paragraph


def _write(paragraph, text, bold=False, size=BODY_SIZE, underline=False):
    run = paragraph.add_run('' if text is None else str(text))
    run.font.name = FONT_NAME
    run.font.size = Pt(size)
    run.font.bold = bold
    run.underline = underline
    _force_east_asia(run._element.get_or_add_rPr())
    return run


def _cell_paragraph(cell, align=None, space_before=0, space_after=1,
                    line_spacing=1.1):
    """Write in the first paragraph of `cell`, dropping a previous content."""
    paragraph = cell.paragraphs[0]
    for run in list(paragraph.runs):
        run._element.getparent().remove(run._element)
    return _configure_paragraph(paragraph, align, space_before, space_after,
                                line_spacing)


def _add_cell_paragraph(cell, space_before=0, space_after=1, line_spacing=1.1,
                        align=None):
    """Append a paragraph to `cell`, keeping the ones already written."""
    return _configure_paragraph(cell.add_paragraph(), align, space_before,
                                space_after, line_spacing)


def _set_cell(cell, *parts, **kwargs):
    """Fill `cell` with the (text, is_bold) `parts` and align them.

    Merged cells keep the paragraphs of the cells they swallow: they are
    dropped so the text of the merge stays on a single line.
    """
    align = kwargs.pop('align', 'left')
    bold_label = kwargs.pop('bold_label', False)
    bold_value = kwargs.pop('bold_value', False)
    vertical_alignment = kwargs.pop('vertical_alignment',
                                    WD_ALIGN_VERTICAL.CENTER)
    if kwargs:
        raise TypeError('Unexpected arguments: %s' % ', '.join(kwargs))
    for paragraph in cell.paragraphs[1:]:
        paragraph._element.getparent().remove(paragraph._element)
    paragraph = _cell_paragraph(cell, align=align)
    for index, text in enumerate(parts):
        if index % 2:
            bold = bold_value
        else:
            bold = bold_label
        if text:
            _write(paragraph, text, bold=bold)
    cell.vertical_alignment = vertical_alignment
    return paragraph


def _set_table_grid(table, widths_mm):
    """Fix the width of the columns so Word keeps the printed proportions."""
    # ``autofit`` already writes the fixed ``w:tblLayout`` of the table.
    table.autofit = False
    grid = table._tbl.find(qn('w:tblGrid'))
    if grid is not None:
        for column, width in zip(grid.findall(qn('w:gridCol')), widths_mm):
            column.set(qn('w:w'), str(int(round(width * TWIPS_PER_MM))))
    for row in table.rows:
        for cell, width in zip(row.cells, widths_mm):
            cell.width = Mm(width)


def _set_cell_margins(table, twips=28):
    """Tighten the padding of the cells of the products table."""
    margins = OxmlElement('w:tblCellMar')
    for side in ('top', 'left', 'bottom', 'right'):
        margin = OxmlElement('w:%s' % side)
        margin.set(qn('w:w'), str(twips))
        margin.set(qn('w:type'), 'dxa')
        margins.append(margin)
    table._tbl.tblPr.insert_element_before(
        margins, 'w:tblLook', 'w:tblCaption', 'w:tblDescription',
        'w:tblPrChange')


def _run_spacing(points):
    """Letter spacing of the title, in twentieths of a point."""
    spacing = OxmlElement('w:spacing')
    spacing.set(qn('w:val'), str(int(points * 20)))
    return spacing


def _fonts_element():
    fonts = OxmlElement('w:rFonts')
    fonts.set(qn('w:ascii'), FONT_NAME)
    fonts.set(qn('w:hAnsi'), FONT_NAME)
    fonts.set(qn('w:eastAsia'), FONT_NAME)
    return fonts


def _force_east_asia(run_properties):
    """Point the East Asian font on `run_properties` at the Chinese face.

    Without it Word falls back on the theme font for the Chinese characters and
    the document no longer looks like the printed contract.
    """
    fonts = run_properties.get_or_add_rFonts()
    fonts.set(qn('w:ascii'), FONT_NAME)
    fonts.set(qn('w:hAnsi'), FONT_NAME)
    fonts.set(qn('w:eastAsia'), FONT_NAME)
