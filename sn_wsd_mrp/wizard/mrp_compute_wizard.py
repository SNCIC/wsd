from collections import defaultdict

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Command


class SnMrpComputeWizard(models.TransientModel):
    """Build the plan orders of a replenishment calculation."""

    _name = 'sn.mrp.compute.wizard'
    _description = 'Replenishment Calculation'

    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )
    sale_order_ids = fields.Many2many(
        comodel_name='sale.order',
        string='Sales Orders',
        domain="[('state', '=', 'sale'), ('company_id', '=', company_id)]",
        help='Leave empty to compute every shortage of the company.',
    )

    def action_compute(self):
        self.ensure_one()
        Demands = self.env['sn.replenishment.demand']
        Demands._refresh_demands()
        domain = [('company_id', '=', self.company_id.id)]
        if self.sale_order_ids:
            domain.append(('sale_order_id', 'in', self.sale_order_ids.ids))
        rows = Demands.search(domain)
        if not rows:
            raise UserError(_('No shortage was found for the selected sales orders.'))
        run = self.env['sn.mrp.run'].create({'company_id': self.company_id.id})
        groups = defaultdict(lambda: self.env['sn.replenishment.demand'])
        for row in rows:
            key = (row.product_id.id, row.sale_order_id.id, row.production_id.id)
            groups[key] |= row
        plan_vals = []
        for (product_id, sale_id, production_id), group in groups.items():
            vals = self._plan_vals(run, product_id, sale_id, production_id, group)
            if vals:
                plan_vals.append(vals)
        if not plan_vals:
            raise UserError(_('The selected demands have no quantity left to order.'))
        plans = self.env['sn.mrp.plan'].create(plan_vals)
        action = self.env['ir.actions.actions']._for_xml_id(
            'sn_wsd_mrp.action_sn_mrp_plan')
        action['domain'] = [('run_id', '=', run.id)]
        action['context'] = dict(self.env.context, create=False)
        return action

    def _plan_vals(self, run, product_id, sale_id, production_id, group):
        product = self.env['product.product'].browse(product_id)
        orderpoint = group[0].orderpoint_id
        confirm = sum(group.mapped('suggested_qty'))
        if confirm <= 0:
            return False
        demand = sum(group.mapped('demand_qty'))
        dates = [date for date in group.mapped('required_date') if date]
        demand_date = min(dates) if dates else fields.Date.context_today(self)
        supply_type, release_type, bom, line = self._supply(product, orderpoint)
        plan_start = demand_date
        if bom and bom.produce_delay:
            plan_start = demand_date - relativedelta(days=bom.produce_delay)
        supplier = product.seller_ids[:1].partner_id if supply_type == 'purchase' else False
        return {
            'run_id': run.id,
            'product_id': product_id,
            'bom_id': bom.id if bom else False,
            'demand_type': 'production' if production_id else ('sale' if sale_id else 'safety_stock'),
            'sale_order_id': sale_id or False,
            'sale_line_id': group[0].sale_line_id.id if group[0].sale_line_id else False,
            'production_id': production_id or False,
            'orderpoint_id': orderpoint.id if orderpoint else False,
            'demand_qty': demand,
            'order_qty': confirm,
            'confirm_qty': confirm,
            'demand_date': demand_date,
            'plan_start_date': plan_start,
            'plan_finish_date': demand_date,
            'supply_type': supply_type,
            'release_type': release_type,
            'supplier_id': supplier.id if supplier else False,
            'workshop_id': bom.x_workshop_id.id if bom and 'x_workshop_id' in bom._fields else False,
            'production_line_id': line.id if line else False,
            'subcontractor_id': self._subcontractor(product, bom, supply_type),
            'line_ids': [
                Command.create(self._line_vals(line, bom, confirm))
                for line in (bom.bom_line_ids if bom else [])
            ],
        }

    def _supply(self, product, orderpoint):
        Line = self.env['sn.mrp.production.line']
        actions = set(orderpoint.rule_ids.mapped('action')) if orderpoint else set()
        boms = product.bom_ids.filtered(lambda bom: bom.active)
        subcontract = boms.filtered(lambda bom: bom.type == 'subcontract')[:1]
        if subcontract:
            return 'subcontract', 'subcontract', subcontract, Line
        normal = boms.filtered(lambda bom: bom.type == 'normal')[:1]
        if 'manufacture' in actions or (not actions and normal):
            release = 'production'
            line = Line
            if normal:
                line = self._line(normal)
                if 'x_use_daily_plan' in product._fields and product.x_use_daily_plan:
                    release = 'production_line'
            return 'manufacture', release, normal, line
        if 'buy' in actions:
            return 'purchase', self._purchase_release(product), self.env['mrp.bom'], Line
        return 'purchase', self._purchase_release(product), self.env['mrp.bom'], Line

    def _line(self, bom):
        workshop = bom.x_workshop_id if 'x_workshop_id' in bom._fields else False
        return workshop.production_line_ids[:1] if workshop else self.env['sn.mrp.production.line']

    def _subcontractor(self, product, bom, supply_type):
        if supply_type != 'subcontract' or not bom:
            return False
        subcontractor = bom.subcontractor_ids[:1]
        if subcontractor:
            return subcontractor.id
        seller = product.seller_ids[:1]
        return seller.partner_id.id if seller else False

    def _purchase_release(self, product):
        if 'purchase_request' in product._fields and product.purchase_request:
            return 'purchase_requisition'
        return 'purchase_order'

    def _line_vals(self, bom_line, bom, qty):
        factor = qty / (bom.product_qty or 1.0)
        quantity = bom_line.product_qty * factor
        return {
            'product_id': bom_line.product_id.id,
            'bom_line_id': bom_line.id,
            'dosage_type': 'variable',
            'std_qty': quantity,
            'plan_qty': quantity,
            'must_qty': quantity,
        }
