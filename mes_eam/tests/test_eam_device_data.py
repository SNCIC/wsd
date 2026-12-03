# Part of Odoo. See LICENSE file for full copyright and licensing details.

import json
from datetime import datetime

from odoo import fields
from odoo.tests import HttpCase, TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestEamDeviceDataModels(TransactionCase):
    """Reflow / wave / aging collection models: zone packets, aging points
    and the optional best-effort link to the EAM equipment ledger."""

    def test_01_reflow_and_wave_zone_packets(self):
        reflow = self.env['sn.wsd.device.reflow.record'].create({
            'device_sn': 'EQ-RFL-01',
            'collect_time': datetime(2026, 11, 2, 0, 30),
            'zone_line_ids': [
                fields.Command.create({'zone_name': 'Zone 1', 'temperature': 150.5}),
                fields.Command.create({'zone_name': 'Zone 8', 'temperature': 245.0}),
                fields.Command.create({'zone_name': 'Cooling', 'temperature': 80.0}),
            ],
        })
        self.assertEqual(reflow.zone_count, 3)
        self.assertEqual(
            {z.zone_name: z.temperature for z in reflow.zone_line_ids},
            {'Zone 1': 150.5, 'Zone 8': 245.0, 'Cooling': 80.0},
        )
        self.assertEqual(reflow.display_name, 'EQ-RFL-01')

        wave = self.env['sn.wsd.device.wave.record'].create({
            'device_sn': 'EQ-WAV-01',
            'collect_time': datetime(2026, 11, 2, 1, 0),
            'zone_line_ids': [
                fields.Command.create({'zone_name': 'Preheat 1', 'temperature': 110.0}),
                fields.Command.create({'zone_name': 'Solder Pot', 'temperature': 250.0}),
            ],
        })
        self.assertEqual(wave.zone_count, 2)
        self.assertEqual(wave.zone_line_ids[1].temperature, 250.0)

        # deleting a packet cascades onto its zone lines
        reflow.unlink()
        self.assertFalse(self.env['sn.wsd.device.reflow.zone'].search([
            ('reflow_record_id', '=', reflow.id)]))

    def test_02_aging_point(self):
        aging = self.env['sn.wsd.device.aging.record'].create({
            'device_sn': 'AGE-ROOM-01',
            'collect_time': datetime(2026, 11, 2, 2, 15),
            'temperature': 70.5,
        })
        self.assertEqual(aging.temperature, 70.5)
        self.assertEqual(aging.company_id, self.env.company)
        self.assertEqual(aging.display_name, 'AGE-ROOM-01')

    def test_03_equipment_link_best_effort(self):
        """device_sn links to maintenance.equipment when the ledger exists,
        and packets are still stored when it does not."""
        equipment = self.env['maintenance.equipment'].create({
            'name': 'Reflow Oven 10-Zone',
            'equipment_code': 'EQ-RFL-LINK-01',
            'asset_class': 'production',
        })
        linked = self.env['sn.wsd.device.reflow.record'].create({
            'device_sn': 'EQ-RFL-LINK-01',
            'collect_time': datetime(2026, 11, 2, 3, 0),
            'zone_line_ids': [
                fields.Command.create({'zone_name': 'Zone 1', 'temperature': 150.0}),
            ],
        })
        self.assertEqual(linked.equipment_id, equipment)

        # Unknown device code: no ledger entry, but the packet is saved.
        orphan = self.env['sn.wsd.device.aging.record'].create({
            'device_sn': 'UNKNOWN-DEV-99',
            'collect_time': datetime(2026, 11, 2, 3, 30),
            'temperature': 65.0,
        })
        self.assertFalse(orphan.equipment_id)
        self.assertTrue(orphan.device_sn)

        # An explicit equipment_id is never overridden by the auto-match.
        other = self.env['maintenance.equipment'].create({
            'name': 'Aging Room Chamber 2',
            'equipment_code': 'EQ-AGE-LINK-02',
            'asset_class': 'auxiliary',
        })
        forced = self.env['sn.wsd.device.aging.record'].create({
            'device_sn': 'EQ-AGE-LINK-02',
            'collect_time': datetime(2026, 11, 2, 4, 0),
            'temperature': 68.0,
            'equipment_id': other.id,
        })
        self.assertEqual(forced.equipment_id, other)


@tagged('post_install', '-at_install')
class TestEamDeviceDataApi(HttpCase):
    """Login-free collection endpoints wire contract:
    POST /api/device/{reflow,wave,aging} -> 200 {"code": 200, ...} / 400."""

    def _post(self, url, body):
        return self.url_open(
            url, data=body, headers={'Content-Type': 'application/json'})

    def test_10_reflow_endpoint(self):
        res = self._post('/api/device/reflow', json.dumps({
            'device_sn': 'RFL-API-01',
            'collect_time': '2026-11-02T08:30:00',
            'zones': {'Zone 1': 150.5, 'Zone 8': 245.0},
        }))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {'code': 200, 'message': 'Saved successfully'})
        record = self.env['sn.wsd.device.reflow.record'].search([
            ('device_sn', '=', 'RFL-API-01')], limit=1)
        self.assertTrue(record)
        # device wall clock (Asia/Shanghai) is stored as real UTC
        self.assertEqual(record.collect_time, datetime(2026, 11, 2, 0, 30))
        self.assertEqual(record.zone_count, 2)
        self.assertEqual(
            {z.zone_name: z.temperature for z in record.zone_line_ids},
            {'Zone 1': 150.5, 'Zone 8': 245.0},
        )
        self.assertFalse(record.equipment_id)

    def test_20_wave_endpoint(self):
        res = self._post('/api/device/wave', json.dumps({
            'device_sn': 'WAV-API-01',
            'collect_time': '2026-11-02T00:30:00Z',
            'zones': {'Preheat 1': 110.0, 'Solder Pot': 250.0},
        }))
        self.assertEqual(res.status_code, 200)
        record = self.env['sn.wsd.device.wave.record'].search([
            ('device_sn', '=', 'WAV-API-01')], limit=1)
        self.assertTrue(record)
        # a timestamp carrying an offset is converted as is
        self.assertEqual(record.collect_time, datetime(2026, 11, 2, 0, 30))
        self.assertEqual(record.zone_count, 2)

    def test_30_aging_endpoint(self):
        res = self._post('/api/device/aging', json.dumps({
            'device_sn': 'AGE-API-01',
            'collect_time': '2026-11-02T09:00:00',
            'temperature': 70.5,
        }))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {'code': 200, 'message': 'Saved successfully'})
        record = self.env['sn.wsd.device.aging.record'].search([
            ('device_sn', '=', 'AGE-API-01')], limit=1)
        self.assertTrue(record)
        self.assertEqual(record.temperature, 70.5)
        self.assertEqual(record.collect_time, datetime(2026, 11, 2, 1, 0))
        self.assertTrue(record.company_id)

    def test_40_zone_packet_validation(self):
        # non-JSON body
        res = self._post('/api/device/reflow', 'not-json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 400)
        # missing device_sn
        res = self._post('/api/device/reflow', json.dumps({
            'collect_time': '2026-11-02T08:30:00', 'zones': {'Zone 1': 150.0}}))
        self.assertEqual(res.status_code, 400)
        self.assertIn('device_sn', res.json()['message'])
        # invalid collect_time
        res = self._post('/api/device/reflow', json.dumps({
            'device_sn': 'RFL-API-ERR',
            'collect_time': 'not-a-date', 'zones': {'Zone 1': 150.0}}))
        self.assertEqual(res.status_code, 400)
        self.assertIn('collect_time', res.json()['message'])
        # missing zones
        res = self._post('/api/device/reflow', json.dumps({
            'device_sn': 'RFL-API-ERR', 'collect_time': '2026-11-02T08:30:00'}))
        self.assertEqual(res.status_code, 400)
        self.assertIn('zones', res.json()['message'])
        # non-numeric zone temperature
        res = self._post('/api/device/wave', json.dumps({
            'device_sn': 'WAV-API-ERR',
            'collect_time': '2026-11-02T08:30:00',
            'zones': {'Preheat 1': 'hot'}}))
        self.assertEqual(res.status_code, 400)
        self.assertIn('temperature', res.json()['message'])

    def test_50_aging_validation(self):
        # non-numeric temperature
        res = self._post('/api/device/aging', json.dumps({
            'device_sn': 'AGE-API-ERR',
            'collect_time': '2026-11-02T08:30:00',
            'temperature': 'hot'}))
        self.assertEqual(res.status_code, 400)
        self.assertIn('temperature', res.json()['message'])
        # missing device_sn
        res = self._post('/api/device/aging', json.dumps({
            'collect_time': '2026-11-02T08:30:00', 'temperature': 70.5}))
        self.assertEqual(res.status_code, 400)
        self.assertIn('device_sn', res.json()['message'])
        # invalid collect_time
        res = self._post('/api/device/aging', json.dumps({
            'device_sn': 'AGE-API-ERR', 'collect_time': 'not-a-date', 'temperature': 70.5}))
        self.assertEqual(res.status_code, 400)
        self.assertIn('collect_time', res.json()['message'])

    def test_60_reflow_endpoint_links_equipment_ledger(self):
        equipment = self.env['maintenance.equipment'].create({
            'name': 'API Reflow Oven',
            'equipment_code': 'RFL-API-LINK-01',
            'asset_class': 'production',
        })
        res = self._post('/api/device/reflow', json.dumps({
            'device_sn': 'RFL-API-LINK-01',
            'collect_time': '2026-11-02T10:00:00',
            'zones': {'Zone 1': 150.0},
        }))
        self.assertEqual(res.status_code, 200)
        record = self.env['sn.wsd.device.reflow.record'].search([
            ('device_sn', '=', 'RFL-API-LINK-01')], limit=1)
        self.assertEqual(record.equipment_id, equipment)
