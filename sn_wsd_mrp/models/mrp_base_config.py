from odoo import api, fields, models, _
from odoo.exceptions import UserError

from .constants import STOCK_FIRST_PROCURE_METHOD

MTO_ROUTE_XMLID = 'stock.route_warehouse0_mto'
MANUFACTURE_ROUTE_XMLID = 'mrp.route_warehouse0_manufacture'
PRODUCTION_LOCATION_XMLID = 'stock.stock_location_production'


class SnMrpWorkshop(models.Model):
    _name = 'sn.mrp.workshop'
    _description = 'Manufacturing Workshop'
    _order = 'sequence, code, id'
    _check_company_auto = True

    name = fields.Char(required=True)
    code = fields.Char(index=True, copy=False)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    component_location_id = fields.Many2one(
        'stock.location',
        string='Component Location',
        check_company=True,
        domain="[('usage', '=', 'internal'), ('company_id', '=', company_id)]",
        help='Internal location where components are delivered before manufacturing.',
    )
    pending_location_id = fields.Many2one(
        'stock.location',
        string='Pending Location',
        check_company=True,
        readonly=True,
        copy=False,
        help='Internal location where the line-side components marked as on hold '
             'are kept. The MES never consumes them: a material on hold is not '
             'available for a claim, so the requisition buys the quantity from '
             'the warehouse instead.',
    )
    finished_product_location_id = fields.Many2one(
        'stock.location',
        string='Finished Product Location',
        check_company=True,
        domain="[('usage', '=', 'internal'), ('company_id', '=', company_id)]",
        help='Internal location where finished products are stored before being transferred to stock.',
    )
    production_line_ids = fields.One2many(
        'sn.mrp.production.line',
        'workshop_id',
        string='Production Lines',
        copy=False,
    )
    note = fields.Text()

    _sn_mrp_workshop_company_code_unique = models.Constraint(
        'unique(company_id, code)',
        'The workshop code must be unique per company.',
    )

    def _get_copy_code(self):
        self.ensure_one()
        base_code = f'{self.code}_COPY'
        code = base_code
        index = 1
        while self.search_count([
            ('company_id', '=', self.company_id.id),
            ('code', '=', code),
        ]):
            index += 1
            code = f'{base_code}{index}'
        return code

    def copy(self, default=None):
        default = dict(default or {})
        default.setdefault('name', _('%s (Copy)') % self.name)
        default.setdefault('code', self._get_copy_code())
        default.setdefault('active', True)
        return super().copy(default=default)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('code'):
                code = self.env['ir.sequence'].next_by_code('sn.mrp.workshop')
                if not code:
                    raise UserError(_(
                        'The coding rule is not configured. Please create an ir.sequence '
                        'with code %s in Settings > Technical > Sequences.'
                    ) % 'sn.mrp.workshop')
                vals['code'] = code
        workshops = super().create(vals_list)
        workshops._ensure_line_side_replenishment()
        workshops._ensure_pending_location()
        return workshops

    def write(self, vals):
        res = super().write(vals)
        if {'component_location_id', 'company_id'} & set(vals):
            self._ensure_line_side_replenishment()
            self._ensure_pending_location()
        return res

    # ------------------------------------------------------------------
    # Line-side hold area
    # ------------------------------------------------------------------
    # A material on hold must be untouchable by the MES, and native
    # reservation does not know about a flag on a quant: it reserves any free
    # quant of the source location. The line therefore keeps its blocked
    # stock in a separate location next to the store, so the exact-location
    # reads of the claim plan and the child_of reservation of the manufacturing
    # order both leave it alone without a single change in the consumption
    # code.
    def _pending_location_name(self, location):
        return '%s (Pending)' % location.name

    def _ensure_pending_location(self):
        """Create the hold location of the workshop store when it is missing."""
        Location = self.env['stock.location'].sudo()
        for workshop in self:
            line_side = workshop.component_location_id
            if not line_side:
                continue
            company = workshop.company_id or line_side.company_id
            pending = workshop.pending_location_id
            if not pending or not pending.exists():
                pending = Location.search([
                    ('name', '=', workshop._pending_location_name(line_side)),
                    ('location_id', '=', line_side.location_id.id),
                    ('company_id', '=', company.id),
                ], limit=1)
            if not pending:
                pending = Location.create({
                    'name': workshop._pending_location_name(line_side),
                    'location_id': line_side.location_id.id,
                    'usage': 'internal',
                    'company_id': company.id,
                })
            # The balance report keeps one row per store: the hold area is a
            # shelf of the workshop store, not a store of its own. The field is
            # computed by the stock report, so the location is flushed first:
            # a write made while the creation is still pending would be
            # replaced by the computed value.
            if 'sn_report_location_id' in Location._fields:
                pending.flush_recordset()
                reported = line_side.sn_report_location_id or line_side
                if pending.sn_report_location_id != reported:
                    pending.sn_report_location_id = reported
                    pending.flush_recordset()
            if workshop.pending_location_id != pending:
                workshop.pending_location_id = pending

    # ------------------------------------------------------------------
    # Line-side replenishment rules
    # ------------------------------------------------------------------
    # A workshop line-side location is a workshop store, not a storage
    # sub-location: it hangs directly under the warehouse and therefore owns
    # nothing of the warehouse stock chain. Manufacturing still consumes the
    # components *from* that location, so the pull chain has to start there.
    # The native MTO rules only start at the warehouse stock location
    # (Stock -> Production), which the line-side location no longer walks up
    # to; without the two rules below the component move silently falls back
    # to "take from stock", the procurement never runs and no child
    # manufacturing order is created.
    def _line_side_production_location(self, company):
        """Virtual production location the workshop consumes into."""
        Location = self.env['stock.location'].sudo()
        location = Location.search([
            ('usage', '=', 'production'),
            ('company_id', '=', company.id),
        ], limit=1)
        if not location:
            location = Location.search([
                ('usage', '=', 'production'),
                ('company_id', '=', False),
            ], limit=1)
        if not location:
            location = self.env.ref(PRODUCTION_LOCATION_XMLID, raise_if_not_found=False)
        return location

    def _sync_line_side_rule(self, route, source, destination, picking_type,
                             warehouse, company, name, action='pull',
                             location_dest_from_rule=True):
        """Create or refresh one derived rule of the workshop store."""
        StockRule = self.env['stock.rule'].sudo()
        domain = [
            ('route_id', '=', route.id),
            ('location_src_id', '=', source.id if source else False),
            ('location_dest_id', '=', destination.id),
            ('warehouse_id', '=', warehouse.id),
        ]
        rule = StockRule.search(domain, limit=1)
        values = {
            'name': name,
            'action': action,
            'route_id': route.id,
            'location_src_id': source.id if source else False,
            'location_dest_id': destination.id,
            'picking_type_id': picking_type.id,
            'warehouse_id': warehouse.id,
            'company_id': company.id,
            # A pull rule closes the chain of the store, a manufacture rule is
            # the last step of it: only the former carries a supply method that
            # matters, and it follows the stock first policy of the catalogue.
            'procure_method': STOCK_FIRST_PROCURE_METHOD if action == 'pull'
                              else 'make_to_stock',
            'auto': 'manual',
            'location_dest_from_rule': location_dest_from_rule,
            'x_workshop_store_rule': True,
        }
        # sn_wsd_stock extends stock.rule with a required weekend policy whose
        # column carries no SQL default; a rule created outside its views has
        # to state the value explicitly. The field is only present when that
        # module is installed, hence the guard.
        if 'weekend_policy' in StockRule._fields:
            values['weekend_policy'] = 'none'
        if rule:
            rule.write(values)
        else:
            rule = StockRule.create(values)
        return rule

    def _store_is_inside_stock(self, stock_location):
        """True when the workshop store still hangs under the warehouse stock."""
        locations = self.component_location_id
        if not locations or not stock_location:
            return False
        if stock_location in locations:
            return True
        return bool(stock_location.parent_path) and any(
            location.parent_path.startswith(stock_location.parent_path)
            for location in locations
        )

    def _drop_workshop_store_rules(self):
        """Remove the rules derived for these workshop stores."""
        locations = self.component_location_id
        if not locations:
            return
        rules = self.env['stock.rule'].sudo().search([
            ('x_workshop_store_rule', '=', True),
            '|',
            ('location_src_id', 'in', locations.ids),
            ('location_dest_id', 'in', locations.ids),
        ])
        rules.unlink()

    def _ensure_line_side_replenishment(self):
        """Keep the sub-level BOM manufacturable whatever the store tree is.

        Manufacturing consumes the components *from* the workshop store. When
        the store hangs under the warehouse stock location, the native
        stock -> production MTO rule and the manufacture rule already close the
        chain: the child order is produced into stock and the requisition flow
        moves the material to the line. Nothing is derived then, and a rule
        left over from a former tree is dropped.

        When the store hangs directly under the warehouse (a workshop store,
        not a storage sub-location) the component demand never walks up to the
        stock location, the component move silently falls back to "take from
        stock" and no child manufacturing order is created. Two rules restore
        the chain:
          * MTO pull store -> production: the component demand of the workshop
            order triggers a rule for the quantity the store cannot supply;
          * Manufacture into the store: that shortage manufactures the
            component. The child order receives into the operation type
            destination (warehouse stock), which keeps the requisition flow the
            only material carrier towards the line.
        """
        mto_route = self.env.ref(MTO_ROUTE_XMLID, raise_if_not_found=False)
        manufacture_route = self.env.ref(MANUFACTURE_ROUTE_XMLID, raise_if_not_found=False)
        if not mto_route or not manufacture_route:
            return
        for workshop in self:
            location = workshop.component_location_id
            warehouse = location.warehouse_id
            company = workshop.company_id or location.company_id
            if not location or not warehouse or not company:
                workshop._drop_workshop_store_rules()
                continue
            production_location = workshop._line_side_production_location(company)
            manu_type = warehouse.manu_type_id
            if workshop._store_is_inside_stock(warehouse.lot_stock_id) \
                    or not production_location or not manu_type:
                workshop._drop_workshop_store_rules()
                continue
            workshop._sync_line_side_rule(
                mto_route, location, production_location, manu_type,
                warehouse, company,
                _('%(warehouse)s: %(location)s → %(production)s (MTO)',
                  warehouse=warehouse.code or warehouse.name,
                  location=location.name,
                  production=production_location.name),
            )
            workshop._sync_line_side_rule(
                manufacture_route, False, location, manu_type,
                warehouse, company,
                _('%(warehouse)s: %(location)s (Production)',
                  warehouse=warehouse.code or warehouse.name,
                  location=location.name),
                action='manufacture',
                location_dest_from_rule=False,
            )


class SnMrpProductionLine(models.Model):
    _name = 'sn.mrp.production.line'
    _description = 'Manufacturing Production Line'
    _order = 'workshop_id, sequence, code, id'
    _check_company_auto = True

    name = fields.Char(required=True)
    code = fields.Char(index=True, copy=False)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    workshop_id = fields.Many2one(
        'sn.mrp.workshop',
        string='Workshop',
        required=True,
        check_company=True,
        ondelete='restrict',
    )
    station_ids = fields.One2many(
        'mrp.workcenter',
        'x_production_line_id',
        string='Work Centers',
        copy=False,
    )
    team_ids = fields.One2many(
        'sn.mrp.team',
        'production_line_id',
        string='Teams',
        copy=False,
    )
    note = fields.Text()
    x_smt_is_feeder_control = fields.Boolean(string='Feeder Control')
    x_line_type = fields.Selection(
        [('auto', 'Automated Line'), ('manual', 'Manual Line')],
        string='Line Type',
        default='manual',
    )

    _sn_mrp_production_line_company_code_unique = models.Constraint(
        'unique(company_id, code)',
        'The production line code must be unique per company.',
    )

    @api.onchange('workshop_id')
    def _onchange_workshop_id_sync_company(self):
        for line in self:
            if line.workshop_id:
                line.company_id = line.workshop_id.company_id

    def _get_copy_code(self):
        self.ensure_one()
        base_code = f'{self.code}_COPY'
        code = base_code
        index = 1
        while self.search_count([
            ('company_id', '=', self.company_id.id),
            ('code', '=', code),
        ]):
            index += 1
            code = f'{base_code}{index}'
        return code

    def copy(self, default=None):
        default = dict(default or {})
        default.setdefault('name', _('%s (Copy)') % self.name)
        default.setdefault('code', self._get_copy_code())
        default.setdefault('active', True)
        return super().copy(default=default)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('code'):
                code = self.env['ir.sequence'].next_by_code('sn.mrp.production.line')
                if not code:
                    raise UserError(_(
                        'The coding rule is not configured. Please create an ir.sequence '
                        'with code %s in Settings > Technical > Sequences.'
                    ) % 'sn.mrp.production.line')
                vals['code'] = code
        return super().create(vals_list)

