# Part of Odoo. See LICENSE file for full copyright and licensing details.

import base64
import io

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_smt.models.mes_smt_slot_import import build_slot_template_bytes


def _xlsx_bytes(rows):
    from openpyxl import Workbook
    workbook = Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


@tagged('post_install', '-at_install')
class TestMesSmtSlotImport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pcba = cls.env['product.product'].create({
            'name': 'Slot Import PCBA',
            'type': 'consu',
            'is_storable': True,
        })
        cls.cap = cls.env['product.product'].create({
            'name': '0603 100nF',
            'default_code': 'R-100NF',
            'type': 'consu',
            'is_storable': True,
        })
        cls.cap_alt = cls.env['product.product'].create({
            'name': '0603 100nF Alt',
            'default_code': 'R-100NF-B',
            'type': 'consu',
            'is_storable': True,
        })
        cls.resistor = cls.env['product.product'].create({
            'name': '0603 10K',
            'default_code': 'R-10K',
            'type': 'consu',
            'is_storable': True,
        })
        cls.program = cls.env['mes.smt.program'].create({
            'name': 'Slot Import Program',
            'code': 'PRG-SLOTIMP',
            'version': '1.0',
            'product_id': cls.pcba.id,
        })
        cls.Wizard = cls.env['mes.smt.slot.import.wizard']

    def _wizard(self, data, file_name, mode='replace'):
        return self.Wizard.create({
            'program_id': self.program.id,
            'import_mode': mode,
            'file': base64.b64encode(data).decode(),
            'file_name': file_name,
        })

    # ------------------------------------------------------------------ xlsx

    def test_import_replace_xlsx(self):
        wizard = self._wizard(_xlsx_bytes([
            ['SMT 飞达站位程序'],              # title row, must be skipped
            ['站位', '飞达类型', '料号', '替代料', '位号', '用量'],
            ['01', '8mm', 'R-100NF', 'R-100NF-B', 'C1-C4', 4],
            ['02', '12mm', 'R-10K', '', 'R5', 1],
            [],                                 # trailing empty row
        ]), 'slots.xlsx')
        report = wizard.action_parse()
        self.assertEqual(report['res_id'], wizard.id)
        self.assertIn('2 slot(s)', wizard.report_html)

        wizard.action_import()
        slots = self.program.slot_ids
        self.assertEqual(len(slots), 2)
        slot1 = slots.filtered(lambda s: s.slot_no == '01')
        self.assertEqual(slot1.product_id, self.cap)
        self.assertEqual(slot1.feeder_type, '8mm')
        self.assertEqual(slot1.substitute_product_ids, self.cap_alt)
        self.assertEqual(slot1.designators, 'C1-C4')
        self.assertEqual(slot1.qty_per_board, 4.0)
        slot2 = slots.filtered(lambda s: s.slot_no == '02')
        self.assertEqual(slot2.qty_per_board, 1.0)
        self.assertFalse(slot2.substitute_product_ids)

        # A second replace import rebuilds the table from scratch
        self._wizard(_xlsx_bytes([
            ['槽位', '物料编码', '数量'],
            ['01', 'R-10K', 2],
        ]), 'slots2.xlsx').action_import()
        self.assertEqual(len(self.program.slot_ids), 1)
        self.assertEqual(self.program.slot_ids.product_id, self.resistor)
        self.assertEqual(self.program.slot_ids.qty_per_board, 2.0)

    # ------------------------------------------------------------------- csv

    def test_import_merge_csv_gb18030(self):
        csv_text = '槽位,物料编码,数量\r\n01,R-100NF,3\r\n05,R-10K,\r\n'
        wizard = self._wizard(csv_text.encode('gb18030'), 'slots.csv', mode='merge')
        self.env['mes.smt.slot'].create({
            'program_id': self.program.id,
            'slot_no': '01',
            'product_id': self.cap.id,
            'qty_per_board': 99.0,
        })
        wizard.action_import()
        slots = {s.slot_no: s for s in self.program.slot_ids}
        self.assertEqual(set(slots), {'01', '05'})
        # existing slot 01 was updated in place
        self.assertEqual(slots['01'].qty_per_board, 3.0)
        # new slot 05 defaulted qty to 1.0
        self.assertEqual(slots['05'].qty_per_board, 1.0)
        self.assertEqual(slots['05'].product_id, self.resistor)

    # -------------------------------------------------------------- guards

    def test_unknown_product_blocked(self):
        wizard = self._wizard(_xlsx_bytes([
            ['站位', '料号'],
            ['01', 'R-DOES-NOT-EXIST'],
        ]), 'bad.xlsx')
        wizard.action_parse()
        self.assertIn('product not found', wizard.report_html)
        with self.assertRaises(UserError):
            wizard.action_import()

    def test_duplicate_slot_no_blocked(self):
        wizard = self._wizard(_xlsx_bytes([
            ['站位', '料号'],
            ['01', 'R-100NF'],
            ['01', 'R-10K'],
        ]), 'dup.xlsx')
        wizard.action_parse()
        self.assertIn('duplicate slot no.', wizard.report_html)
        with self.assertRaises(UserError):
            wizard.action_import()

    def test_header_not_found(self):
        wizard = self._wizard(_xlsx_bytes([
            ['hello', 'world'],
            ['01', 'R-100NF'],
        ]), 'noheader.xlsx')
        with self.assertRaises(UserError):
            wizard.action_parse()

    def test_active_program_guard(self):
        self.program.write({
            'slot_ids': [fields.Command.create({
                'slot_no': '01',
                'product_id': self.cap.id,
            })],
            'state': 'active',
        })
        wizard = self._wizard(_xlsx_bytes([
            ['站位', '料号'],
            ['02', 'R-10K'],
        ]), 'slots.xlsx')
        with self.assertRaises(UserError):
            wizard.action_import()

    def test_template_roundtrip(self):
        """The downloadable template must parse and import cleanly as-is."""
        wizard = self._wizard(build_slot_template_bytes(), 'template.xlsx')
        wizard.action_parse()
        self.assertNotIn('Import blocked', wizard.report_html)
        wizard.action_import()
        slots = {s.slot_no: s for s in self.program.slot_ids}
        self.assertEqual(set(slots), {'01', '02'})
        self.assertEqual(slots['01'].product_id, self.cap)
        self.assertEqual(slots['01'].substitute_product_ids, self.cap_alt)
        self.assertEqual(slots['01'].qty_per_board, 4.0)
        self.assertEqual(slots['02'].qty_per_board, 1.0)

    def test_open_wizard_from_program(self):
        action = self.program.action_open_slot_import()
        self.assertEqual(action['res_model'], 'mes.smt.slot.import.wizard')
        self.assertEqual(action['context']['default_program_id'], self.program.id)
        other = self.env['mes.smt.program'].create({
            'name': 'Other Program',
            'code': 'PRG-OTHER',
            'version': '1.0',
            'product_id': self.pcba.id,
        })
        with self.assertRaises(UserError):
            (self.program | other).action_open_slot_import()
