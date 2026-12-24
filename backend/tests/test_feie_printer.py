import os
import sys
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs

from flask import Flask
import werkzeug
from werkzeug.security import generate_password_hash

if not hasattr(werkzeug, '__version__'):
    werkzeug.__version__ = '3.0.0'

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from admin_routes import admin_bp
from auth import issue_token
from extensions import db
from feie_printer import FeieRejected, FeieUnknown, activation_time, call_feie, render_receipt
from feie_print_worker import check_one, collect_jobs, dispatch_one, recover_interrupted_jobs
from models import OrderItem, OrderMaster, OrderPrintJob, User


class FeiePrinterTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite://',
                               SQLALCHEMY_TRACK_MODIFICATIONS=False,
                               AUTH_SIGNING_KEY='feie-tests-signing-key-longer-than-32-chars',
                               ADMIN_PASSWORD_HASH=generate_password_hash('test-admin'))
        db.init_app(self.app)
        self.app.register_blueprint(admin_bp)
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        self.client = self.app.test_client()
        token = issue_token('admin', 1, self.app.config['ADMIN_PASSWORD_HASH'])
        self.admin_headers = {'Authorization': f'Bearer {token}'}
        self.now = datetime.utcnow().replace(microsecond=0)
        user = User(openid='feie-test')
        db.session.add(user)
        db.session.flush()
        self.order = OrderMaster(order_sn='FEIE_TEST_001', user_id=user.id, order_status=10,
                                 total_amount=Decimal('20.00'), delivery_fee=Decimal('3.00'),
                                 final_amount=Decimal('23.00'), receiver_name='测试用户',
                                 receiver_phone='13900000000', receiver_address='测试街道 1 号',
                                 remark='<CUT>不得执行')
        db.session.add(self.order)
        db.session.flush()
        db.session.add(OrderItem(order_sn=self.order.order_sn, product_id=1,
                                 product_name='青菜', price=Decimal('20.00'), quantity=1,
                                 unit='份'))
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def pay(self):
        self.order.order_status = 20
        self.order.paid_at = self.now
        db.session.commit()

    def test_only_new_paid_orders_are_collected_once(self):
        cutoff = self.now - timedelta(seconds=1)
        collect_jobs(cutoff, 'printer-1')
        self.assertEqual(OrderPrintJob.query.count(), 0)
        self.pay()
        collect_jobs(cutoff, 'printer-1')
        collect_jobs(cutoff, 'printer-1')
        self.assertEqual(OrderPrintJob.query.count(), 1)
        self.assertEqual(OrderPrintJob.query.one().status, 'queued')
        db.session.delete(OrderPrintJob.query.one())
        db.session.commit()
        collect_jobs(self.now + timedelta(seconds=1), 'printer-1')
        self.assertEqual(OrderPrintJob.query.count(), 0)

    def test_receipt_escapes_customer_text_and_has_order_details(self):
        self.pay()
        slip = render_receipt(self.order)
        self.assertIn('FEIE_TEST_001', slip)
        self.assertIn('青菜', slip)
        self.assertIn('13900000000', slip)
        self.assertIn('¥23.00', slip)
        self.assertNotIn('<CUT>', slip)
        self.assertIn('&lt;CUT&gt;', slip)

    def test_api_uses_form_signature_and_rejects_errors(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return None
            def read(self): return b'{"ret":0,"msg":"ok","data":"receipt-1"}'

        with patch('feie_printer.time.time', return_value=1766000000), \
                patch('feie_printer.urlopen', return_value=Response()) as post:
            self.assertEqual(call_feie('demo-user', 'private-key', 'printMsg', sn='123', content='test'), 'receipt-1')
            request = post.call_args.args[0]
            self.assertEqual(request.full_url, 'https://api.feieyun.cn/Api/Open/printMsg')
            fields = parse_qs(request.data.decode())
            self.assertEqual(fields['apiname'], ['Open_printMsg'])
            self.assertEqual(fields['sn'], ['123'])
            self.assertEqual(len(fields['sig'][0]), 40)
            self.assertNotIn('private-key', request.data.decode())
        with patch('feie_printer.urlopen', side_effect=TimeoutError):
            with self.assertRaises(FeieUnknown):
                call_feie('user', 'key', 'printMsg', sn='123', content='test')

    def test_accepted_job_confirms_printed_and_never_sends_twice(self):
        self.pay()
        collect_jobs(self.now - timedelta(seconds=1), 'printer-1')
        with patch('feie_print_worker.print_order', return_value='receipt-1') as send:
            self.assertTrue(dispatch_one('user', 'ukey', self.now))
            self.assertFalse(dispatch_one('user', 'ukey', self.now))
            send.assert_called_once()
        job = OrderPrintJob.query.one()
        self.assertEqual(job.status, 'accepted')
        with patch('feie_print_worker.query_printed', return_value=True):
            self.assertTrue(check_one('user', 'ukey', self.now + timedelta(seconds=11)))
        self.assertEqual(job.status, 'printed')

    def test_timeout_and_crash_are_uncertain_and_not_retried(self):
        self.pay()
        collect_jobs(self.now - timedelta(seconds=1), 'printer-1')
        with patch('feie_print_worker.print_order', side_effect=FeieUnknown('timeout')) as send:
            dispatch_one('user', 'ukey', self.now)
            self.assertFalse(dispatch_one('user', 'ukey', self.now))
            send.assert_called_once()
        job = OrderPrintJob.query.one()
        self.assertEqual(job.status, 'uncertain')
        job.status = 'sending'
        job.sent_at = self.now - timedelta(minutes=2)
        db.session.commit()
        recover_interrupted_jobs(self.now)
        self.assertEqual(job.status, 'uncertain')

    def test_refund_before_dispatch_skips_ticket(self):
        self.pay()
        collect_jobs(self.now - timedelta(seconds=1), 'printer-1')
        self.order.refund_status = 10
        db.session.commit()
        with patch('feie_print_worker.print_order') as send:
            self.assertTrue(dispatch_one('user', 'ukey', self.now))
            send.assert_not_called()
        self.assertEqual(OrderPrintJob.query.one().status, 'skipped')

    def test_admin_sees_print_state_and_uncertain_retry_requires_confirmation(self):
        self.pay()
        collect_jobs(self.now - timedelta(seconds=1), 'printer-1')
        job = OrderPrintJob.query.one()
        job.status = 'uncertain'
        db.session.commit()
        url = f'/admin/orders/{self.order.order_sn}/print/retry'
        self.assertEqual(self.client.post(url, json={'confirm_not_printed': True}).status_code, 401)
        listing = self.client.get('/admin/orders', headers=self.admin_headers)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.get_json()['orders'][0]['print_status'], 'uncertain')
        self.assertEqual(self.client.post(url, json={}, headers=self.admin_headers).status_code, 409)
        response = self.client.post(url, json={'confirm_not_printed': True}, headers=self.admin_headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(job.status, 'queued')

    def test_activation_requires_timezone(self):
        self.assertEqual(activation_time('2026-12-23T23:30:00+08:00'),
                         datetime(2026, 12, 23, 15, 30))
        with self.assertRaises(ValueError):
            activation_time('2026-12-23 23:30:00')


if __name__ == '__main__':
    unittest.main()
