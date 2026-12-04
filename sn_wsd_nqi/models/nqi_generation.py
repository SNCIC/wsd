"""Generation layer: tolerant birth hooks on MES write paths.

Every hook is wrapped in try/except so an NQI failure NEVER breaks the
station-pass / binding transaction; missed rows are recovered by the
watermark cron worker (nqi_worker). Idempotency uses event anchors
(one mirror row per source event, unique constraint on the anchor), so
replayed events and cron/hook races collapse to a single row.

Phase 3 (lean MES kernel): the hooks now sit on the kernel write paths
instead of the retired sn_wsd_* MES stack:

* ``mes.pass.log`` create         station pass (was sn.wsd.serial.operation.history)
* ``mes.unit.component`` create   board / component assembly (was
                                  sn.wsd.serial.binding machine bindings
                                  and sn.wsd.meter.component.binding)
* ``mes.code.binding.log`` create nameplate binding (was the nameplate
                                  half of sn.wsd.serial.binding)
"""
import json
import logging

from odoo import api, fields, models

_logger = logging.getLogger(__name__)

DATETIME_FORMAT = '%Y-%m-%d %H:%M:%S'

# bare-INSERT enqueue for the hot path (see hook docstring): no ORM
# machinery, no flush pull-forward of the pending pass rows
_ENQUEUE_SQL = (
    "INSERT INTO sn_wsd_nqi_birth_queue "
    "(company_id, source_model, source_ids, create_uid, create_date, "
    " write_uid, write_date) VALUES (%s, %s, %s, %s, "
    "now() AT TIME ZONE 'UTC', %s, now() AT TIME ZONE 'UTC')")


def _enqueue_birth(cr, uid, company_id, source_model, source_ids):
    cr.execute(_ENQUEUE_SQL, (
        company_id, source_model, json.dumps(source_ids), uid, uid))


def _fmt(dt):
    return dt.strftime(DATETIME_FORMAT) if dt else ''


def _birth_company_id(source_model, records):
    """Company of a birth event batch. Unit components carry no company
    column of their own: they belong to the parent unit's company."""
    record = records[0]
    if source_model == 'mes.unit.component':
        return record.parent_unit_id.company_id.id
    return record.company_id.id


class NqiGenerationIdempotency(models.AbstractModel):
    """Shared helpers for the birth hooks."""
    _name = 'sn.wsd.nqi.generation.mixin'
    _description = 'NQI Generation Helpers'

    @api.model
    def _nqi_create_if_new(self, model_name, vals, key_field):
        """Create a row unless its event anchor already has one.

        Pre-filter by the (indexed, unique) anchor; the rare race is
        caught by the constraint itself via a savepoint, so concurrent
        creators collapse to exactly one row without raising outward.
        """
        target = self.env[model_name].sudo()
        existing = target.search([(key_field, '=', vals[key_field])], limit=1)
        if existing:
            return existing
        created = self.env['sn.wsd.nqi.worker']._nqi_guarded(
            lambda: target.create(vals),
            'birth row (%s %s)' % (model_name, vals.get(key_field)))
        return target.browse() if isinstance(created, Exception) else created


    @api.model
    def _nqi_create_batch_if_new(self, model_name, vals_list, key_field):
        """Batched idempotent create: one pre-filter search, one multi
        insert, one savepoint; a rare race falls back to row-by-row
        skipping (constraint collapses duplicates)."""
        if not vals_list:
            return self.env[model_name]
        target = self.env[model_name].sudo()
        keys = [vals[key_field] for vals in vals_list]
        existing = set(target.search(
            [(key_field, 'in', keys)]).mapped(key_field))
        todo = [vals for vals in vals_list
                if vals[key_field] not in existing]
        if not todo:
            return target.browse()
        created = self.env['sn.wsd.nqi.worker']._nqi_guarded(
            lambda: target.create(todo),
            'birth batch (%s, %s rows)' % (model_name, len(todo)))
        if not isinstance(created, Exception):
            return created
        # something in the batch already exists (a concurrent creator):
        # retry row by row
        created = target.browse()
        for vals in todo:
            created |= self._nqi_create_if_new(
                model_name, vals, key_field)
        return created

    @api.model
    def _nqi_is_output_pass(self, record):
        """True when this pass completes the unit's route.

        The lean kernel marks completion by the route graph: a pass at
        a node without outgoing pass/sample edges is the unit's output
        pass (the equivalent of the retired "daily output operation").
        """
        node = record.node_id
        if not node:
            return False
        return not node.outgoing_edge_ids.filtered(
            lambda edge: edge.condition_type in ('pass', 'sample'))

    @api.model
    def _nqi_birth_mounting_rows(self, model_name, records):
        """One process row per judged station pass, axis by product kind."""
        board = model_name == 'sn.wsd.nqi.fit.pcb.mounting'
        worker = self.env['sn.wsd.nqi.worker']
        Equipment = self.env['maintenance.equipment'].sudo()
        plan_codes = {}
        device_codes = {}
        batch = []
        for record in records.sudo():
            order = record.mo_id
            sn = record.unit_id
            if not order or not sn or not record.result:
                continue
            kind = order.product_id._nqi_product_kind()
            if board != (kind == 'board'):
                continue
            sequence = ''
            if record.node_id:
                sequence = str(record.node_id.sequence or '')
            # device chain: the equipment interlocked with the work
            # center (maintenance.equipment.workcenter_id), else the
            # station code of the work center
            workcenter = record.workcenter_id
            device_code = ''
            if workcenter:
                if workcenter.id not in device_codes:
                    equipment = Equipment.search([
                        ('workcenter_id', '=', workcenter.id)], limit=1)
                    device_codes[workcenter.id] = (
                        equipment.equipment_code or ''
                        if equipment else '')
                device_code = (
                    device_codes[workcenter.id]
                    or workcenter.station_code
                    or workcenter.code or '')
            values = {
                'company_id': record.company_id.id,
                'pass_log_id': record.id,
                'para_index': sequence,
                'operator_code': record.operator_id.login or '',
                'device_code': device_code,
                'detect_date': _fmt(record.pass_time),
            }
            values['make_plan_code'] = worker._resolve_plan_code(
                order, plan_codes)
            values['pcb_code' if board else 'serial_no'] = sn.sn
            batch.append(values)
        self._nqi_create_batch_if_new(
            model_name, batch, 'pass_log_id')


class NqiFitMeterInfoBirth(models.Model):
    _inherit = 'sn.wsd.nqi.fit.meter.info'

    pass_log_id = fields.Many2one(
        'mes.pass.log', string='Output Pass Log',
        index=True, ondelete='set null')

    _output_pass_uniq = models.Constraint(
        'unique(company_id, pass_log_id)',
        'One mirror row per output pass event.')

    @api.model
    def _nqi_birth_from_pass_logs(self, records):
        """Asset rows born when a machine-kind SN passes its output op."""
        helpers = self.env['sn.wsd.nqi.generation.mixin']
        worker = self.env['sn.wsd.nqi.worker']
        plan_codes = {}
        batch = []
        for record in records.sudo():
            order = record.mo_id
            unit = record.unit_id
            if not order or not unit or record.result != 'pass':
                continue
            if not helpers._nqi_is_output_pass(record):
                continue
            if order.product_id._nqi_product_kind() != 'machine':
                continue
            values = {
                'company_id': record.company_id.id,
                'pass_log_id': record.id,
                'unit_id': unit.id,
                'serial_no': unit.sn,
                'status': '1',
            }
            values['make_plan_no'] = worker._resolve_plan_code(
                order, plan_codes)
            batch.append(values)
        helpers._nqi_create_batch_if_new(
            'sn.wsd.nqi.fit.meter.info', batch, 'pass_log_id')


class NqiFitMeterInfoNameplateBirth(models.Model):
    _inherit = 'sn.wsd.nqi.fit.meter.info'

    @api.model
    def _nqi_birth_from_nameplate_logs(self, records):
        """A nameplate binding makes the barcode of its meter knowable:
        complete the asset rows that were still waiting for it."""
        logs = records.sudo().filtered(
            lambda log: log.action == 'bind_nameplate')
        machines = logs.mapped('unit_id.sn')
        if not machines:
            return
        worker = self.env['sn.wsd.nqi.worker']
        assets = self.sudo().search([
            ('serial_no', 'in', machines), ('barcode', '=', False),
            ('push_state', '!=', 'pushed')])
        for asset in assets:
            worker._enrich_asset_row(asset)


class NqiFitMountingBirthBoard(models.Model):
    _inherit = 'sn.wsd.nqi.fit.pcb.mounting'

    pass_log_id = fields.Many2one(
        'mes.pass.log', string='Pass Log',
        index=True, ondelete='set null')

    _history_uniq = models.Constraint(
        'unique(company_id, pass_log_id)',
        'One mirror row per station pass event.')

    @api.model
    def _nqi_birth_mounting(self, records):
        self.env['sn.wsd.nqi.generation.mixin']._nqi_birth_mounting_rows(
            'sn.wsd.nqi.fit.pcb.mounting', records)


class NqiFitMountingBirthMachine(models.Model):
    _inherit = 'sn.wsd.nqi.fit.meter.mounting'

    pass_log_id = fields.Many2one(
        'mes.pass.log', string='Pass Log',
        index=True, ondelete='set null')

    _history_uniq = models.Constraint(
        'unique(company_id, pass_log_id)',
        'One mirror row per station pass event.')

    @api.model
    def _nqi_birth_mounting(self, records):
        self.env['sn.wsd.nqi.generation.mixin']._nqi_birth_mounting_rows(
            'sn.wsd.nqi.fit.meter.mounting', records)


class NqiFitBridgeBirthFromQueue(models.Model):
    _inherit = 'sn.wsd.nqi.fit.pcb.serial.bind'

    @api.model
    def _nqi_birth_from_components(self, records):
        """Bridge rows born when a board unit is assembled into a
        machine unit (mes.unit.component with a child unit)."""
        helpers = self.env['sn.wsd.nqi.generation.mixin']
        batch = []
        for record in records.sudo():
            board = record.child_unit_id
            machine = record.parent_unit_id
            if not board or not machine:
                continue
            batch.append({
                'company_id': machine.company_id.id,
                'component_id': record.id,
                'serial_no': machine.sn,
                'pcb_code': board.sn,
            })
        helpers._nqi_create_batch_if_new(
            'sn.wsd.nqi.fit.pcb.serial.bind', batch, 'component_id')


class NqiFitComponentBirthFromQueue(models.Model):
    _inherit = 'sn.wsd.nqi.fit.component.bind'

    @api.model
    def _nqi_birth_from_component_bindings(self, records):
        """Component rows born when a keyed component (SN / lot / bare
        product, no child unit) is assembled onto a unit."""
        helpers = self.env['sn.wsd.nqi.generation.mixin']
        batch = []
        for record in records.sudo():
            parent = record.parent_unit_id
            if not parent or record.child_unit_id:
                # board assembly events feed the bridge mirror instead
                continue
            batch.append({
                'company_id': parent.company_id.id,
                'component_id': record.id,
                'pcb_code': parent.sn,
            })
        helpers._nqi_create_batch_if_new(
            'sn.wsd.nqi.fit.component.bind', batch,
            'component_id')


class MesPassLogNqi(models.Model):
    _inherit = 'mes.pass.log'

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if self.env.context.get('nqi_skip_birth'):
            return records
        try:
            # raw INSERT on the hot path: an ORM create here pulls the
            # pending pass-row flushes into the transaction and costs
            # ~0.5ms/pass; the queue row needs none of that machinery
            _enqueue_birth(self.env.cr, self.env.uid, _birth_company_id('mes.pass.log', records), 'mes.pass.log', records.ids)
        except Exception as exc:  # noqa: BLE001 -- never break a pass
            _logger.warning('NQI birth enqueue failed: %s', exc)
        return records


class NqiFitBridgeBirth(models.Model):
    _inherit = 'sn.wsd.nqi.fit.pcb.serial.bind'

    component_id = fields.Many2one(
        'mes.unit.component', string='Component Assembly Event',
        index=True, ondelete='set null')

    _component_uniq = models.Constraint(
        'unique(company_id, component_id)',
        'One mirror row per component assembly event.')


class MesUnitComponentNqi(models.Model):
    _inherit = 'mes.unit.component'

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        try:
            _enqueue_birth(self.env.cr, self.env.uid, _birth_company_id('mes.unit.component', records), 'mes.unit.component', records.ids)
        except Exception as exc:  # noqa: BLE001
            _logger.warning('NQI component enqueue failed: %s', exc)
        return records


class NqiFitComponentBindBirth(models.Model):
    _inherit = 'sn.wsd.nqi.fit.component.bind'

    component_id = fields.Many2one(
        'mes.unit.component', string='Component Assembly Event',
        index=True, ondelete='set null')

    _component_binding_uniq = models.Constraint(
        'unique(company_id, component_id)',
        'One mirror row per component assembly event.')


class MesCodeBindingLogNqi(models.Model):
    _inherit = 'mes.code.binding.log'

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        try:
            nameplates = records.filtered(
                lambda log: log.action == 'bind_nameplate')
            if nameplates:
                # a nameplate binding completes pending asset rows
                _enqueue_birth(self.env.cr, self.env.uid, nameplates[0].company_id.id, 'mes.code.binding.log', nameplates.ids)
        except Exception as exc:  # noqa: BLE001
            _logger.warning('NQI nameplate enqueue failed: %s', exc)
        return records
