from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from .test_mes_order import TestMesOrder


@tagged('post_install', '-at_install')
class TestMesOrderUnlink(TestMesOrder):
    """Deletion of untouched (无痕迹) MES orders only."""

    def test_01_released_untouched_deleted(self):
        mo = self._make_mo(1000)
        order = self._make_order(mo, 1000)
        self.assertEqual(order.state, 'released')
        order.unlink()
        self.assertFalse(order.exists())

    def test_02_blocked_when_not_released(self):
        mo = self._make_mo(1000)
        order = self._make_order(mo, 1000)
        order.state = 'picked'
        with self.assertRaises(UserError):
            order.unlink()
        self.assertTrue(order.exists())

    def test_03_blocked_when_online(self):
        mo = self._make_mo(1000)
        order = self._make_order(mo, 1000)
        self._gate_online(order)
        with self.assertRaises(UserError):
            order.unlink()
        self.assertTrue(order.exists())

    def test_04_blocked_with_picking(self):
        self._set_line_side()
        mo = self._make_bom_mo(1000)
        order = self._make_order(mo, 1000)
        order.action_generate_picking()
        self.assertTrue(order.picking_ids)
        with self.assertRaises(UserError):
            order.unlink()
        self.assertTrue(order.exists())

    def test_05_mixed_batch_all_blocked(self):
        mo = self._make_mo(1000)
        clean = self._make_order(mo, 400)
        dirty = self._make_order(mo, 600)
        dirty.state = 'picked'
        with self.assertRaises(UserError):
            (clean | dirty).unlink()
        # nothing was deleted, including the eligible one
        self.assertTrue(clean.exists())
        self.assertTrue(dirty.exists())

    def test_06_route_snapshot_cascades(self):
        mo = self._make_mo(1000)
        order = self._make_order(mo, 1000)
        route = order.x_mes_route_id
        self.assertTrue(route)
        order.unlink()
        self.assertFalse(route.exists())
