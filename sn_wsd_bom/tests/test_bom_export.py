# -*- coding: utf-8 -*-
"""Excel export of the BOM details list and of the BOM overview."""

import io

from openpyxl import load_workbook

from odoo.fields import Command
from odoo.tests import TransactionCase, tagged

from odoo.addons.sn_wsd_bom.models.bom_export import (
    BOM_DETAIL_EXPORT_URL,
    build_bom_detail_export,
    build_bom_overview_xlsx,
    get_bom_detail_columns,
    get_bom_overview_columns,
)


def _read_xlsx(data):
    workbook = load_workbook(io.BytesIO(data))
    return workbook.active


def _header_map(sheet, header_row):
    return {
        cell.value: cell.column - 1
        for cell in sheet[header_row]
        if cell.value is not None
    }


def _row_values(sheet, row_index, columns):
    return [
        sheet.cell(row=row_index, column=col + 1).value
        for col in range(len(columns))
    ]


@tagged('post_install', '-at_install')
class TestBomExport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uom = cls.env.ref('uom.product_uom_unit')
        cls.categ = cls.env['product.category'].create({
            'name': 'BOM Export Test Category',
        })
        cls.workshop = cls.env['sn.mrp.workshop'].create({
            'name': 'BOM Export Test Workshop',
            'code': 'BOM-EXP-WS',
        })
        cls.product = cls.env['product.product'].create({
            'name': 'BOM Export Finished',
            'default_code': 'BOMEXP-FG',
            'type': 'consu',
            'is_storable': True,
            'uom_id': cls.uom.id,
            'categ_id': cls.categ.id,
            'material_specification': 'Finished Spec',
            'x_board_side': 'double',
        })
        cls.component_a = cls.env['product.product'].create({
            'name': 'BOM Export Component A',
            'default_code': 'BOMEXP-CA',
            'type': 'consu',
            'is_storable': True,
            'uom_id': cls.uom.id,
            'categ_id': cls.categ.id,
            'material_specification': 'Component A Spec',
            'standard_price': 1.5,
        })
        cls.component_b = cls.env['product.product'].create({
            'name': 'BOM Export Component B',
            'default_code': 'BOMEXP-CB',
            'type': 'consu',
            'is_storable': True,
            'uom_id': cls.uom.id,
            'categ_id': cls.categ.id,
            'material_specification': 'Component B Spec',
        })
        cls.sub_product = cls.env['product.product'].create({
            'name': 'BOM Export Subassembly',
            'default_code': 'BOMEXP-SUB',
            'type': 'consu',
            'is_storable': True,
            'uom_id': cls.uom.id,
            'categ_id': cls.categ.id,
            'material_specification': 'Subassembly Spec',
        })
        cls.sub_bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.sub_product.product_tmpl_id.id,
            'product_qty': 1.0,
            'product_uom_id': cls.uom.id,
            'x_workshop_id': cls.workshop.id,
            'bom_line_ids': [Command.create({
                'product_id': cls.component_b.id,
                'product_uom_id': cls.uom.id,
                'qty_numerator': 1.0,
                'qty_denominator': 1,
                'sequence': 10,
            })],
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product.product_tmpl_id.id,
            'product_qty': 1.0,
            'product_uom_id': cls.uom.id,
            'x_workshop_id': cls.workshop.id,
            'bom_line_ids': [
                Command.create({
                    'product_id': cls.component_a.id,
                    'product_uom_id': cls.uom.id,
                    'qty_numerator': 2.0,
                    'qty_denominator': 1,
                    'sequence': 10,
                    'loss_rate': 5.0,
                    'x_board_side': 'top',
                    'x_advance_issue': True,
                    'remark': 'Line A',
                }),
                Command.create({
                    'product_id': cls.component_b.id,
                    'product_uom_id': cls.uom.id,
                    'qty_numerator': 1.0,
                    'qty_denominator': 2,
                    'sequence': 20,
                    'loss_rate': 0.0,
                    'x_board_side': 'bottom',
                    'x_advance_issue': False,
                    'remark': 'Line B',
                }),
                Command.create({
                    'product_id': cls.sub_product.id,
                    'product_uom_id': cls.uom.id,
                    'qty_numerator': 1.0,
                    'qty_denominator': 1,
                    'sequence': 30,
                }),
            ],
        })

    # ------------------------------------------------------------ detail list

    def test_detail_action_returns_download_url(self):
        line_model = self.env['mrp.bom.line']
        action = line_model.with_context(
            active_domain=[('bom_id', '=', self.bom.id)],
        ).action_export_xlsx()
        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertTrue(action['url'].startswith(BOM_DETAIL_EXPORT_URL))
        self.assertIn('domain=', action['url'])
        empty_action = line_model.with_context(
            active_domain=[],
        ).action_export_xlsx()
        self.assertEqual(empty_action['url'], BOM_DETAIL_EXPORT_URL)

    def test_detail_workbook_content(self):
        domain = [('bom_id', '=', self.bom.id)]
        data = build_bom_detail_export(self.env, domain)
        sheet = _read_xlsx(data)
        columns = get_bom_detail_columns(self.env)

        self.assertEqual(sheet.cell(row=1, column=1).value,
                         self.env._('BOM Details'))
        header = _header_map(sheet, 2)
        self.assertEqual(
            [sheet.cell(row=2, column=col + 1).value
             for col in range(len(columns))],
            [column['label'] for column in columns],
        )
        for label in ('Latest Unit Price', 'Cost Amount', 'Purchase Date'):
            self.assertNotIn(self.env._(label), header)

        rows = [
            _row_values(sheet, row_index, columns)
            for row_index in (3, 4, 5)
        ]
        self.assertEqual(rows[0][header[self.env._('Parent Product Code')]],
                         'BOMEXP-FG')
        self.assertEqual(rows[0][header[self.env._('Parent Product Name')]],
                         'BOM Export Finished')
        self.assertEqual(rows[1][header[self.env._('Parent Product Code')]],
                         None, 'parent cells are merged across the BOM')
        merged = [str(cell_range) for cell_range in sheet.merged_cells.ranges]
        self.assertIn('A3:A5', merged)

        self.assertEqual(rows[0][header[self.env._('Component Material Code')]],
                         'BOMEXP-CA')
        self.assertEqual(rows[0][header[self.env._('Component Material Name')]],
                         'BOM Export Component A')
        self.assertEqual(
            rows[0][header[self.env._('Component Specification')]],
            'Component A Spec')
        self.assertEqual(rows[0][header[self.env._('Numerator')]], 2.0)
        self.assertEqual(rows[0][header[self.env._('Denominator')]], 1)
        self.assertEqual(rows[0][header[self.env._('Quantity')]], 2.0)
        self.assertEqual(rows[0][header[self.env._('Loss Rate (%)')]], 5.0)
        self.assertEqual(rows[0][header[self.env._('Advance Issue')]],
                         self.env._('Yes'))
        # Whole numbers must not use the optional-decimal format, which
        # prints a trailing dot in Excel/WPS.
        self.assertEqual(
            sheet.cell(row=3, column=header[self.env._('Numerator')] + 1)
            .number_format, '#,##0')
        self.assertEqual(
            sheet.cell(row=3, column=header[self.env._('Quantity')] + 1)
            .number_format, '#,##0')
        self.assertEqual(
            sheet.cell(row=4, column=header[self.env._('Quantity')] + 1)
            .number_format, '#,##0.######')
        self.assertEqual(rows[1][header[self.env._('Component Material Code')]],
                         'BOMEXP-CB')
        self.assertEqual(rows[1][header[self.env._('Numerator')]], 1.0)
        self.assertEqual(rows[1][header[self.env._('Denominator')]], 2)
        self.assertEqual(rows[1][header[self.env._('Quantity')]], 0.5)
        self.assertEqual(rows[1][header[self.env._('Advance Issue')]],
                         self.env._('No'))

    # --------------------------------------------------------------- overview

    def test_overview_workbook_content(self):
        report_data = self.env[
            'report.mrp.report_bom_structure'].get_html(
                self.bom.id, 1.0, False)
        data = build_bom_overview_xlsx(
            self.env, report_data, quantity=1.0, mode='overview',
            warehouse_name='WH',
        )
        sheet = _read_xlsx(data)
        columns = get_bom_overview_columns(self.env, report_data, 'overview')

        self.assertEqual(sheet.cell(row=1, column=1).value,
                         self.env._('BoM Overview'))
        meta = sheet.cell(row=2, column=1).value
        self.assertIn('BOMEXP-FG', meta)
        self.assertIn(self.bom.code, meta)
        self.assertEqual(
            [sheet.cell(row=3, column=col + 1).value
             for col in range(len(columns))],
            [column['label'] for column in columns],
        )
        header = _header_map(sheet, 3)
        self.assertIn(self.env._('BOM Level'), header)
        for label in ('Cost', 'Unit Price', 'Purchase Date', 'Latest Unit Price',
                      'Cost Amount'):
            self.assertNotIn(self.env._(label), header)
        first_row = _row_values(sheet, 4, columns)
        self.assertEqual(first_row[header[self.env._('BOM Level')]], '0')
        self.assertEqual(
            first_row[header[self.env._('Material Code')]], 'BOMEXP-FG')
        self.assertEqual(
            first_row[header[self.env._('Product Name')]],
            'BOM Export Finished')

        component_row = _row_values(sheet, 5, columns)
        self.assertEqual(component_row[header[self.env._('BOM Level')]], '.1')
        self.assertEqual(
            component_row[header[self.env._('Material Code')]], 'BOMEXP-CA')
        self.assertEqual(component_row[header[self.env._('Numerator')]], 2.0)
        self.assertEqual(component_row[header[self.env._('Denominator')]], 1)
        self.assertEqual(component_row[header[self.env._('Quantity')]], 2.0)
        self.assertEqual(
            component_row[header[self.env._('Loss Rate (%)')]], 5.0)
        self.assertEqual(
            sheet.cell(row=5, column=header[self.env._('Numerator')] + 1)
            .number_format, '#,##0')
        self.assertEqual(
            sheet.cell(row=5, column=header[self.env._('Quantity')] + 1)
            .number_format, '#,##0')

        # the sub-assembly and its component are unfolded below it
        sub_row = _row_values(sheet, 7, columns)
        self.assertEqual(sub_row[header[self.env._('BOM Level')]], '.1')
        self.assertEqual(
            sub_row[header[self.env._('Material Code')]], 'BOMEXP-SUB')
        sub_component_row = _row_values(sheet, 8, columns)
        self.assertEqual(
            sub_component_row[header[self.env._('BOM Level')]], '..2')
        self.assertEqual(
            sub_component_row[header[self.env._('Material Code')]],
            'BOMEXP-CB')

    def test_overview_forecast_columns(self):
        report_data = self.env[
            'report.mrp.report_bom_structure'].get_html(
                self.bom.id, 1.0, False)
        data = build_bom_overview_xlsx(
            self.env, report_data, quantity=1.0, mode='forecast')
        sheet = _read_xlsx(data)
        header = _header_map(sheet, 3)
        self.assertIn(self.env._('Free to Use'), header)
        self.assertIn(self.env._('On Hand'), header)
        self.assertIn(self.env._('Status'), header)
        self.assertIn(self.env._('Route'), header)
