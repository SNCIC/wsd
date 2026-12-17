# -*- coding: utf-8 -*-
"""Purchase request approval: no requester or creator may approve their own request."""

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestPurchaseRequestApproval(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.requester = new_test_user(
            cls.env,
            login="zz_pr_requester",
            groups="base.group_user,stock.group_stock_user,"
                   "purchase_request.group_purchase_request_user",
        )
        cls.approver = new_test_user(
            cls.env,
            login="zz_pr_approver",
            groups="base.group_user,stock.group_stock_user,"
                   "purchase_request.group_purchase_request_user",
        )
        cls.manager = new_test_user(
            cls.env,
            login="zz_pr_manager",
            groups="base.group_user,stock.group_stock_user,"
                   "purchase_request.group_purchase_request_manager",
        )
        cls.product = cls.env["product.product"].create({
            "name": "ZZ PR Approval Product",
            "type": "consu",
            "uom_id": cls.env.ref("uom.product_uom_unit").id,
        })
        cls.picking_type = cls.env.ref("stock.picking_type_in")

    def setUp(self):
        super().setUp()
        self.company.sn_purchase_request_approver_id = self.approver

    def _create_request(self, user=None, **values):
        user = user or self.requester
        vals = {
            "requested_by": user.id,
            "company_id": self.company.id,
            "picking_type_id": self.picking_type.id,
            "line_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_id": self.product.uom_id.id,
                "product_qty": 1.0,
            })],
        }
        vals.update(values)
        return self.env["purchase.request"].with_user(user).create(vals)

    def test_requester_cannot_approve_or_reject_own_request(self):
        request = self._create_request()
        self.assertEqual(request.assigned_to, self.approver)
        request.with_user(self.requester).button_to_approve()
        with self.assertRaisesRegex(UserError, "creator or requester"):
            request.with_user(self.requester).button_approved()
        with self.assertRaisesRegex(UserError, "creator or requester"):
            request.with_user(self.requester).button_rejected()

    def test_assigned_approver_still_approves(self):
        request = self._create_request()
        request.with_user(self.requester).button_to_approve()
        request.with_user(self.approver).button_approved()
        self.assertEqual(request.state, "approved")

    def test_requester_cannot_assign_themselves_as_approver(self):
        request = self._create_request()
        with self.assertRaisesRegex(UserError, "approver cannot be the requester"):
            request.with_user(self.requester).write({
                "assigned_to": self.requester.id,
            })

    def test_configured_approver_creating_a_request_is_not_assigned_to_self(self):
        self.company.sn_purchase_request_approver_id = self.requester
        request = self._create_request()
        self.assertNotEqual(request.assigned_to, self.requester)
        with self.assertRaisesRegex(UserError, "approver cannot be the requester"):
            request.with_user(self.requester).write({
                "assigned_to": self.requester.id,
            })

    def test_requester_cannot_change_approver_after_submission(self):
        request = self._create_request()
        request.with_user(self.requester).button_to_approve()
        with self.assertRaisesRegex(UserError, "Only a Purchase Request Manager"):
            request.with_user(self.requester).write({
                "assigned_to": self.manager.id,
            })

    def test_requester_cannot_write_the_approved_state_directly(self):
        request = self._create_request()
        request.with_user(self.requester).button_to_approve()
        with self.assertRaisesRegex(UserError, "creator or requester"):
            request.with_user(self.requester).write({"state": "approved"})

    def test_manager_cannot_approve_own_request(self):
        request = self.env["purchase.request"].create({
            "requested_by": self.manager.id,
            "assigned_to": self.manager.id,
            "company_id": self.company.id,
            "picking_type_id": self.picking_type.id,
            "line_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_id": self.product.uom_id.id,
                "product_qty": 1.0,
            })],
        })
        request.write({"state": "to_approve"})
        with self.assertRaisesRegex(UserError, "creator or requester"):
            request.with_user(self.manager).button_approved()

    def test_manager_cannot_approve_a_request_assigned_to_someone_else(self):
        request = self._create_request()
        request.with_user(self.requester).button_to_approve()
        with self.assertRaisesRegex(UserError, "Only the assigned approver"):
            request.with_user(self.manager).button_approved()
