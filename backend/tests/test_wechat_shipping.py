import os
import sys
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from flask import Flask
import werkzeug
from werkzeug.security import generate_password_hash

if not hasattr(werkzeug, '__version__'):
    werkzeug.__version__ = '3.0.0'

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from extensions import db
from admin_routes import admin_bp
from auth import issue_token
from models import OrderItem, OrderMaster, User, WeChatShippingJob
from wechat_shipping_worker import collect_jobs, process_one


class WeChatShippingTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(SQLALCHEMY_DATABASE_URI='sqlite://', SQLALCHEMY_TRACK_MODIFICATIONS=False,
                               WECHAT_PAY_MCHID='mch-1',
                               AUTH_SIGNING_KEY='shipping-tests-signing-key-longer-than-32-chars',
                               ADMIN_PASSWORD_HASH=generate_password_hash('test-admin'))
        db.init_app(self.app)
        self.app.register_blueprint(admin_bp)
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        user = User(openid='payer-1')
        db.session.add(user)
        db.session.flush()
        self.order = OrderMaster(order_sn='ORDER_1', user_id=user.id, order_status=20,
                                 paid_at=datetime.utcnow(), transaction_id='wx-transaction-1',
                                 final_amount=Decimal('10.00'))
        db.session.add(self.order)
        db.session.add(OrderItem(order_sn='ORDER_1', product_id=1, product_name='青菜',
                                 price=Decimal('10.00'), quantity=2, unit='份'))
        db.session.commit()
        self.remote = {'transaction_id': 'wx-transaction-1', 'merchant_trade_no': 'ORDER_1',
                       'merchant_id': 'mch-1', 'openid': 'payer-1', 'paid_amount': 1000,
                       'order_state': 1}

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def ship(self):
        self.order.order_status = 30
        db.session.commit()
        collect_jobs()
        return db.session.get(WeChatShippingJob, 'ORDER_1')

    def test_only_dispatched_orders_are_collected(self):
        collect_jobs()
        self.assertIsNone(db.session.get(WeChatShippingJob, 'ORDER_1'))
        self.ship()
        collect_jobs()
        self.assertEqual(WeChatShippingJob.query.count(), 1)

    def test_same_city_order_uploads_once(self):
        job = self.ship()
        with patch('wechat_shipping_worker.get_shipping_order', return_value=self.remote), \
                patch('wechat_shipping_worker.upload_same_city_shipping') as upload:
            self.assertTrue(process_one())
            self.assertFalse(process_one())
        self.assertEqual(job.status, 'synced')
        upload.assert_called_once_with(self.order)

    def test_existing_manual_upload_is_not_reuploaded(self):
        job = self.ship()
        self.remote['order_state'] = 2
        with patch('wechat_shipping_worker.get_shipping_order', return_value=self.remote), \
                patch('wechat_shipping_worker.upload_same_city_shipping') as upload:
            process_one()
        self.assertEqual(job.status, 'synced')
        upload.assert_not_called()

    def test_ambiguous_upload_is_checked_before_retry(self):
        job = self.ship()
        now = datetime.utcnow()
        with patch('wechat_shipping_worker.get_shipping_order', return_value=self.remote), \
                patch('wechat_shipping_worker.upload_same_city_shipping', side_effect=TimeoutError):
            process_one(now)
        self.assertEqual(job.status, 'retry')
        self.assertFalse(process_one(now))
        self.remote['order_state'] = 2
        with patch('wechat_shipping_worker.get_shipping_order', return_value=self.remote), \
                patch('wechat_shipping_worker.upload_same_city_shipping') as upload:
            process_one(now + timedelta(minutes=3))
        self.assertEqual(job.status, 'synced')
        upload.assert_not_called()

    def test_refund_stops_upload(self):
        job = self.ship()
        self.order.refund_status = 10
        db.session.commit()
        with patch('wechat_shipping_worker.get_shipping_order') as query:
            process_one()
        self.assertEqual(job.status, 'skipped')
        query.assert_not_called()

    def test_remote_identity_mismatch_fails_closed(self):
        job = self.ship()
        self.remote['openid'] = 'someone-else'
        with patch('wechat_shipping_worker.get_shipping_order', return_value=self.remote), \
                patch('wechat_shipping_worker.upload_same_city_shipping') as upload:
            process_one()
        self.assertEqual(job.status, 'failed')
        upload.assert_not_called()

    def test_remote_refund_is_not_uploaded(self):
        job = self.ship()
        self.remote['order_state'] = 5
        with patch('wechat_shipping_worker.get_shipping_order', return_value=self.remote), \
                patch('wechat_shipping_worker.upload_same_city_shipping') as upload:
            process_one()
        self.assertEqual(job.status, 'skipped')
        upload.assert_not_called()

    def test_admin_can_see_failure_and_retry_after_fix(self):
        job = self.ship()
        job.status = 'failed'
        job.last_error = '接口权限不足'
        db.session.commit()
        client = self.app.test_client()
        path = '/admin/orders/ORDER_1/wechat-shipping/retry'
        self.assertEqual(client.post(path).status_code, 401)
        token = issue_token('admin', 1, self.app.config['ADMIN_PASSWORD_HASH'])
        headers = {'Authorization': f'Bearer {token}'}
        orders = client.get('/admin/orders', headers=headers).get_json()['orders']
        self.assertEqual(orders[0]['wechat_shipping_status'], 'failed')
        self.assertEqual(orders[0]['wechat_shipping_error'], '接口权限不足')
        self.assertEqual(client.post(path, headers=headers).status_code, 200)
        self.assertEqual(job.status, 'retry')

    def test_payload_uses_same_city_type_and_no_tracking_number(self):
        self.ship()
        with patch('wechat_shipping.access_token', return_value='token-1'), \
                patch('wechat_shipping._post', return_value={'errcode': 0}) as post:
            from wechat_shipping import upload_same_city_shipping
            upload_same_city_shipping(self.order)
        url, payload = post.call_args.args
        self.assertIn('/wxa/sec/order/upload_shipping_info?', url)
        self.assertEqual(payload['logistics_type'], 2)
        self.assertEqual(payload['delivery_mode'], 1)
        self.assertEqual(payload['order_key']['transaction_id'], 'wx-transaction-1')
        self.assertEqual(payload['payer']['openid'], 'payer-1')
        self.assertEqual(payload['shipping_list'], [{'item_desc': '青菜×2'}])
        self.assertIn('+08:00', payload['upload_time'])


if __name__ == '__main__':
    unittest.main()
