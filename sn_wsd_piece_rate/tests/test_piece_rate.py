from datetime import timedelta
from psycopg2 import IntegrityError

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPieceRate(TransactionCase):
    """piece-rate 批次1：单价主数据=带生效区间的版本。

    同一 (公司,产品,工序) 只有一个版本从某一天开始；区间不得重叠；
    取价按业务日期命中区间；结束日期为空=长期有效。
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product = cls.env['product.product'].create({
            'name': 'PR-METER',
            'default_code': 'PR-METER',
        })
        cls.operation = cls.env['sn.wsd.operation'].create({
            'name': 'PR Assembly',
        })

    def _create_rate(self, price=0.3, date_start=None, date_end=None):
        return self.env['sn.wsd.piece.rate'].create({
            'product_id': self.product.id,
            'operation_id': self.operation.id,
            'price': price,
            'date_start': date_start or fields.Date.context_today(self),
            'date_end': date_end,
        })

    def _resolve(self, date):
        return self.env['sn.wsd.piece.rate']._rate_for(
            self.env.company, self.product, self.operation, date)

    def test_duplicate_start_date_rejected(self):
        self._create_rate()
        with self.assertRaises(IntegrityError):
            self._create_rate(price=0.35)

    def test_price_must_be_positive(self):
        with self.assertRaises(ValidationError):
            self._create_rate(price=0.0)

    def test_overlapping_period_rejected(self):
        today = fields.Date.context_today(self)
        self._create_rate(price=0.3, date_start=today - timedelta(days=10))
        with self.assertRaises(ValidationError):
            self._create_rate(price=0.35,
                              date_start=today - timedelta(days=5))

    def test_end_before_start_rejected(self):
        today = fields.Date.context_today(self)
        with self.assertRaises(ValidationError):
            self._create_rate(date_start=today,
                              date_end=today - timedelta(days=1))

    def test_resolution_follows_business_date(self):
        today = fields.Date.context_today(self)
        old = self._create_rate(price=0.3,
                                date_start=today - timedelta(days=10),
                                date_end=today - timedelta(days=1))
        new = self._create_rate(price=0.4, date_start=today)
        self.assertEqual(self._resolve(today).id, new.id)
        self.assertEqual(
            self._resolve(today - timedelta(days=5)).id, old.id)
        self.assertFalse(
            self._resolve(today - timedelta(days=20)),
            'A date before the first version must not resolve a rate.')

    def test_open_end_stays_valid(self):
        today = fields.Date.context_today(self)
        rate = self._create_rate(price=0.3,
                                 date_start=today - timedelta(days=10))
        self.assertEqual(
            self._resolve(today + timedelta(days=365)).id, rate.id)

    def test_change_price_opens_new_version(self):
        today = fields.Date.context_today(self)
        rate = self._create_rate(price=0.3,
                                 date_start=today - timedelta(days=10))
        new = rate._apply_price_change(0.35, today)
        self.assertEqual(rate.date_end, today - timedelta(days=1))
        self.assertEqual(new.date_start, today)
        self.assertFalse(new.date_end)
        self.assertEqual(self._resolve(today).id, new.id)
        self.assertEqual(
            self._resolve(today - timedelta(days=3)).id, rate.id)
