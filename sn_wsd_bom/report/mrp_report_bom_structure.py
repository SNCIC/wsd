from odoo import api, models

from ..models.mrp_bom_line import fraction_from_qty

# First base64 character of the common image formats, used to give the PDF
# export the mime type of the embedded component pictures.
IMAGE_MIMETYPES = {
    '/': 'image/jpeg',
    'R': 'image/gif',
    'i': 'image/png',
    'P': 'image/svg+xml',
    'U': 'image/webp',
}


class ReportMrpReportBomStructure(models.AbstractModel):
    """Show the material specification and the usage fraction of the BoM lines.

    The overview and its PDF export render the same data, so the specification
    is carried by every BOM and component line. The column is only displayed
    when at least one line of the structure has a specification, the way the
    attachments column behaves.

    The usage of a component is expressed by the ERP as a numerator over a
    denominator, which is the source of the quantity. Both values are carried
    by every BOM and component line and shown as their own columns, right
    before the quantity they expand to.
    """

    _inherit = 'report.mrp.report_bom_structure'

    @api.model
    def get_html(self, bom_id=False, searchQty=1, searchVariant=False):
        res = super().get_html(bom_id, searchQty, searchVariant)
        res['has_specifications'] = self._has_specifications(res['lines'])
        return res

    @api.model
    def _get_pdf_doc(self, bom_id, data, quantity, product_variant_id=None):
        doc = super()._get_pdf_doc(bom_id, data, quantity, product_variant_id)
        doc['has_specifications'] = self._has_specifications(doc)
        doc['product_image_data'] = self._get_product_image_data_uri(doc.get('product'))
        return doc

    @api.model
    def _get_product_image_url(self, product):
        if not product:
            return ''
        return f'/web/image/product.product/{product.id}/image_128'

    @api.model
    def _get_product_image_data_uri(self, product):
        """Return the component picture as a data URI for the PDF export."""
        if not product:
            return ''
        image = product.with_context(bin_size=False, bin_size_image_128=False).image_128
        if not image:
            return ''
        encoded = image.decode('ascii') if isinstance(image, bytes) else image
        mimetype = IMAGE_MIMETYPES.get(encoded[:1], 'image/png')
        return f'data:{mimetype};base64,{encoded}'

    @api.model
    def _has_specifications(self, data):
        return bool(data.get('material_specification')) or any(
            self._has_specifications(component) for component in data.get('components', [])
        )

    @api.model
    def _get_bom_data(self, bom, warehouse, product=False, line_qty=False, bom_line=False, level=0,
                      parent_bom=False, parent_product=False, index=0, product_info=False,
                      ignore_stock=False, simulated_leaves_per_workcenter=False):
        res = super()._get_bom_data(
            bom, warehouse, product, line_qty, bom_line, level, parent_bom, parent_product,
            index, product_info, ignore_stock, simulated_leaves_per_workcenter,
        )
        bom_product = res.get('product') or bom.product_tmpl_id.product_variant_id
        res['material_specification'] = bom_product.product_tmpl_id.material_specification or ''
        # The overview shows the product name and the material code in two
        # separate columns: carry both, the parent only carries the combined
        # display name.
        res['product_name'] = bom_product.name or ''
        res['product_code'] = bom_product.default_code or ''
        res['product_image_url'] = self._get_product_image_url(bom_product)
        # The top-level product is not a component line and has no usage
        # fraction. A sub-BoM keeps the fraction of the line it is reached by.
        res['qty_numerator'] = bom_line.qty_numerator if bom_line else False
        res['qty_denominator'] = bom_line.qty_denominator if bom_line else False
        if not level:
            self._set_component_sequences(res, '1')
        return res

    @api.model
    def _set_component_sequences(self, data, sequence):
        """Number the BoM tree like a printed parts list.

        The product itself is 1, its components 1.1, 1.2, and the components
        of the sub-BoM reached by 1.1 are 1.1.1, 1.1.2. The numbers are given
        to the final component lists, so the lines merged by the overview keep
        a continuous numbering.
        """
        data['sn_sequence'] = sequence
        for ordinal, component in enumerate(data.get('components', []), start=1):
            self._set_component_sequences(component, f'{sequence}.{ordinal}')

    @api.model
    def _get_component_data(self, parent_bom, parent_product, warehouse, bom_line, line_quantity,
                            level, index, product_info, ignore_stock=False):
        res = super()._get_component_data(
            parent_bom, parent_product, warehouse, bom_line, line_quantity, level, index,
            product_info, ignore_stock,
        )
        res['material_specification'] = bom_line.product_id.material_specification or ''
        res['product_name'] = bom_line.product_id.name or ''
        res['product_code'] = bom_line.product_id.default_code or ''
        res['product_image_url'] = self._get_product_image_url(bom_line.product_id)
        res['qty_numerator'] = bom_line.qty_numerator
        res['qty_denominator'] = bom_line.qty_denominator
        res['loss_rate'] = getattr(bom_line, "loss_rate", 0.0) or 0.0
        return res

    @api.model
    def _get_bom_array_lines(self, data, level, unfolded_ids, unfolded, parent_unfolded=True):
        lines = super()._get_bom_array_lines(data, level, unfolded_ids, unfolded, parent_unfolded)
        self._set_line_specifications(lines, 0, data)
        self._set_line_fractions(lines, 0, data)
        self._set_line_sequences(lines, 0, data)
        self._set_line_images(lines, 0, data)
        return lines

    @api.model
    def _set_line_specifications(self, lines, position, data):
        """Copy the specification of each component on its flat PDF line.

        The parent builds one line per component, directly followed by the lines
        of the components of that sub-BOM, hence the cursor. The operations and
        byproducts rows are appended after the components and need no value.
        """
        for component in data.get('components', []):
            if position >= len(lines):
                return position
            lines[position]['material_specification'] = component.get('material_specification', '')
            lines[position]['loss_rate'] = component.get('loss_rate') or 0.0
            position += 1
            if component.get('components'):
                position = self._set_line_specifications(lines, position, component)
            position += self._extra_line_count(component)
        return position

    @api.model
    def _merge_components(self, component_1, component_2):
        """Recompute the usage fraction when two lines are merged.

        The overview merges the components sharing the same product and unit of
        measure and sums their quantity, so the fraction of the first line alone
        would not match the merged quantity any more.
        """
        super()._merge_components(component_1, component_2)
        if component_1.get('qty_numerator'):
            component_1['qty_numerator'], component_1['qty_denominator'] = fraction_from_qty(
                component_1['quantity'])

    @api.model
    def _set_line_fractions(self, lines, position, data):
        """Copy the usage fraction of each component on its flat PDF line.

        Same cursor rule as ``_set_line_specifications``: the parent builds one
        line per component, directly followed by the lines of the components of
        that sub-BOM. The operations and byproducts rows have no fraction.
        """
        for component in data.get('components', []):
            if position >= len(lines):
                return position
            lines[position]['qty_numerator'] = component.get('qty_numerator')
            lines[position]['qty_denominator'] = component.get('qty_denominator')
            position += 1
            if component.get('components'):
                position = self._set_line_fractions(lines, position, component)
            position += self._extra_line_count(component)
        return position

    @api.model
    def _set_line_sequences(self, lines, position, data):
        """Copy the hierarchy number of each component on its flat PDF line.

        Same cursor rule as the specification and fraction columns. The
        operations and byproducts rows of a sub-BoM stay unnumbered.
        """
        for component in data.get('components', []):
            if position >= len(lines):
                return position
            lines[position]['sn_sequence'] = component.get('sn_sequence', '')
            position += 1
            if component.get('components'):
                position = self._set_line_sequences(lines, position, component)
            position += self._extra_line_count(component)
        return position

    @api.model
    def _set_line_images(self, lines, position, data):
        """Copy the component picture on each flat PDF line.

        Same cursor rule as the specification and fraction columns. The
        operations and byproducts rows keep an empty picture cell.
        """
        for component in data.get('components', []):
            if position >= len(lines):
                return position
            lines[position]['image_data'] = self._get_product_image_data_uri(component.get('product'))
            position += 1
            if component.get('components'):
                position = self._set_line_images(lines, position, component)
            position += self._extra_line_count(component)
        return position

    @api.model
    def _extra_line_count(self, component):
        """Number of rows a sub-BoM adds after its own component rows.

        The overview appends one Operations heading plus one row per operation,
        then the same for the byproducts, once the components of the sub-BoM
        are listed.
        """
        count = 0
        if component.get('operations'):
            count += 1 + len(component['operations'])
        if component.get('byproducts'):
            count += 1 + len(component['byproducts'])
        return count
