from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestListColumnLayout(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        group_user = cls.env.ref('base.group_user')
        cls.user_alpha = cls.env['res.users'].create({
            'name': 'Layout Alpha',
            'login': 'layout_alpha',
            'email': 'layout_alpha@example.com',
            'group_ids': [Command.link(group_user.id)],
        })
        cls.user_beta = cls.env['res.users'].create({
            'name': 'Layout Beta',
            'login': 'layout_beta',
            'email': 'layout_beta@example.com',
            'group_ids': [Command.link(group_user.id)],
        })

    def test_01_create_and_select_private(self):
        Layout = self.env['sn.list.column.layout']
        layout_id = Layout.with_user(self.user_alpha).create_layout(
            'res.partner', 'My columns',
            {'order': ['name', 'email'], 'optional': ['phone']})
        data = Layout.with_user(self.user_alpha).get_layouts('res.partner')
        self.assertEqual(len(data['layouts']), 1)
        self.assertEqual(data['layouts'][0]['name'], 'My columns')
        self.assertFalse(data['layouts'][0]['shared'])
        self.assertTrue(data['layouts'][0]['mine'])
        self.assertFalse(data['selectedId'])
        # selecting it is personal
        Layout.with_user(self.user_alpha).select_layout(layout_id, 'res.partner')
        data = Layout.with_user(self.user_alpha).get_layouts('res.partner')
        self.assertEqual(data['selectedId'], layout_id)
        data_beta = Layout.with_user(self.user_beta).get_layouts('res.partner')
        self.assertFalse(data_beta['layouts'])
        self.assertFalse(data_beta['selectedId'])

    def test_02_selecting_another_replaces_selection(self):
        Layout = self.env['sn.list.column.layout']
        first = Layout.with_user(self.user_alpha).create_layout(
            'res.partner', 'First', {'order': ['name']})
        second = Layout.with_user(self.user_alpha).create_layout(
            'res.partner', 'Second', {'order': ['email']})
        Layout.with_user(self.user_alpha).select_layout(first, 'res.partner')
        Layout.with_user(self.user_alpha).select_layout(second, 'res.partner')
        data = Layout.with_user(self.user_alpha).get_layouts('res.partner')
        self.assertEqual(data['selectedId'], second)
        # clearing it
        Layout.with_user(self.user_alpha).select_layout(False, 'res.partner')
        data = Layout.with_user(self.user_alpha).get_layouts('res.partner')
        self.assertFalse(data['selectedId'])

    def test_03_share_and_private_round_trip(self):
        Layout = self.env['sn.list.column.layout']
        layout_id = Layout.with_user(self.user_alpha).create_layout(
            'res.partner', 'Shared view', {'optional': ['vat']})
        # private layouts are invisible to beta
        self.assertFalse(Layout.with_user(self.user_beta).get_layouts('res.partner')['layouts'])
        Layout.with_user(self.user_alpha).share_layout(layout_id, True)
        # shared ones are selectable by beta, independently
        data_beta = Layout.with_user(self.user_beta).get_layouts('res.partner')
        self.assertEqual(len(data_beta['layouts']), 1)
        self.assertTrue(data_beta['layouts'][0]['shared'])
        self.assertFalse(data_beta['layouts'][0]['mine'])
        Layout.with_user(self.user_beta).select_layout(layout_id, 'res.partner')
        # back to private: beta loses the option, and the selection
        Layout.with_user(self.user_alpha).share_layout(layout_id, False)
        self.assertFalse(Layout.with_user(self.user_beta).get_layouts('res.partner')['layouts'])
        self.assertFalse(Layout.with_user(self.user_beta).get_layouts('res.partner')['selectedId'])

    def test_04_save_layout_partial(self):
        Layout = self.env['sn.list.column.layout']
        layout_id = Layout.with_user(self.user_alpha).create_layout(
            'res.partner', 'Partial',
            {'order': ['name'], 'optional': ['email'], 'widths': {'name': 120}})
        Layout.browse(layout_id).save_layout({'optional': ['email', 'phone']})
        layout = Layout.browse(layout_id)
        self.assertEqual(layout.column_order, ['name'])
        self.assertEqual(layout.optional_active, ['email', 'phone'])
        self.assertEqual(layout.column_widths, {'name': 120})

    def test_05_delete_layout(self):
        Layout = self.env['sn.list.column.layout']
        layout_id = Layout.with_user(self.user_alpha).create_layout(
            'res.partner', 'Doomed', {'order': ['name']})
        Layout.with_user(self.user_alpha).select_layout(layout_id, 'res.partner')
        Layout.browse(layout_id).unlink()
        data = Layout.with_user(self.user_alpha).get_layouts('res.partner')
        self.assertFalse(data['layouts'])
        self.assertFalse(data['selectedId'])

    def test_06_layouts_scoped_by_view(self):
        Layout = self.env['sn.list.column.layout']
        view = self.env.ref('base.view_partner_tree')
        scoped = Layout.with_user(self.user_alpha).create_layout(
            'res.partner', 'Scoped', {'order': ['name']}, view_id=view.id)
        default = Layout.with_user(self.user_alpha).create_layout(
            'res.partner', 'Default', {'order': ['email']})
        data = Layout.with_user(self.user_alpha).get_layouts('res.partner')
        self.assertEqual(
            sorted(l['name'] for l in data['layouts']), ['Default'])
        data_scoped = Layout.with_user(self.user_alpha).get_layouts(
            'res.partner', view_id=view.id)
        self.assertEqual([l['id'] for l in data_scoped['layouts']], [scoped])
        Layout.with_user(self.user_alpha).select_layout(scoped, 'res.partner', view_id=view.id)
        self.assertEqual(
            Layout.with_user(self.user_alpha).get_layouts('res.partner')['selectedId'],
            False)

    def test_07_access_rules(self):
        Layout = self.env['sn.list.column.layout']
        beta = Layout.with_user(self.user_beta)
        # another user's private layout is invisible and untouchable
        private = Layout.with_user(self.user_alpha).create_layout(
            'res.partner', 'Private', {'order': ['name']})
        self.assertNotIn(
            private, beta.search([('model_name', '=', 'res.partner')]).ids)
        with self.assertRaises(AccessError):
            beta.browse(private).write({'column_order': ['email']})
        with self.assertRaises(AccessError):
            beta.browse(private).unlink()
        # a shared layout can be selected by anyone, and adjusted or
        # deleted as well (ir.filters semantics)
        shared = Layout.with_user(self.user_alpha).create_layout(
            'res.partner', 'Shared', {'optional': ['lang']}, shared=True)
        beta.select_layout(shared, 'res.partner')
        beta.browse(shared).save_layout({'optional': ['lang', 'vat']})
        self.assertEqual(beta.browse(shared).optional_active, ['lang', 'vat'])
        beta.browse(shared).unlink()
        # selections of another user are untouchable
        mine = beta.create_layout('res.partner', 'Mine', {'order': ['email']})
        beta.select_layout(mine, 'res.partner')
        Selection = self.env['sn.list.column.layout.selection']
        beta_selection = Selection.search(
            [('user_id', '=', self.user_beta.id)])
        self.assertEqual(len(beta_selection), 1)
        with self.assertRaises(AccessError):
            Selection.with_user(self.user_alpha).browse(
                beta_selection.ids).write({'layout_id': mine})
