"""Migrate the legacy MES data (sn_wsd_*) into the lean MES core (mes_*).

The lean MES rewrite retires sixteen legacy modules and replaces their models
with ``mes_core`` and its domain modules. This script carries the data that
cannot be rebuilt from the account: the master data of the shopfloor (routes,
operations, piece rates, teams, defect codes), the traceability history (units,
station passes), the payroll history (work reports) and the quality and repair
history.

Run it with the Odoo shell, once the ``mes_*`` modules are installed and before
the legacy tables are dropped: they are read through SQL, so they only need to
still exist in the database.

The verified order on the merged code:

    # 1. retire the legacy modules (their models are gone from the addons tree)
    odoo-bin shell ... < myaddons/tools/retire_legacy_mes_modules.py
    odoo-bin -u base --stop-after-init          # modules become 'uninstalled',
                                                # their tables are left in place
    # 2. install the lean modules, in dependency order
    odoo-bin -i mes_core,mes_qms,mes_smt,mes_eam --stop-after-init
    odoo-bin -u sn_wsd_stock,sn_wsd_api,sn_wsd_barcode --stop-after-init
    odoo-bin -i mes_barcode_label,mes_andon_board,mes_subcontract --stop-after-init
    # 3. upgrade the surviving ERP/WMS/BI modules
    # 4. migrate the data (dry run first, then MES_MIGRATION_APPLY=1)
    MES_MIGRATION_APPLY=1 odoo-bin shell ... < myaddons/tools/migrate_lean_mes.py
    # 5. drop the legacy tables once the migrated data is verified

    MES_MIGRATION_APPLY=1 /opt/odoo/venv/bin/python3 odoo-bin shell \
        -c /etc/odoo19.conf -d odoo19 --no-http \
        < myaddons/tools/migrate_lean_mes.py

Environment:
    MES_MIGRATION_APPLY   "1" writes; anything else is a dry run and only
                          counts what would be created
    MES_MIGRATION_PHASE   comma separated phases, default: every phase
    MES_MIGRATION_LIMIT   max legacy rows read per phase, 0 for all

Every record written is registered in ``ir.model.data`` under the module
``sn_wsd_mes_migration``, so a second run resumes where the first stopped
instead of duplicating the history.
"""

import os
from collections import defaultdict

from odoo import _, fields

Module = 'sn_wsd_mes_migration'
APPLY = os.environ.get('MES_MIGRATION_APPLY', '') == '1'
LIMIT = int(os.environ.get('MES_MIGRATION_LIMIT', '0') or 0)
PHASES = [p.strip() for p in
          os.environ.get('MES_MIGRATION_PHASE', '').split(',') if p.strip()]

RESULT_MAP = {
    'pass': 'pass', 'ok': 'pass', 'true': 'pass', 'y': 'pass',
    'fail': 'fail', 'ng': 'fail', 'false': 'fail', 'n': 'fail',
    'scrap': 'fail',
}

DEFECT_CATEGORY_MAP = {
    'smt': 'smt', 'dip': 'dip', 'fct': 'fct', 'assy': 'assy',
    'assembly': 'assy', 'calib': 'calib', 'calibration': 'calib',
    'cosmetic': 'cosmetic', 'other': 'other',
}

SHIFT_MAP = {
    'day': 'day', '白班': 'day', '白': 'day',
    'night': 'night', '夜班': 'night', '夜': 'night',
    'mid': 'mid', '中班': 'mid', '中': 'mid',
}


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------
def table_exists(cr, table):
    cr.execute("SELECT to_regclass(%s)", (table,))
    return cr.fetchone()[0] is not None


def fetch(cr, sql, params=None):
    cr.execute(sql, params or ())
    columns = [description[0] for description in cr.description]
    return [dict(zip(columns, row)) for row in cr.fetchall()]


def limit_sql(rows):
    return rows[:LIMIT] if LIMIT else rows


class State:
    """Counters and the legacy -> new record map kept in ir.model.data."""

    def __init__(self, env):
        self.env = env
        self.stats = defaultdict(lambda: defaultdict(int))
        self.map = {}

    def count(self, phase, key, amount=1):
        self.stats[phase][key] += amount

    def get(self, model, key):
        cached = self.map.get((model, key))
        if cached is not None:
            return self.env[model].browse(cached)
        data = self.env['ir.model.data'].sudo().search([
            ('module', '=', Module),
            ('name', '=', '%s__%s' % (model.replace('.', '_'), key)),
        ], limit=1)
        record = self.env[model].browse(data.res_id) if data else self.env[model].browse()
        if record:
            self.map[(model, key)] = record.id
        return record

    def mark(self, model, key, record):
        self.map[(model, key)] = record.id
        if not APPLY:
            return
        name = '%s__%s' % (model.replace('.', '_'), key)
        data = self.env['ir.model.data'].sudo().search([
            ('module', '=', Module), ('name', '=', name),
        ], limit=1)
        if not data:
            self.env['ir.model.data'].sudo().create({
                'module': Module,
                'name': name,
                'model': model,
                'res_id': record.id,
                'noupdate': True,
            })

    def report(self):
        for phase in sorted(self.stats):
            keys = ', '.join('%s=%s' % (k, v) for k, v in sorted(self.stats[phase].items()))
            print('[%s] %s' % (phase, keys))


def report_action(env, model, key, record, state, phase, action='created'):
    """Mark a migrated record and count the action."""
    if record:
        state.mark(model, key, record)
    state.count(phase, action)


# ----------------------------------------------------------------------------
# phase 1: operation templates
# ----------------------------------------------------------------------------
def phase_operations(env, state):
    if not table_exists(env.cr, 'sn_wsd_operation'):
        return
    rows = limit_sql(fetch(env.cr, """
        SELECT id, code, name, company_id, note, active
        FROM sn_wsd_operation
        ORDER BY id
    """))
    workcenters = defaultdict(list)
    if table_exists(env.cr, 'sn_wsd_operation_workcenter_rel'):
        for row in fetch(env.cr, """
            SELECT operation_id, workcenter_id FROM sn_wsd_operation_workcenter_rel
        """):
            workcenters[row['operation_id']].append(row['workcenter_id'])

    Template = env['mes.operation.template']
    for sequence, row in enumerate(rows, start=10):
        key = 'sn_wsd_operation_%s' % row['id']
        if state.get('mes.operation.template', key):
            state.count('operations', 'already')
            continue
        existing = Template.search([
            ('code', '=', row['code']),
            ('company_id', '=', row['company_id']),
        ], limit=1)
        if existing:
            report_action(env, 'mes.operation.template', key, existing,
                          state, 'operations', 'matched')
            continue
        if not APPLY:
            state.count('operations', 'would_create')
            continue
        template = Template.create({
            'code': row['code'],
            'name': row['name'] or row['code'],
            'company_id': row['company_id'],
            'sequence': sequence,
            'note': row['note'] or False,
            'active': bool(row['active']),
            'workcenter_ids': [(6, 0, workcenters.get(row['id'], []))],
        })
        report_action(env, 'mes.operation.template', key, template,
                      state, 'operations')


# ----------------------------------------------------------------------------
# phase 2: routes, nodes, edges and product bindings
# ----------------------------------------------------------------------------
def _node_code(base, used):
    code = (base or '').strip() or 'OP'
    if code not in used:
        used.add(code)
        return code
    index = 2
    while '%s-%s' % (code, index) in used:
        index += 1
    final = '%s-%s' % (code, index)
    used.add(final)
    return final


def phase_routes(env, state):
    if not table_exists(env.cr, 'sn_wsd_process_route'):
        return
    routes = limit_sql(fetch(env.cr, """
        SELECT id, code, name, version, company_id, state, note, x_is_default
        FROM sn_wsd_process_route
        ORDER BY id
    """))
    operations = fetch(env.cr, """
        SELECT id, route_id, operation_id, workcenter_id, name, sequence,
               x_step_code
        FROM sn_wsd_process_route_operation
        ORDER BY route_id, sequence, id
    """)
    drawings = []
    if table_exists(env.cr, 'sn_wsd_process_route_drawing'):
        drawings = fetch(env.cr, """
            SELECT route_id, product_id, active
            FROM sn_wsd_process_route_drawing
            WHERE product_id IS NOT NULL
        """)

    by_route = defaultdict(list)
    for row in operations:
        by_route[row['route_id']].append(row)
    products_by_route = defaultdict(list)
    for row in drawings:
        if row['active'] in (None, True):
            products_by_route[row['route_id']].append(row['product_id'])

    Route = env['mes.route']
    Node = env['mes.route.node'].with_context(mes_skip_template_check=True)
    Edge = env['mes.route.edge']
    for row in routes:
        key = 'sn_wsd_process_route_%s' % row['id']
        if state.get('mes.route', key):
            state.count('routes', 'already')
            continue
        version = str(row['version'] or '1.0')
        existing = Route.search([
            ('code', '=', row['code']),
            ('version', '=', version),
            ('company_id', '=', row['company_id']),
        ], limit=1)
        if existing:
            report_action(env, 'mes.route', key, existing, state, 'routes', 'matched')
            continue
        if not APPLY:
            state.count('routes', 'would_create')
            state.count('route_nodes', 'would_create', len(by_route[row['id']]))
            continue

        route = Route.create({
            'code': row['code'],
            'name': row['name'] or row['code'],
            'version': version,
            'company_id': row['company_id'],
            'note': row['note'] or False,
            'state': 'draft',
            'default_track_mode': 'sn_pass',
        })
        used_codes = set()
        nodes = []
        for sequence, operation_row in enumerate(by_route[row['id']], start=10):
            operation_code = _operation_code(env, operation_row['operation_id'])
            template = env['mes.operation.template'].search([
                ('code', '=', operation_code),
                ('company_id', '=', row['company_id']),
            ], limit=1)
            if not template:
                template = env['mes.operation.template'].search([
                    ('code', '=', operation_code),
                ], limit=1)
            extra = {
                'sequence': operation_row['sequence'] or sequence,
                'name': operation_row['name']
                or (template.name if template else operation_code),
                'node_type': 'start' if not nodes else 'normal',
                'workcenter_ids': ([(6, 0, [operation_row['workcenter_id']])]
                                   if operation_row['workcenter_id']
                                   else [(5, 0, 0)]),
            }
            if template:
                values = template._prepare_route_node_vals(route, extra)
            else:
                code = _node_code(operation_row['x_step_code'] or operation_code,
                                  used_codes)
                values = dict(extra, route_id=route.id, code=code,
                              track_mode='sn_pass')
            node = Node.with_context(mes_skip_route_lock=True).create(values)
            used_codes.add(node.code)
            nodes.append(node)
            state.mark('mes.route.node', 'sn_wsd_process_route_operation_%s'
                       % operation_row['id'], node)
            state.count('route_nodes', 'created')
        for previous, following in zip(nodes, nodes[1:]):
            Edge.with_context(mes_skip_route_lock=True).create({
                'route_id': route.id,
                'from_node_id': previous.id,
                'to_node_id': following.id,
                'condition_type': 'pass',
            })
            state.count('route_edges', 'created')

        product_ids = products_by_route.get(row['id'], [])
        if product_ids:
            route.write({'product_ids': [(6, 0, product_ids)]})
            for product in env['product.product'].browse(product_ids):
                if not product.mes_default_route_id:
                    product.write({'mes_default_route_id': route.id})
                    state.count('routes', 'product_bound')
        if row['state'] == 'confirmed':
            try:
                route.action_activate()
                state.count('routes', 'activated')
            except Exception as error:  # noqa: BLE001 - report and keep going
                state.count('routes', 'activate_failed')
                print('  route "%s" stays draft: %s' % (route.display_name, error))
        report_action(env, 'mes.route', key, route, state, 'routes')


def _operation_code(env, operation_id):
    if not operation_id:
        return ''
    if not _OPERATION_CODES:
        if table_exists(env.cr, 'sn_wsd_operation'):
            for row in fetch(env.cr, 'SELECT id, code FROM sn_wsd_operation'):
                _OPERATION_CODES[row['id']] = row['code'] or ''
    return _OPERATION_CODES.get(operation_id, '')


_OPERATION_CODES = {}
_NODE_INDEX = {}
_ROUTE_OP_OPERATION = {}
_ROUTE_NODE_BY_CODE = {}


def _route_operation_code(env, route_operation_id):
    """Operation code of a legacy MES order route operation."""
    if not route_operation_id:
        return ''
    if not _ROUTE_OP_OPERATION:
        if table_exists(env.cr, 'sn_wsd_mes_order_route_operation'):
            for row in fetch(env.cr, """
                SELECT id, operation_id FROM sn_wsd_mes_order_route_operation
            """):
                _ROUTE_OP_OPERATION[row['id']] = row['operation_id'] or False
    return _operation_code(env, _ROUTE_OP_OPERATION.get(route_operation_id))


def _node_of_production(env, production, route_operation_id):
    """Node of the MO route priced/walked by a legacy MES order route operation."""
    route = production.mes_route_id or production.product_id.mes_default_route_id
    if not route or not route.node_ids:
        return env['mes.route.node'].browse()
    code = _route_operation_code(env, route_operation_id)
    if not code:
        return route.node_ids[:1]
    if route.id not in _ROUTE_NODE_BY_CODE:
        index = {}
        for node in route.node_ids:
            node_code = node.template_id.code if node.template_id else node.code
            index.setdefault(node_code, node)
        _ROUTE_NODE_BY_CODE[route.id] = index
    return _ROUTE_NODE_BY_CODE[route.id].get(code, env['mes.route.node'].browse())


# ----------------------------------------------------------------------------
# phase 3: piece rate versions
# ----------------------------------------------------------------------------
def phase_rates(env, state):
    if not table_exists(env.cr, 'sn_wsd_piece_rate'):
        return
    rows = limit_sql(fetch(env.cr, """
        SELECT id, company_id, product_id, operation_id, price, date_start,
               date_end
        FROM sn_wsd_piece_rate
        WHERE price > 0
        ORDER BY product_id, operation_id, date_start, id
    """))
    node_index = _node_by_product_operation(env)
    Rate = env['mes.node.rate']
    prices_today = {}
    for row in rows:
        key = 'sn_wsd_piece_rate_%s' % row['id']
        if state.get('mes.node.rate', key):
            state.count('piece_rates', 'already')
            continue
        node = node_index.get((row['product_id'],
                               _operation_code(env, row['operation_id'])))
        if not node:
            state.count('piece_rates', 'no_node')
            continue
        date_start = row['date_start']
        if not date_start:
            state.count('piece_rates', 'no_date')
            continue
        clash = Rate.search([
            ('node_id', '=', node.id),
            ('date_start', '=', date_start),
        ], limit=1)
        if clash:
            report_action(env, 'mes.node.rate', key, clash, state,
                          'piece_rates', 'matched')
            continue
        if not APPLY:
            state.count('piece_rates', 'would_create')
            continue
        rate = Rate.create({
            'node_id': node.id,
            'price': row['price'],
            'date_start': date_start,
            'date_end': row['date_end'] or False,
        })
        report_action(env, 'mes.node.rate', key, rate, state, 'piece_rates')
        prices_today.setdefault(node.id, []).append(
            (date_start, row['date_end'], row['price']))

    if APPLY:
        today = fields.Date.context_today(env.user)
        Version = Rate.sudo()
        for node_id in prices_today:
            node = env['mes.route.node'].browse(node_id)
            version = Version.search([
                ('node_id', '=', node.id),
                ('date_start', '<=', today),
                '|', ('date_end', '=', False), ('date_end', '>=', today),
            ], order='date_start desc, id desc', limit=1)
            if version and Version._price_differs(node.piece_unit_price, version.price):
                node.with_context(mes_skip_rate_version=True,
                                  mes_skip_route_lock=True).write({
                    'piece_unit_price': version.price,
                })
                state.count('piece_rates', 'node_price_updated')


def _node_by_product_operation(env):
    if _NODE_INDEX:
        return _NODE_INDEX
    for route in env['mes.route'].search([]):
        products = route.product_ids
        if not products and route.mo_id:
            # an MO route is the route the order really walks: its nodes carry
            # the prices of the product of that order
            products = route.mo_id.product_id
        for product in products:
            for node in route.node_ids:
                code = node.template_id.code if node.template_id else node.code
                _NODE_INDEX.setdefault((product.id, code), node)
    return _NODE_INDEX


# ----------------------------------------------------------------------------
# phase 4: teams
# ----------------------------------------------------------------------------
def phase_teams(env, state):
    if not table_exists(env.cr, 'sn_mrp_team'):
        return
    teams = limit_sql(fetch(env.cr, """
        SELECT t.id, t.code, t.name, t.company_id, t.note,
               rc.name AS shift_name
        FROM sn_mrp_team t
        LEFT JOIN resource_calendar rc ON rc.id = t.shift_id
        ORDER BY t.id
    """))
    members = fetch(env.cr, """
        SELECT id, team_id, employee_id, performance_ratio, is_leader
        FROM sn_mrp_team_member
        WHERE employee_id IS NOT NULL
        ORDER BY team_id, sequence, id
    """)
    by_team = defaultdict(list)
    for member in members:
        by_team[member['team_id']].append(member)

    Team = env['mes.team']
    for row in teams:
        key = 'sn_mrp_team_%s' % row['id']
        if state.get('mes.team', key):
            state.count('teams', 'already')
            continue
        existing = Team.search([
            ('code', '=', row['code']),
            ('company_id', '=', row['company_id']),
        ], limit=1)
        if existing:
            report_action(env, 'mes.team', key, existing, state, 'teams', 'matched')
            continue
        team_members = by_team[row['id']]
        ratios = [float(m['performance_ratio'] or 0.0) for m in team_members]
        percent = sum(ratios) > 1.5
        weights = [ratio * (1.0 if percent else 100.0) for ratio in ratios]
        total = sum(weights) or 1.0
        weights = [round(weight / total * 100.0, 2) for weight in weights]
        if weights:
            residual = round(100.0 - sum(weights), 2)
            if residual:
                largest = max(range(len(weights)), key=lambda index: weights[index])
                weights[largest] = round(weights[largest] + residual, 2)
        if not APPLY:
            state.count('teams', 'would_create')
            state.count('team_members', 'would_create', len(team_members))
            continue
        leader = next((m for m in team_members if m['is_leader']), None)
        team = Team.create({
            'code': row['code'],
            'name': row['name'] or row['code'],
            'company_id': row['company_id'],
            'shift': SHIFT_MAP.get((row['shift_name'] or '').strip().lower(), 'day'),
            'member_ids': [(0, 0, {
                'employee_id': member['employee_id'],
                'weight': weight,
                'weight_fixed': True,
                'role': 'leader' if member['is_leader'] else 'operator',
            }) for member, weight in zip(team_members, weights)],
            'leader_id': leader['employee_id'] if leader else False,
        })
        report_action(env, 'mes.team', key, team, state, 'teams')
        state.count('team_members', 'created', len(team_members))


# ----------------------------------------------------------------------------
# phase 5: defect codes
# ----------------------------------------------------------------------------
def phase_defect_codes(env, state):
    if not table_exists(env.cr, 'sn_wsd_quality_defect_code'):
        return
    rows = limit_sql(fetch(env.cr, """
        SELECT id, code, name, company_id, category, description
        FROM sn_wsd_quality_defect_code
        ORDER BY id
    """))
    Code = env['mes.defect.code']
    for row in rows:
        key = 'sn_wsd_quality_defect_code_%s' % row['id']
        if state.get('mes.defect.code', key):
            state.count('defect_codes', 'already')
            continue
        existing = Code.search([('code', '=', row['code'])], limit=1)
        if existing:
            report_action(env, 'mes.defect.code', key, existing, state,
                          'defect_codes', 'matched')
            continue
        if not APPLY:
            state.count('defect_codes', 'would_create')
            continue
        code = Code.create({
            'code': row['code'],
            'name': row['name'] or row['code'],
            'company_id': row['company_id'],
            'category': DEFECT_CATEGORY_MAP.get(
                (row['category'] or '').strip().lower(), 'other'),
        })
        report_action(env, 'mes.defect.code', key, code, state, 'defect_codes')


# ----------------------------------------------------------------------------
# phase 6: units (SN traceability)
# ----------------------------------------------------------------------------
def _production_routes(env, state):
    """Give the manufacturing orders of the legacy MES orders their MES route.

    The legacy shopfloor scheduled every MES order on its own copy of the
    route: the operations that were actually walked live on
    ``sn.wsd.mes.order.route.operation``, while the process route of the
    product is often empty. When the mapped route carries no node, the order
    gets a private MO route (``is_mo_override``) built from those operations,
    which is what the lean core does when a shop edits an MO route.
    """
    if not table_exists(env.cr, 'sn_wsd_mes_order'):
        return
    orders = fetch(env.cr, """
        SELECT id, name, production_id FROM sn_wsd_mes_order
        WHERE production_id IS NOT NULL
    """)
    routes = {}
    if table_exists(env.cr, 'sn_wsd_mes_order_route'):
        routes = {row['mes_order_id']: row['route_id'] for row in fetch(env.cr, """
            SELECT mes_order_id, route_id FROM sn_wsd_mes_order_route
        """)}
    operations = {}
    if table_exists(env.cr, 'sn_wsd_mes_order_route_operation'):
        for row in fetch(env.cr, """
            SELECT id, mes_order_id, operation_id, workcenter_id, name, sequence
            FROM sn_wsd_mes_order_route_operation
            ORDER BY mes_order_id, sequence, id
        """):
            operations.setdefault(row['mes_order_id'], []).append(row)
    for order in orders:
        production = env['mrp.production'].browse(order['production_id'])
        if not production:
            continue
        legacy_route = routes.get(order['id'])
        route = state.get('mes.route', 'sn_wsd_process_route_%s' % legacy_route) \
            if legacy_route else env['mes.route'].browse()
        if route and route.node_ids:
            if not production.mes_route_id:
                if APPLY:
                    production.with_context(mes_allow_route_fork=True).write({'mes_route_id': route.id})
                    state.count('units', 'mo_route_set')
                else:
                    state.count('units', 'mo_route_would_set')
            continue
        # the process route carries no operation: build the order route
        order_operations = operations.get(order['id']) or []
        if not order_operations:
            continue
        if not APPLY:
            state.count('units', 'mo_route_would_build')
            continue
        mo_route = _build_mo_route(env, state, order, production, order_operations)
        if mo_route:
            production.with_context(mes_allow_route_fork=True).write({'mes_route_id': mo_route.id})
            state.count('units', 'mo_route_built')


def _build_mo_route(env, state, order, production, operations):
    """Create (once) the private MO route of a legacy MES order."""
    key = 'mo_route_%s' % order['id']
    existing = state.get('mes.route', key)
    if existing:
        return existing
    Node = env['mes.route.node'].with_context(
        mes_skip_route_lock=True, mes_skip_template_check=True)
    Edge = env['mes.route.edge'].with_context(mes_skip_route_lock=True)
    code = 'MO-%s' % order['id']
    route = env['mes.route'].create({
        'code': code,
        'name': order['name'] or code,
        'version': '1.0',
        'company_id': production.company_id.id,
        'state': 'draft',
        'is_mo_override': True,
        'mo_id': production.id,
        'default_track_mode': 'sn_pass',
        'note': 'Route of legacy MES order %s' % (order['name'] or order['id']),
    })
    used_codes = set()
    nodes = []
    previous = env['mes.route.node'].browse()
    for sequence, operation_row in enumerate(operations, start=10):
        operation_code = _operation_code(env, operation_row['operation_id'])
        template = env['mes.operation.template'].search([
            ('code', '=', operation_code),
            ('company_id', '=', production.company_id.id),
        ], limit=1)
        if not template:
            template = env['mes.operation.template'].search([
                ('code', '=', operation_code),
            ], limit=1)
        node_code = _node_code(operation_code, used_codes)
        values = {
            'route_id': route.id,
            'code': node_code,
            'name': operation_row['name']
            or (template.name if template else node_code),
            'sequence': operation_row['sequence'] or sequence,
            'node_type': 'start' if not nodes else 'normal',
            'track_mode': 'sn_pass',
            'template_id': template.id if template else False,
            'workcenter_ids': ([(6, 0, [operation_row['workcenter_id']])]
                               if operation_row['workcenter_id']
                               else [(5, 0, 0)]),
        }
        node = Node.create(values)
        nodes.append(node)
        state.mark('mes.route.node', 'sn_wsd_mes_order_route_operation_%s'
                   % operation_row['id'], node)
        if previous:
            Edge.create({
                'route_id': route.id,
                'from_node_id': previous.id,
                'to_node_id': node.id,
                'condition_type': 'pass',
            })
        previous = node
    state.mark('mes.route', key, route)
    state.count('routes', 'mo_routes_built')
    return route


def phase_units(env, state):
    if not table_exists(env.cr, 'sn_wsd_serial_identity'):
        return
    _production_routes(env, state)
    rows = limit_sql(fetch(env.cr, """
        SELECT si.id, si.name, si.company_id, si.active,
               si.origin_production_id,
               w.mes_order_id, w.route_operation_id, w.workcenter_id, w.in_date,
               h.mes_order_id AS history_order_id,
               h.route_operation_id AS history_node_id
        FROM sn_wsd_serial_identity si
        LEFT JOIN LATERAL (
            SELECT mes_order_id, route_operation_id, workcenter_id, in_date
            FROM sn_wsd_serial_wip w
            WHERE w.serial_identity_id = si.id
            ORDER BY w.in_date DESC NULLS LAST, w.id DESC
            LIMIT 1
        ) w ON TRUE
        LEFT JOIN LATERAL (
            SELECT mes_order_id, route_operation_id
            FROM sn_wsd_serial_operation_history h
            WHERE h.serial_identity_id = si.id
            ORDER BY coalesce(h.out_date, h.in_date) DESC NULLS LAST, h.id DESC
            LIMIT 1
        ) h ON TRUE
        ORDER BY si.id
    """))
    orders = {}
    if table_exists(env.cr, 'sn_wsd_mes_order'):
        orders = {row['id']: row['production_id'] for row in fetch(env.cr, """
            SELECT id, production_id FROM sn_wsd_mes_order
        """)}
    Unit = env['mes.unit']
    for row in rows:
        key = 'sn_wsd_serial_identity_%s' % row['id']
        if state.get('mes.unit', key):
            state.count('units', 'already')
            continue
        production_id = (orders.get(row['mes_order_id'])
                         or orders.get(row['history_order_id'])
                         or row['origin_production_id'])
        if not production_id:
            state.count('units', 'no_production')
            continue
        production = env['mrp.production'].browse(production_id)
        if not production.exists():
            state.count('units', 'no_route')
            continue
        route = production.mes_route_id
        if not route.node_ids:
            route = production.product_id.mes_default_route_id or route
        if not route:
            state.count('units', 'no_route')
            continue
        existing = Unit.search([
            ('sn', '=', row['name']),
        ], limit=1)
        if existing:
            if production.mes_route_id.node_ids and (
                    existing.route_id != production.mes_route_id
                    or not existing.current_node_id):
                if APPLY:
                    current = _node_of_production(
                        env, production, row['route_operation_id']
                        or row['history_node_id']) or production.mes_route_id.node_ids[:1]
                    existing.write({
                        'route_id': production.mes_route_id.id,
                        'current_node_id': current.id if current else False,
                    })
                    state.count('units', 'repaired')
            report_action(env, 'mes.unit', key, existing, state, 'units', 'matched')
            continue
        node = env['mes.route.node'].browse()
        legacy_node_id = row['route_operation_id'] or row['history_node_id']
        if legacy_node_id:
            node = _node_of_production(env, production, legacy_node_id)
        node = node or route.node_ids[:1]
        if not APPLY:
            state.count('units', 'would_create')
            continue
        unit = Unit.create({
            'sn': row['name'],
            'mo_id': production.id,
            'product_id': production.product_id.id,
            'route_id': route.id,
            'company_id': row['company_id'],
            'current_node_id': node.id if node else False,
            'state': 'in_progress' if legacy_node_id else 'new',
            'initial_qty': 1.0,
            'qty': 1.0,
        })
        report_action(env, 'mes.unit', key, unit, state, 'units')


# ----------------------------------------------------------------------------
# phase 7: station passes
# ----------------------------------------------------------------------------
def phase_pass_logs(env, state):
    if not table_exists(env.cr, 'sn_wsd_serial_operation_history'):
        return
    rows = limit_sql(fetch(env.cr, """
        SELECT h.id, h.serial_identity_id, h.mes_order_id, h.route_operation_id,
               h.workcenter_id, h.result, h.in_date, h.out_date, h.x_is_rework,
               h.company_id, ro.workcenter_id AS legacy_workcenter_id
        FROM sn_wsd_serial_operation_history h
        LEFT JOIN sn_wsd_mes_order_route_operation ro
               ON ro.id = h.route_operation_id
        ORDER BY h.id
    """))
    orders = {}
    if table_exists(env.cr, 'sn_wsd_mes_order'):
        orders = {row['id']: row['production_id'] for row in fetch(env.cr, """
            SELECT id, production_id FROM sn_wsd_mes_order
        """)}
    PassLog = env['mes.pass.log']
    for row in rows:
        key = 'sn_wsd_serial_operation_history_%s' % row['id']
        if state.get('mes.pass.log', key):
            state.count('pass_logs', 'already')
            continue
        unit = state.get('mes.unit', 'sn_wsd_serial_identity_%s'
                         % row['serial_identity_id'])
        production_id = orders.get(row['mes_order_id'])
        production = env['mrp.production'].browse(production_id) if production_id \
            else env['mrp.production'].browse()
        node = _node_of_production(env, production, row['route_operation_id']) \
            if production else env['mes.route.node'].browse()
        if not unit or not production_id or not node:
            state.count('pass_logs', 'no_unit_or_node')
            continue
        pass_time = row['out_date'] or row['in_date']
        if not pass_time:
            state.count('pass_logs', 'no_time')
            continue
        if PassLog.search_count([
            ('unit_id', '=', unit.id),
            ('node_id', '=', node.id),
            ('pass_time', '=', pass_time),
        ]):
            state.count('pass_logs', 'matched')
            continue
        workcenter_id = (row['workcenter_id'] or row['legacy_workcenter_id']
                         or (node.workcenter_ids[:1].id
                             if node.workcenter_ids else False))
        if not workcenter_id:
            state.count('pass_logs', 'no_workcenter')
            continue
        if not APPLY:
            state.count('pass_logs', 'would_create')
            continue
        log = PassLog.create({
            'unit_id': unit.id,
            'mo_id': production_id,
            'node_id': node.id,
            'workcenter_id': workcenter_id,
            'company_id': row['company_id'],
            'result': RESULT_MAP.get((row['result'] or '').strip().lower(), 'pass'),
            'pass_time': pass_time,
            'is_rework': bool(row['x_is_rework']),
            'reported': True,
        })
        report_action(env, 'mes.pass.log', key, log, state, 'pass_logs')


# ----------------------------------------------------------------------------
# phase 8: work reports (piece-rate payroll history)
# ----------------------------------------------------------------------------
def phase_work_reports(env, state):
    if not table_exists(env.cr, 'sn_wsd_mes_operation_report'):
        return
    rows = limit_sql(fetch(env.cr, """
        SELECT r.id, r.mes_order_id, r.route_operation_id, r.qty_ok, r.qty_ng,
               r.qty_scrap, r.reported_by, r.reported_at, r.company_id,
               ro.workcenter_id AS legacy_workcenter_id
        FROM sn_wsd_mes_operation_report r
        LEFT JOIN sn_wsd_mes_order_route_operation ro
               ON ro.id = r.route_operation_id
        ORDER BY r.id
    """))
    participants = defaultdict(list)
    if table_exists(env.cr, 'sn_wsd_mes_operation_report_participant'):
        for row in fetch(env.cr, """
            SELECT report_id, employee_id, performance_ratio
            FROM sn_wsd_mes_operation_report_participant
        """):
            participants[row['report_id']].append(row)
    orders = {}
    if table_exists(env.cr, 'sn_wsd_mes_order'):
        orders = {row['id']: row['production_id'] for row in fetch(env.cr, """
            SELECT id, production_id FROM sn_wsd_mes_order
        """)}
    Report = env['mes.work.report']
    for row in rows:
        key = 'sn_wsd_mes_operation_report_%s' % row['id']
        if state.get('mes.work.report', key):
            state.count('work_reports', 'already')
            continue
        production_id = orders.get(row['mes_order_id'])
        production = env['mrp.production'].browse(production_id) if production_id \
            else env['mrp.production'].browse()
        node = _node_of_production(env, production, row['route_operation_id']) \
            if production else env['mes.route.node'].browse()
        if not node and production:
            route = production.mes_route_id or production.product_id.mes_default_route_id
            node = route.node_ids[:1] if route else node
        if not production_id or not node:
            state.count('work_reports', 'no_mo_or_node')
            continue
        if production.mes_route_id and node.route_id != production.mes_route_id:
            state.count('work_reports', 'route_mismatch')
            continue
        workcenter_id = (row['legacy_workcenter_id']
                         or (node.workcenter_ids[:1].id
                             if node.workcenter_ids else False)
                         or (production.workorder_ids[:1].workcenter_id.id
                             if production.workorder_ids else False)
                         or (node.route_id.node_ids.filtered('workcenter_ids')[:1]
                             .workcenter_ids[:1].id
                             if node.route_id.node_ids.filtered('workcenter_ids') else False)
                         or env['mrp.workcenter'].search([
                             ('company_id', 'in', [False, production.company_id.id]),
                         ], limit=1).id)
        if not workcenter_id:
            state.count('work_reports', 'no_workcenter')
            continue
        lines = participants[row['id']]
        ratios = [float(line['performance_ratio'] or 0.0) for line in lines]
        as_percent = sum(ratios) > 1.5
        rate_date = fields.Date.to_date(row['reported_at']) if row['reported_at'] else False
        rate = env['mes.node.rate'].sudo()._rate_for(node, rate_date)
        unit_price = rate.price if rate else (node.piece_unit_price or 0.0)
        if not APPLY:
            state.count('work_reports', 'would_create')
            state.count('work_report_lines', 'would_create', len(lines))
            continue
        report = Report.create({
            'mo_id': production_id,
            'node_id': node.id,
            'workcenter_id': workcenter_id,
            'route_id': node.route_id.id,
            'company_id': row['company_id'],
            'report_type': 'normal',
            'start_time': row['reported_at'] or False,
            'end_time': row['reported_at'] or False,
            'qty_good': row['qty_ok'] or 0.0,
            'qty_ng': row['qty_ng'] or 0.0,
            'qty_scrap': row['qty_scrap'] or 0.0,
            'state': 'confirmed',
        })
        if lines:
            report.write({'line_ids': [(0, 0, {
                'employee_id': line['employee_id'],
                'weight': float(line['performance_ratio'] or 0.0)
                * (1.0 if as_percent else 100.0),
                'piece_unit_price': unit_price,
                'node_rate_id': rate.id if rate else False,
            }) for line in lines if line['employee_id']]})
        report_action(env, 'mes.work.report', key, report, state, 'work_reports')
        state.count('work_report_lines', 'created', len(lines))


# ----------------------------------------------------------------------------
# phase 9: repair orders
# ----------------------------------------------------------------------------
def phase_repairs(env, state):
    if not table_exists(env.cr, 'sn_wsd_repair_order'):
        return
    rows = limit_sql(fetch(env.cr, """
        SELECT id, name, company_id, repair_mode, serial_identity_id,
               production_id, mes_order_id, route_operation_id, defect_code_id,
               defect_qty, repair_qty, reported_time, repair_user_id,
               repair_time, result, state, note
        FROM sn_wsd_repair_order
        ORDER BY id
    """))
    orders = {}
    if table_exists(env.cr, 'sn_wsd_mes_order'):
        orders = {row['id']: row['production_id'] for row in fetch(env.cr, """
            SELECT id, production_id FROM sn_wsd_mes_order
        """)}
    Repair = env['mes.repair.order']
    for row in rows:
        key = 'sn_wsd_repair_order_%s' % row['id']
        if state.get('mes.repair.order', key):
            state.count('repairs', 'already')
            continue
        production_id = row['production_id'] or orders.get(row['mes_order_id'])
        if not production_id:
            state.count('repairs', 'no_production')
            continue
        production = env['mrp.production'].browse(production_id)
        node = _node_of_production(env, production, row['route_operation_id'])
        if not node:
            state.count('repairs', 'no_node')
            continue
        unit = state.get('mes.unit', 'sn_wsd_serial_identity_%s'
                         % row['serial_identity_id'])
        defect_code = state.get(
            'mes.defect.code', 'sn_wsd_quality_defect_code_%s'
            % row['defect_code_id']) if row['defect_code_id'] else None
        if not APPLY:
            state.count('repairs', 'would_create')
            continue
        state_map = {
            'draft': 'draft', 'open': 'draft', 'pending': 'draft',
            'in_repair': 'in_repair', 'repairing': 'in_repair',
            'done': 'done', 'repaired': 'done',
            'scrapped': 'scrapped', 'scrap': 'scrapped',
        }
        repair = Repair.create({
            'name': row['name'],
            'company_id': row['company_id'],
            'mo_id': production.id,
            'product_id': production.product_id.id,
            'trigger_node_id': node.id,
            'unit_id': unit.id if unit else False,
            'repair_mode': 'single_sn' if unit else 'batch',
            'defect_code_id': defect_code.id if defect_code else False,
            'qty_ng': row['defect_qty'] or 0.0,
            'qty_repaired': row['repair_qty'] or 0.0,
            'started_at': row['reported_time'] or False,
            'completed_at': row['repair_time'] or False,
            'technician_id': row['repair_user_id'] or False,
            'state': state_map.get((row['state'] or '').strip().lower(), 'draft'),
            'root_cause': row['note'] or False,
        })
        report_action(env, 'mes.repair.order', key, repair, state, 'repairs')


# ----------------------------------------------------------------------------
# phase 10: quality inspections
# ----------------------------------------------------------------------------
def phase_inspections(env, state):
    if not table_exists(env.cr, 'sn_wsd_quality_inspection'):
        return
    rows = limit_sql(fetch(env.cr, """
        SELECT i.id, i.name, i.company_id, i.inspection_type, i.state, i.result,
               i.production_id, i.mes_order_id, i.workcenter_id,
               i.route_operation_id, i.product_id, i.lot_id, i.picking_id,
               i.sample_size, i.inspected_qty, i.defect_qty, i.inspector_id,
               i.start_time, i.finish_time, i.note
        FROM sn_wsd_quality_inspection i
        ORDER BY i.id
    """))
    lines = []
    if table_exists(env.cr, 'sn_wsd_quality_inspection_line'):
        lines = fetch(env.cr, """
            SELECT id, inspection_id, name, item_code, result, sequence, note,
                   manual_result
            FROM sn_wsd_quality_inspection_line
            ORDER BY inspection_id, sequence, id
        """)
    by_inspection = defaultdict(list)
    for line in lines:
        by_inspection[line['inspection_id']].append(line)
    orders = {}
    if table_exists(env.cr, 'sn_wsd_mes_order'):
        orders = {row['id']: row['production_id'] for row in fetch(env.cr, """
            SELECT id, production_id FROM sn_wsd_mes_order
        """)}
    stages = {'iqc', 'fai', 'ipqc', 'fqc', 'oqc'}
    Inspection = env['qms.inspection']
    for row in rows:
        key = 'sn_wsd_quality_inspection_%s' % row['id']
        if state.get('qms.inspection', key):
            state.count('inspections', 'already')
            continue
        stage = (row['inspection_type'] or '').strip().lower()
        if stage not in stages:
            state.count('inspections', 'unknown_stage')
            continue
        production_id = row['production_id'] or orders.get(row['mes_order_id'])
        production = env['mrp.production'].browse(production_id) if production_id else None
        product = env['product.product'].browse(row['product_id']) if row['product_id'] \
            else (production.product_id if production else None)
        if not product:
            state.count('inspections', 'no_product')
            continue
        if not APPLY:
            state.count('inspections', 'would_create')
            state.count('inspection_lines', 'would_create',
                        len(by_inspection[row['id']]))
            continue
        inspection = Inspection.create({
            'stage': stage,
            'company_id': row['company_id'],
            'product_id': product.id,
            'mo_id': production.id if production else False,
            'lot_id': row['lot_id'] or False,
            'picking_id': row['picking_id'] or False,
            'workcenter_id': row['workcenter_id'] or False,
            'inspector_id': row['inspector_id'] or False,
            'sample_qty': row['sample_size'] or 0.0,
            'total_qty': row['inspected_qty'] or 0.0,
            'inspected_at': row['finish_time'] or row['start_time'] or False,
            'result': 'pass' if (row['result'] or '').lower() in ('pass', 'ok', 'accept') else 'fail',
            'state': 'done' if row['state'] == 'done' else 'draft',
            'note': row['note'] or False,
            'line_ids': [(0, 0, {
                'name': line['name'] or line['item_code'] or 'Item',
                'code': line['item_code'] or False,
                'sequence': line['sequence'] or 10,
                'input_type': 'pass_fail',
                'result': 'pass' if (line['result'] or '').lower() in ('pass', 'ok') else 'fail',
                'note': line['note'] or False,
            }) for line in by_inspection[row['id']]],
        })
        report_action(env, 'qms.inspection', key, inspection, state, 'inspections')
        state.count('inspection_lines', 'created', len(by_inspection[row['id']]))


# ----------------------------------------------------------------------------
# phase 11: SMT material control (feeders, tooling, MSL rules)
# ----------------------------------------------------------------------------
def phase_smt(env, state):
    if table_exists(env.cr, 'sn_smt_feeder'):
        rows = limit_sql(fetch(env.cr, """
            SELECT id, name, feeder_sn, feeder_spec, company_id, status,
                   usage_count, usage_count_limit, last_maintenance_date,
                   maintenance_days, care_state
            FROM sn_smt_feeder
            ORDER BY id
        """))
        Feeder = env['mes.feeder']
        for row in rows:
            key = 'sn_smt_feeder_%s' % row['id']
            if state.get('mes.feeder', key):
                state.count('feeders', 'already')
                continue
            code = (row['feeder_sn'] or row['name'] or '').strip()
            if not code:
                state.count('feeders', 'no_code')
                continue
            existing = Feeder.search([
                ('code', '=', code),
                ('company_id', '=', row['company_id']),
            ], limit=1)
            if existing:
                report_action(env, 'mes.feeder', key, existing, state, 'feeders', 'matched')
                continue
            if not APPLY:
                state.count('feeders', 'would_create')
                continue
            feeder = Feeder.create({
                'code': code,
                'name': row['name'] or code,
                'company_id': row['company_id'],
                'feeder_type': (row['feeder_spec'] or '8mm').strip(),
                'brand_model': row['feeder_spec'] or False,
                'state': 'available',
                'last_maintenance_date': row['last_maintenance_date'] or False,
                'maintenance_interval_days': row['maintenance_days'] or False,
            })
            report_action(env, 'mes.feeder', key, feeder, state, 'feeders')

    if table_exists(env.cr, 'sn_tooling'):
        rows = limit_sql(fetch(env.cr, """
            SELECT t.id, t.sn, t.company_id, t.total_usage_count, t.state,
                   t.last_maintenance_date, tt.name AS type_name
            FROM sn_tooling t
            LEFT JOIN sn_tooling_type tt ON tt.id = t.type_id
            ORDER BY t.id
        """))
        Tooling = env['mes.tooling']
        for row in rows:
            key = 'sn_tooling_%s' % row['id']
            if state.get('mes.tooling', key):
                state.count('tooling', 'already')
                continue
            code = (row['sn'] or '').strip()
            if not code:
                state.count('tooling', 'no_code')
                continue
            existing = Tooling.search([
                ('code', '=', code),
                ('company_id', '=', row['company_id']),
            ], limit=1)
            if existing:
                report_action(env, 'mes.tooling', key, existing, state, 'tooling', 'matched')
                continue
            if not APPLY:
                state.count('tooling', 'would_create')
                continue
            tooling = Tooling.create({
                'code': code,
                'name': code,
                'company_id': row['company_id'],
                'tooling_type': _tooling_type(row['type_name']),
                'state': 'available',
                'total_use_count': row['total_usage_count'] or 0,
            })
            report_action(env, 'mes.tooling', key, tooling, state, 'tooling')

    if table_exists(env.cr, 'sn_msd_level'):
        rows = limit_sql(fetch(env.cr, """
            SELECT id, name, standard_exposure_minutes,
                   warning_exposure_minutes, active
            FROM sn_msd_level
            ORDER BY sequence, id
        """))
        Rule = env['mes.msl.rule']
        for row in rows:
            key = 'sn_msd_level_%s' % row['id']
            if state.get('mes.msl.rule', key):
                state.count('msl_rules', 'already')
                continue
            level = _msl_level(row['name'])
            if not level:
                state.count('msl_rules', 'no_level')
                continue
            existing = Rule.search([('msl_level', '=', level)], limit=1)
            if existing:
                report_action(env, 'mes.msl.rule', key, existing, state, 'msl_rules', 'matched')
                continue
            if not APPLY:
                state.count('msl_rules', 'would_create')
                continue
            rule = Rule.create({
                'name': row['name'] or ('MSL-%s' % level),
                'msl_level': level,
                'floor_life_hours': round((row['standard_exposure_minutes'] or 0.0) / 60.0, 2),
                'warning_hours': round((row['warning_exposure_minutes'] or 0.0) / 60.0, 2),
            })
            report_action(env, 'mes.msl.rule', key, rule, state, 'msl_rules')


def _tooling_type(type_name):
    """Map the legacy tooling type name onto the lean tooling types."""
    name = (type_name or '').lower()
    if '钢网' in name or 'stencil' in name:
        return 'stencil'
    if '刮刀' in name or 'squeegee' in name:
        return 'squeegee'
    if '载具' in name or 'carrier' in name:
        return 'smt_carrier'
    if '托盘' in name or 'pallet' in name:
        return 'wave_pallet'
    if '老化' in name or 'aging' in name:
        return 'aging_rack'
    return 'test_fixture'


def _msl_level(name):
    """Extract the J-STD-033 level from the legacy rule name (``MSL-3``, ``3``)."""
    digits = ''.join(char for char in (name or '') if char.isdigit() or char in 'aA')
    digits = digits.lower()
    if not digits:
        return False
    allowed = {'1', '2', '2a', '3', '4', '5', '5a', '6'}
    return digits if digits in allowed else False


# ----------------------------------------------------------------------------
# phase 12: equipment (maintenance.equipment + EAM)
# ----------------------------------------------------------------------------
def phase_equipment(env, state):
    if not table_exists(env.cr, 'sn_wsd_device_equipment'):
        return
    rows = limit_sql(fetch(env.cr, """
        SELECT id, name, code, company_id, equipment_type_id, location_id,
               department_id, serial_no, model, manufacturer, manufacture_date,
               commissioning_date, equipment_status
        FROM sn_wsd_device_equipment
        ORDER BY id
    """))
    Equipment = env['maintenance.equipment']
    for row in rows:
        key = 'sn_wsd_device_equipment_%s' % row['id']
        if state.get('maintenance.equipment', key):
            state.count('equipment', 'already')
            continue
        existing = Equipment.search([
            ('name', '=', row['name']),
            ('company_id', '=', row['company_id']),
        ], limit=1)
        if existing:
            report_action(env, 'maintenance.equipment', key, existing, state,
                          'equipment', 'matched')
            continue
        if not APPLY:
            state.count('equipment', 'would_create')
            continue
        equipment = Equipment.create({
            'name': row['name'] or row['code'],
            'company_id': row['company_id'],
            'serial_no': row['serial_no'] or False,
            'model': row['model'] or False,
            'assign_date': row['commissioning_date'] or row['manufacture_date'] or False,
            'note': '\n'.join(filter(None, [
                row['code'] and _('Legacy code: %s', row['code']),
                row['manufacturer'] and _('Manufacturer: %s', row['manufacturer']),
            ])) or False,
        })
        report_action(env, 'maintenance.equipment', key, equipment, state, 'equipment')


# ----------------------------------------------------------------------------
# runner
# ----------------------------------------------------------------------------
def phase_repair_units(env, state):
    """Point the migrated units at the route and node their MO really walks.

    A unit created before its MO route existed sits on the (empty) standard
    route with no current node. Once the MO route carries nodes, the unit takes
    it and the node of its latest station pass, so the open WIP shows where the
    board stands.
    """
    Unit = env['mes.unit']
    units = Unit.search([('current_node_id', '=', False)])
    for unit in units:
        route = unit.mo_id.mes_route_id
        if not route or not route.node_ids:
            continue
        last = unit.pass_log_ids.sorted(
            key=lambda log: (log.pass_time or fields.Datetime.now(), log.id))[-1:]
        node = last.node_id if last else route.node_ids[:1]
        if not APPLY:
            state.count('repair_units', 'would_update')
            continue
        unit.write({'route_id': route.id, 'current_node_id': node.id})
        state.count('repair_units', 'updated')


PHASE_FUNCTIONS = {
    'operations': phase_operations,
    'routes': phase_routes,
    'rates': phase_rates,
    'teams': phase_teams,
    'defect_codes': phase_defect_codes,
    'units': phase_units,
    'pass_logs': phase_pass_logs,
    'repair_units': phase_repair_units,
    'work_reports': phase_work_reports,
    'repairs': phase_repairs,
    'inspections': phase_inspections,
    'smt': phase_smt,
    'equipment': phase_equipment,
}


def run(env):
    state = State(env)
    print('lean MES migration: %s' % ('APPLY' if APPLY else 'DRY RUN'))
    for name, function in PHASE_FUNCTIONS.items():
        if PHASES and name not in PHASES:
            continue
        print('-- %s' % name)
        try:
            function(env, state)
        except Exception as error:  # noqa: BLE001 - one phase must not stop the rest
            state.count(name, 'phase_error')
            print('   %s failed: %s' % (name, error))
            if os.environ.get('MES_MIGRATION_TRACEBACK'):
                import traceback
                traceback.print_exc()
            env.cr.rollback()
    if APPLY:
        env.cr.commit()
    state.report()


run(env)  # noqa: F821 - provided by the Odoo shell
