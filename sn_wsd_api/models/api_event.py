"""Idempotency ledger for device-API resend protection.

Devices retry whole HTTP calls on transient network faults, and the
station device pushes several SNs in parallel. A resend carrying the same
external event id (``external_event_id`` / ``event_id`` on scan-pass,
``logCode`` on AOI, ``externalEventId`` on unbind) is answered from this
ledger with the stored response of the first successful call -- the
station can never be passed twice by the same device event.
"""

from odoo import fields, models


class SnWsdApiEvent(models.Model):
    _name = 'sn.wsd.api.event'
    _description = 'Device API Idempotency Event'
    _order = 'id desc'
    _rec_name = 'external_event_id'

    _event_uniq = models.UniqueIndex('(external_event_id, endpoint, company_id)')

    external_event_id = fields.Char(
        string='External Event ID', required=True, index=True,
        help='Device-side idempotency key (external_event_id / event_id / '
             'logCode / externalEventId).')
    endpoint = fields.Char(string='API Path', required=True, index=True)
    source_system = fields.Char(string='Source System', index=True)
    company_id = fields.Many2one(
        'res.company', string='Company', required=True, index=True,
        default=lambda self: self.env.company)
    sn = fields.Char(
        string='SN', index=True,
        help='Unit SN the event applied to (internal SN).')
    response = fields.Json(
        string='Stored Response',
        help='Response body returned by the first call; replays return it '
             'verbatim.')
    pass_log_id = fields.Many2one(
        'mes.pass.log', string='Pass Log', ondelete='set null',
        index='btree_not_null', readonly=True)
    test_record_id = fields.Many2one(
        'mes.test.record', string='Test Record', ondelete='set null',
        index='btree_not_null', readonly=True)
