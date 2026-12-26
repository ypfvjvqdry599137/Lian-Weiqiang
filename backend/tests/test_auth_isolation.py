import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask
import werkzeug
from werkzeug.security import generate_password_hash

if not hasattr(werkzeug, '__version__'):
    werkzeug.__version__ = '3.0.0'

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from admin_routes import admin_bp
from auth import issue_token
from client_routes import client_bp
from extensions import db
from fulfillment_admin_routes import fulfillment_admin_bp
from merchant_routes import get_merchant_key, merchant_bp
from models import Cart, Category, ClientIdentity, DeliveryZone, ManualRefund, OrderCustomerHidden, OrderItem, OrderMaster, Product, Supplier, SupplierOrder, User, UserAddress
from supplier_routes import supplier_bp
from wechat_pay_support import WeChatPayError


class AuthIsolationTestCase(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI='sqlite://',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            AUTH_SIGNING_KEY='auth-test-signing-key-with-more-than-32-chars',
            ADMIN_PASSWORD_HASH=generate_password_hash('admin-test-password', method='pbkdf2:sha256:1000'),
            WECHAT_MINI_PROGRAM_APPID='wx-test',
            WECHAT_PAY_MCHID='mch-test',
        )
        db.init_app(self.app)
        for blueprint in (client_bp, admin_bp, fulfillment_admin_bp, supplier_bp, merchant_bp):
            self.app.register_blueprint(blueprint)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self.client = self.app.test_client()

        with patch('wechat_pay_support.exchange_code_for_openid', side_effect=lambda code: {'openid': code}):
            first = self.client.post('/client/wechat/login', json={'code': 'openid-a'}).get_json()
            second = self.client.post('/client/wechat/login', json={'code': 'openid-b'}).get_json()
        self.assertNotEqual(first['user']['id'], second['user']['id'])
        self.a = {'Authorization': f"Bearer {first['token']}"}
        self.b = {'Authorization': f"Bearer {second['token']}"}
        self.a_id = first['user']['id']
        self.b_id = second['user']['id']

        product = Product(name='test product', price=Decimal('8.00'), unit='item', is_active=True)
        db.session.add(product)
        db.session.flush()
        self.cart = Cart(user_id=self.a_id, product_id=product.id, quantity=2)
        self.address = UserAddress(
            user_id=self.a_id, receiver_name='A', receiver_phone='13800000000',
            detail_address='A street', full_address='A street',
            lng=Decimal('116.1'), lat=Decimal('39.9'),
        )
        self.order = OrderMaster(
            order_sn='ORDER_A', user_id=self.a_id, order_status=10,
            total_amount=Decimal('16.00'), delivery_fee=Decimal('0'),
            final_amount=Decimal('16.00'),
        )
        db.session.add_all((self.cart, self.address, self.order))
        db.session.commit()
        self.cart_id = self.cart.id
        self.address_id = self.address.id

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_private_routes_require_a_valid_client_token(self):
        for path in ('/client/cart', '/client/orders', '/client/addresses'):
            self.assertEqual(self.client.get(path).status_code, 401)
            self.assertEqual(self.client.get(path, headers={'Authorization': 'Bearer invalid'}).status_code, 401)
        admin_token = issue_token('admin', 1, self.app.config['ADMIN_PASSWORD_HASH'])
        self.assertEqual(self.client.get('/client/orders', headers={'Authorization': f'Bearer {admin_token}'}).status_code, 401)

    def test_each_openid_has_its_own_lists(self):
        self.assertEqual(len(self.client.get('/client/cart', headers=self.a).get_json()['cart_items']), 1)
        self.assertEqual(self.client.get('/client/cart', headers=self.b).get_json()['cart_items'], [])
        self.assertEqual(len(self.client.get('/client/addresses', headers=self.a).get_json()['addresses']), 1)
        self.assertEqual(self.client.get('/client/addresses', headers=self.b).get_json()['addresses'], [])
        self.assertEqual(len(self.client.get('/client/orders', headers=self.a).get_json()['orders']), 1)
        self.assertEqual(self.client.get('/client/orders', headers=self.b).get_json()['orders'], [])

    def test_customer_can_hide_only_own_finished_order_without_deleting_refund_record(self):
        path = f'/client/orders/{self.order.order_sn}'
        self.assertEqual(self.client.delete(path).status_code, 401)
        self.assertEqual(self.client.delete(path, headers=self.b).status_code, 404)
        self.assertEqual(self.client.delete(path, headers=self.a).status_code, 409)

        self.order.order_status = 20
        self.order.refund_status = 10
        db.session.commit()
        self.assertFalse(self.client.get(path, headers=self.a).get_json()['can_hide'])
        self.assertEqual(self.client.delete(path, headers=self.a).status_code, 409)

        self.order.refund_status = 30
        self.order.transaction_id = 'wechat-transaction-id'
        refund = ManualRefund(order_sn=self.order.order_sn, out_refund_no='AR_TEST_HIDE',
                              transaction_id=self.order.transaction_id, order_total_fen=1600,
                              refund_fen=1600, status='SUCCESS')
        db.session.add(refund)
        db.session.commit()
        self.assertTrue(self.client.get(path, headers=self.a).get_json()['can_hide'])
        self.assertEqual(self.client.delete(path, headers=self.a).status_code, 200)
        self.assertEqual(self.client.delete(path, headers=self.a).status_code, 200)
        self.assertEqual(self.client.get('/client/orders', headers=self.a).get_json()['orders'], [])
        self.assertEqual(self.client.get('/client/orders?status=70', headers=self.a).get_json()['orders'], [])
        self.assertEqual(self.client.get(path, headers=self.a).status_code, 404)
        self.assertIsNotNone(db.session.get(OrderMaster, self.order.order_sn))
        self.assertIsNotNone(db.session.get(OrderCustomerHidden, self.order.order_sn))
        self.assertEqual(ManualRefund.query.filter_by(order_sn=self.order.order_sn).count(), 1)
        admin_token = issue_token('admin', 1, self.app.config['ADMIN_PASSWORD_HASH'])
        admin = {'Authorization': f'Bearer {admin_token}'}
        self.assertEqual(len(self.client.get('/admin/orders?status=70', headers=admin).get_json()['orders']), 1)

    def test_customer_can_hide_canceled_and_completed_but_not_delivery_order(self):
        path = f'/client/orders/{self.order.order_sn}'
        self.order.order_status = 30
        db.session.commit()
        self.assertEqual(self.client.delete(path, headers=self.a).status_code, 409)
        for status in (50, 60):
            with self.subTest(status=status):
                self.order.order_status = status
                db.session.commit()
                self.assertTrue(self.client.get(path, headers=self.a).get_json()['can_hide'])
                self.assertEqual(self.client.delete(path, headers=self.a).status_code, 200)
                db.session.delete(db.session.get(OrderCustomerHidden, self.order.order_sn))
                db.session.commit()

    def test_admin_can_edit_public_delivery_rules_intro(self):
        path = '/admin/delivery-rules-content'
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.put(path, json={'intro': '任意内容'}).status_code, 401)
        admin_token = issue_token('admin', 1, self.app.config['ADMIN_PASSWORD_HASH'])
        headers = {'Authorization': f'Bearer {admin_token}'}

        default = self.client.get(path, headers=headers).get_json()['intro']
        self.assertIn('实际费用以提交订单页为准', default)
        self.assertEqual(self.client.get('/client/delivery-zones').get_json()['rules_intro'], default)
        self.assertEqual(self.client.put(path, headers=headers, json={'intro': 'a' * 1001}).status_code, 400)
        self.assertEqual(self.client.put(path, headers=headers, json={'intro': 3}).status_code, 400)

        updated = '  两公里内免费配送。\n实际配送费以结算页为准。  '
        response = self.client.put(path, headers=headers, json={'intro': updated})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['intro'], updated.strip())
        self.assertEqual(self.client.get('/client/delivery-zones').get_json()['rules_intro'], updated.strip())

    def test_order_time_is_beijing_time_in_admin_and_client_views(self):
        self.order.created_at = datetime(2026, 12, 24, 17, 59, 56)
        db.session.commit()
        admin_token = issue_token('admin', 1, self.app.config['ADMIN_PASSWORD_HASH'])
        admin_headers = {'Authorization': f'Bearer {admin_token}'}

        admin_order = self.client.get('/admin/orders', headers=admin_headers).get_json()['orders'][0]
        client_order = self.client.get('/client/orders', headers=self.a).get_json()['orders'][0]
        client_detail = self.client.get('/client/orders/ORDER_A', headers=self.a).get_json()

        for view in (admin_order, client_order, client_detail):
            self.assertEqual(view['created_at'], '2026-12-25 01:59:56')

    def test_bulk_product_delete_is_atomic_and_preserves_order_history(self):
        first = Product.query.first()
        first.image_url = 'https://example.com/first.jpg'
        second = Product(name='second product', price=Decimal('3.00'), unit='item', is_active=True)
        db.session.add(second)
        db.session.flush()
        order_item = OrderItem(
            order_sn=self.order.order_sn, product_id=first.id,
            product_name=first.name, price=first.price, quantity=1, unit=first.unit,
        )
        db.session.add(order_item)
        db.session.commit()

        url = '/admin/products/batch'
        ids = [first.id, second.id]
        self.assertEqual(self.client.delete(url, json={'ids': ids}).status_code, 401)
        token = self.client.post('/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']
        headers = {'Authorization': f'Bearer {token}'}

        self.assertEqual(self.client.delete(url, headers=headers, json=[first.id]).status_code, 400)
        for invalid in ([], [first.id, first.id], [first.id, True], ['1'], list(range(1, 202))):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.client.delete(url, headers=headers, json={'ids': invalid}).status_code, 400)
        self.assertEqual(self.client.delete(url, headers=headers, json={'ids': [first.id, 99999]}).status_code, 409)
        self.assertTrue(db.session.get(Product, first.id).is_active)
        self.assertTrue(db.session.get(Product, second.id).is_active)

        response = self.client.delete(url, headers=headers, json={'ids': ids})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['count'], 2)
        self.assertFalse(db.session.get(Product, first.id).is_active)
        self.assertFalse(db.session.get(Product, second.id).is_active)
        self.assertEqual(db.session.get(Product, first.id).image_url, 'https://example.com/first.jpg')
        self.assertEqual(OrderItem.query.filter_by(order_sn=self.order.order_sn).count(), 1)
        self.assertEqual(self.client.get('/admin/products?is_active=true', headers=headers).get_json()['products'], [])
        self.assertEqual(self.client.delete(url, headers=headers, json={'ids': ids}).status_code, 409)

        zone = SimpleNamespace(id=1, delivery_fee=Decimal('0'))
        with patch('client_routes.check_delivery_available', return_value={'available': True, 'zone': zone}):
            checkout = self.client.post('/client/orders', headers=self.a, json={'address_id': self.address_id})
        self.assertEqual(checkout.status_code, 400)
        self.assertIn('已下架', checkout.get_json()['message'])
        self.assertEqual(OrderMaster.query.count(), 1)

    def test_admin_can_find_and_restore_inactive_product(self):
        product = Product.query.first()
        token = self.client.post('/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']
        headers = {'Authorization': f'Bearer {token}'}

        self.assertEqual(self.client.delete(f'/admin/products/{product.id}', headers=headers).status_code, 200)
        listed = self.client.get('/admin/products', headers=headers).get_json()['products']
        self.assertEqual([(item['id'], item['is_active']) for item in listed], [(product.id, False)])
        self.assertEqual(self.client.get('/admin/products?is_active=true', headers=headers).get_json()['products'], [])

        restored = self.client.put(f'/admin/products/{product.id}', headers=headers, json={'is_active': True})
        self.assertEqual(restored.status_code, 200)
        self.assertTrue(db.session.get(Product, product.id).is_active)
        self.assertEqual(self.client.get('/admin/products?is_active=true', headers=headers).get_json()['products'][0]['id'], product.id)

    def test_bulk_product_category_update_is_atomic_and_keeps_product_state(self):
        first = Product.query.first()
        second = Product(name='inactive product', price=Decimal('3.00'),
                         unit='item', is_active=False)
        category = Category(name='蔬菜', is_active=True)
        disabled_category = Category(name='已停用分类', is_active=False)
        db.session.add_all((second, category, disabled_category))
        db.session.commit()
        url = '/admin/products/batch/category'
        ids = [first.id, second.id]
        headers = {'Authorization': 'Bearer ' + self.client.post(
            '/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']}

        self.assertEqual(self.client.put(url, json={'ids': ids, 'category_id': category.id}).status_code, 401)
        for payload in (
            {'ids': [], 'category_id': category.id},
            {'ids': [first.id, first.id], 'category_id': category.id},
            {'ids': [first.id, True], 'category_id': category.id},
            {'ids': ids, 'category_id': str(category.id)},
        ):
            self.assertEqual(self.client.put(url, headers=headers, json=payload).status_code, 400)
        self.assertEqual(self.client.put(url, headers=headers, json={
            'ids': ids, 'category_id': disabled_category.id}).status_code, 409)
        self.assertEqual(self.client.put(url, headers=headers, json={
            'ids': [first.id, 99999], 'category_id': category.id}).status_code, 409)
        self.assertIsNone(db.session.get(Product, first.id).category_id)
        self.assertIsNone(db.session.get(Product, second.id).category_id)

        result = self.client.put(url, headers=headers, json={'ids': ids, 'category_id': category.id})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.get_json()['count'], 2)
        self.assertEqual(db.session.get(Product, first.id).category_id, category.id)
        self.assertEqual(db.session.get(Product, second.id).category_id, category.id)
        self.assertTrue(db.session.get(Product, first.id).is_active)
        self.assertFalse(db.session.get(Product, second.id).is_active)
        listed = self.client.get('/admin/products', headers=headers).get_json()['products']
        self.assertEqual({item['category_name'] for item in listed}, {'蔬菜'})

    def test_product_reorder_controls_client_display_order(self):
        first = Product.query.first()
        second = Product(name='second', price=Decimal('3.00'), unit='份', is_active=True, sales_count=12)
        third = Product(name='third', price=Decimal('4.00'), unit='份', is_active=True, sales_count=5)
        inactive = Product(name='inactive', price=Decimal('5.00'), unit='份', is_active=False)
        db.session.add_all((second, third, inactive))
        db.session.commit()
        token = self.client.post('/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']
        headers = {'Authorization': f'Bearer {token}'}
        url = '/admin/products/reorder'

        self.assertEqual(self.client.post(url, json={'ids': [first.id, second.id, third.id]}).status_code, 401)
        self.assertEqual(self.client.post(url, headers=headers, json={'ids': [first.id, first.id]}).status_code, 400)
        self.assertEqual(self.client.post(url, headers=headers, json={'ids': [first.id, second.id]}).status_code, 409)
        order = [first.id, third.id, second.id]
        self.assertEqual(self.client.post(url, headers=headers, json={'ids': order}).status_code, 200)
        self.assertEqual([item['id'] for item in self.client.get('/admin/products?is_active=true', headers=headers).get_json()['products']], order)
        self.assertEqual([item['id'] for item in self.client.get('/client/products').get_json()['products']], order)
        self.assertFalse(db.session.get(Product, inactive.id).is_active)

    def test_order_status_labels_are_readable_in_list_and_detail(self):
        labels = {
            10: '待付款', 20: '待配货', 30: '配送中',
            40: '已送达', 50: '已完成', 60: '已取消',
        }
        for status, expected in labels.items():
            with self.subTest(status=status):
                self.order.order_status = status
                db.session.commit()
                listed = self.client.get('/client/orders', headers=self.a)
                detail = self.client.get('/client/orders/ORDER_A', headers=self.a)
                self.assertEqual(listed.status_code, 200)
                self.assertEqual(detail.status_code, 200)
                self.assertEqual(listed.get_json()['orders'][0]['status_text'], expected)
                self.assertEqual(detail.get_json()['status_text'], expected)

    def test_admin_order_filters_use_refund_display_status_without_changing_payment_state(self):
        headers = self._paid_admin_headers()
        canceled = OrderMaster(order_sn='CANCELED_ORDER', user_id=self.a_id, order_status=60)
        db.session.add(canceled)
        db.session.commit()

        pending = self.client.get('/admin/orders?status=20', headers=headers).get_json()['orders']
        self.assertEqual([item['order_sn'] for item in pending], [self.order.order_sn])
        self.assertEqual(pending[0]['status_text'], '待配货')
        self.assertEqual(pending[0]['display_status'], 20)

        refund = ManualRefund(
            order_sn=self.order.order_sn, out_refund_no='REFUND_ORDER_A',
            transaction_id=self.order.transaction_id, order_total_fen=1600,
            refund_fen=1600, status='SUCCESS',
        )
        db.session.add(refund)
        db.session.commit()

        refunded = self.client.get('/admin/orders?status=70', headers=headers).get_json()['orders']
        self.assertEqual(len(refunded), 1)
        self.assertEqual(refunded[0]['order_status'], 20)
        self.assertEqual(refunded[0]['display_status'], 70)
        self.assertEqual(refunded[0]['status_text'], '已退款')
        self.assertFalse(refunded[0]['can_request_refund'])
        self.assertEqual(self.client.get('/admin/orders?status=20', headers=headers).get_json()['orders'], [])
        canceled_list = self.client.get('/admin/orders?status=60', headers=headers).get_json()['orders']
        self.assertEqual([item['order_sn'] for item in canceled_list], [canceled.order_sn])
        self.assertEqual(canceled_list[0]['status_text'], '已取消')

    def test_legacy_shared_account_is_quarantined_even_when_openid_matches(self):
        legacy = User(openid='legacy-openid', nickname='Legacy shared account')
        db.session.add(legacy)
        db.session.flush()
        legacy_order = OrderMaster(order_sn='LEGACY_ORDER', user_id=legacy.id, order_status=10)
        db.session.add(legacy_order)
        db.session.commit()
        legacy_id = legacy.id

        with patch('wechat_pay_support.exchange_code_for_openid', return_value={'openid': 'legacy-openid'}):
            login = self.client.post('/client/wechat/login', json={'code': 'legacy-code'}).get_json()
            again = self.client.post('/client/wechat/login', json={'code': 'legacy-code'}).get_json()

        self.assertNotEqual(login['user']['id'], legacy_id)
        self.assertEqual(again['user']['id'], login['user']['id'])
        self.assertIsNone(db.session.get(User, legacy_id).openid)
        self.assertEqual(db.session.get(ClientIdentity, 'legacy-openid').user_id, login['user']['id'])
        headers = {'Authorization': f"Bearer {login['token']}"}
        self.assertEqual(self.client.get('/client/orders', headers=headers).get_json()['orders'], [])
        self.assertEqual(db.session.get(OrderMaster, 'LEGACY_ORDER').user_id, legacy_id)

    def test_foreign_records_cannot_be_read_or_changed(self):
        paths = (
            ('get', f'/client/orders/{self.order.order_sn}'),
            ('post', f'/client/orders/{self.order.order_sn}/cancel'),
            ('post', f'/client/orders/{self.order.order_sn}/wechat-pay'),
            ('post', f'/client/orders/{self.order.order_sn}/pay'),
            ('put', f'/client/addresses/{self.address_id}'),
            ('delete', f'/client/addresses/{self.address_id}'),
            ('put', f'/client/cart/{self.cart_id}'),
            ('delete', f'/client/cart/{self.cart_id}'),
        )
        for method, path in paths:
            response = getattr(self.client, method)(path, headers=self.b, json={})
            self.assertEqual(response.status_code, 404, path)
        self.assertEqual(db.session.get(OrderMaster, self.order.order_sn).order_status, 10)

    def test_checkout_rejects_another_users_address(self):
        zone = DeliveryZone(zone_name='Test zone', center_lng=Decimal('116.1'), center_lat=Decimal('39.9'))
        db.session.add(zone)
        db.session.add(Cart(user_id=self.b_id, product_id=self.cart.product_id, quantity=1))
        db.session.commit()
        with patch('client_routes.check_delivery_available', return_value={'available': True, 'zone': zone}):
            response = self.client.post('/client/orders', headers=self.b, json={'address_id': self.address_id})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(OrderMaster.query.count(), 1)

    def test_admin_apis_require_admin_login(self):
        for path in ('/admin/orders', '/admin/stations'):
            self.assertEqual(self.client.get(path).status_code, 401)
            self.assertEqual(self.client.get(path, headers=self.a).status_code, 401)
        self.assertEqual(self.client.post('/admin/auth/login', json={'password': 'wrong'}).status_code, 401)
        token = self.client.post('/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']
        self.assertEqual(self.client.get('/admin/stations', headers={'Authorization': f'Bearer {token}'}).status_code, 200)

    def test_legacy_category_request_only_exposes_public_categories_to_clients(self):
        db.session.add_all((
            Category(name='Visible', is_active=True),
            Category(name='Hidden', is_active=False),
        ))
        db.session.commit()

        public = self.client.get('/client/categories').get_json()
        legacy = self.client.get('/admin/categories', headers=self.a)
        self.assertEqual(legacy.status_code, 200)
        self.assertEqual(legacy.get_json(), public)
        self.assertEqual([category['name'] for category in public['categories']], ['Visible'])
        self.assertEqual(self.client.get('/admin/categories').status_code, 401)
        self.assertEqual(self.client.get('/admin/categories', headers={'Authorization': 'Bearer invalid'}).status_code, 401)
        self.assertEqual(self.client.post('/admin/categories', headers=self.a, json={'name': 'Nope'}).status_code, 401)

        token = self.client.post('/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']
        admin = self.client.get('/admin/categories', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(admin.status_code, 200)
        self.assertEqual({category['name'] for category in admin.get_json()['categories']}, {'Visible', 'Hidden'})

    def test_admin_rejects_blank_password_even_if_configured_hash_matches(self):
        for password in ('', '   '):
            with self.subTest(password=password):
                password_hash = generate_password_hash(password, method='pbkdf2:sha256:1000')
                self.app.config['ADMIN_PASSWORD_HASH'] = password_hash
                self.assertEqual(self.client.post('/admin/auth/login', json={'password': password}).status_code, 401)

    def test_admin_cannot_fake_payment_or_delete_paid_order(self):
        token = self.client.post('/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']
        headers = {'Authorization': f'Bearer {token}'}
        path = f'/admin/orders/{self.order.order_sn}'
        self.assertEqual(self.client.put(f'{path}/status', json={'status': 20}, headers=headers).status_code, 400)
        self.order.order_status = 20
        db.session.commit()
        self.assertEqual(self.client.put(f'{path}/status', json={'status': 60}, headers=headers).status_code, 400)
        self.assertEqual(self.client.delete(path, headers=headers).status_code, 400)

    def test_admin_cannot_delete_unclosed_or_paid_cancelled_order(self):
        token = self.client.post('/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']
        headers = {'Authorization': f'Bearer {token}'}
        path = f'/admin/orders/{self.order.order_sn}'

        orders = self.client.get('/admin/orders', headers=headers).get_json()['orders']
        self.assertFalse(orders[0]['can_delete'])
        self.assertEqual(self.client.delete(path, headers=headers).status_code, 400)
        self.assertIsNotNone(db.session.get(OrderMaster, self.order.order_sn))

        self.order.order_status = 60
        self.order.transaction_id = 'wechat-transaction-id'
        db.session.commit()
        self.assertEqual(self.client.delete(path, headers=headers).status_code, 400)
        self.assertIsNotNone(db.session.get(OrderMaster, self.order.order_sn))
        orders = self.client.get('/admin/orders', headers=headers).get_json()['orders']
        self.assertFalse(orders[0]['can_delete'])

        self.order.transaction_id = None
        self.order.refund_status = 1
        db.session.commit()
        self.assertEqual(self.client.delete(path, headers=headers).status_code, 400)
        orders = self.client.get('/admin/orders', headers=headers).get_json()['orders']
        self.assertFalse(orders[0]['can_delete'])

    def test_admin_can_delete_unpaid_cancelled_order(self):
        token = self.client.post('/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']
        headers = {'Authorization': f'Bearer {token}'}
        self.order.order_status = 60
        db.session.commit()

        orders = self.client.get('/admin/orders', headers=headers).get_json()['orders']
        self.assertTrue(orders[0]['can_delete'])
        self.assertEqual(self.client.delete(f'/client/orders/{self.order.order_sn}', headers=self.a).status_code, 200)
        self.assertEqual(self.client.delete(f'/admin/orders/{self.order.order_sn}', headers=headers).status_code, 200)
        self.assertIsNone(db.session.get(OrderMaster, self.order.order_sn))
        self.assertIsNone(db.session.get(OrderCustomerHidden, self.order.order_sn))

    def _manual_refund_payload(self, out_refund_no='REFUND_ORDER_A', status='PROCESSING'):
        return {
            'out_refund_no': out_refund_no,
            'out_trade_no': self.order.order_sn,
            'transaction_id': 'wechat-transaction-id',
            'refund_id': f'wx-{out_refund_no}',
            'status': status,
            'amount': {'total': 1600, 'refund': 1600, 'currency': 'CNY'},
        }

    def _paid_admin_headers(self):
        self.order.order_status = 20
        self.order.transaction_id = 'wechat-transaction-id'
        db.session.commit()
        token = self.client.post('/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']
        return {'Authorization': f'Bearer {token}'}

    def _wechat_refund_data(self):
        return {
            'reason': '用户申请退款', 'confirm_amount_fen': 1600,
        }

    def _paid_trade_payload(self):
        return {
            'appid': 'wx-test', 'mchid': 'mch-test',
            'transaction_id': self.order.transaction_id,
            'out_trade_no': self.order.order_sn,
            'trade_state': 'SUCCESS',
            'amount': {'total': 1600, 'currency': 'CNY'},
            'payer': {'openid': self.order.user.openid},
        }

    def test_wechat_refund_requires_admin_token_and_exact_order_amount(self):
        headers = self._paid_admin_headers()
        path = f'/admin/orders/{self.order.order_sn}/wechat-refunds'
        self.assertEqual(self.client.post(path, json=self._wechat_refund_data()).status_code, 401)
        with patch('wechat_pay_support.query_jsapi_order_by_out_trade_no') as query:
            for key, value, expected in (
                ('confirm_order_sn', 'OTHER', 400),
                ('confirm_amount_fen', 1500, 409),
                ('confirm_amount_fen', None, 400),
                ('reason', '退款' * 50, 400),
            ):
                data = self._wechat_refund_data()
                data[key] = value
                self.assertEqual(self.client.post(path, headers=headers, json=data).status_code, expected)
            query.assert_not_called()
        self.assertEqual(ManualRefund.query.count(), 0)

    def test_wechat_refund_acceptance_query_and_no_duplicate(self):
        headers = self._paid_admin_headers()
        path = f'/admin/orders/{self.order.order_sn}/wechat-refunds'
        with patch('wechat_pay_support.query_jsapi_order_by_out_trade_no', return_value=self._paid_trade_payload()), \
                patch('wechat_pay_support.create_wechat_refund') as create:
            create.side_effect = lambda _tx, refund_no, _fen, _reason: {
                **self._manual_refund_payload(refund_no), 'channel': 'ORIGINAL'
            }
            response = self.client.post(path, headers=headers, json=self._wechat_refund_data())
        self.assertEqual(response.status_code, 201)
        refund = ManualRefund.query.one()
        self.assertTrue(refund.out_refund_no.startswith('AR'))
        create.assert_called_once_with('wechat-transaction-id', refund.out_refund_no, 1600, '用户申请退款')
        self.assertEqual(refund.status, 'PROCESSING')
        self.assertEqual(refund.refund_channel, 'ORIGINAL')
        self.assertFalse(self.client.get('/admin/orders', headers=headers).get_json()['orders'][0]['can_request_refund'])
        self.assertEqual(self.client.put(f'/admin/orders/{self.order.order_sn}/status',
                                         headers=headers, json={'status': 30}).status_code, 409)
        with patch('wechat_pay_support.create_wechat_refund') as create:
            self.assertEqual(self.client.post(path, headers=headers, json=self._wechat_refund_data()).status_code, 409)
            create.assert_not_called()
        with patch('wechat_pay_support.query_manual_refund',
                   return_value=self._manual_refund_payload(refund.out_refund_no, status='SUCCESS')):
            verify = self.client.post(f'/admin/orders/{self.order.order_sn}/manual-refunds',
                                      headers=headers, json={'out_refund_no': refund.out_refund_no})
        self.assertEqual(verify.status_code, 200)
        self.assertEqual(ManualRefund.query.one().status, 'SUCCESS')
        self.assertEqual(ManualRefund.query.count(), 1)
        refunded = self.client.get(f'/client/orders/{self.order.order_sn}', headers=self.a).get_json()
        self.assertEqual(refunded['order_status'], 70)
        self.assertEqual(refunded['status_text'], '已退款')
        self.assertIsNone(refunded['manual_refund_status_text'])
        self.assertEqual(db.session.get(OrderMaster, self.order.order_sn).order_status, 20)
        self.assertEqual(self.client.get('/client/orders?status=20', headers=self.a).get_json()['orders'], [])
        self.assertEqual(self.client.get('/client/orders?status=70', headers=self.a)
                         .get_json()['orders'][0]['status_text'], '已退款')
        self.assertEqual(self.client.get('/client/orders', headers=self.b).get_json()['orders'], [])

    def test_wechat_refund_timeout_reuses_same_number_or_can_query(self):
        headers = self._paid_admin_headers()
        path = f'/admin/orders/{self.order.order_sn}/wechat-refunds'
        with patch('wechat_pay_support.query_jsapi_order_by_out_trade_no', return_value=self._paid_trade_payload()), \
                patch('wechat_pay_support.create_wechat_refund', side_effect=WeChatPayError('timeout')) as create:
            self.assertEqual(self.client.post(path, headers=headers, json=self._wechat_refund_data()).status_code, 502)
        refund = ManualRefund.query.one()
        self.assertEqual(refund.status, 'APPLYING')
        self.assertEqual(create.call_args.args[1], refund.out_refund_no)
        self.assertTrue(self.client.get('/admin/orders', headers=headers).get_json()['orders'][0]['can_retry_wechat_refund'])
        retry_data = self._wechat_refund_data()
        retry_data.pop('reason')
        with patch('wechat_pay_support.query_jsapi_order_by_out_trade_no') as query, \
                patch('wechat_pay_support.create_wechat_refund',
                      return_value=self._manual_refund_payload(refund.out_refund_no)) as create:
            self.assertEqual(self.client.post(path, headers=headers, json=retry_data).status_code, 200)
            query.assert_not_called()
        self.assertEqual(create.call_args.args[1], refund.out_refund_no)
        self.assertEqual(create.call_args.args[3], '用户申请退款')
        self.assertEqual(ManualRefund.query.count(), 1)
        self.assertEqual(ManualRefund.query.one().status, 'PROCESSING')

    def test_wechat_refund_timeout_can_be_resolved_by_query_without_reapplication(self):
        headers = self._paid_admin_headers()
        path = f'/admin/orders/{self.order.order_sn}/wechat-refunds'
        with patch('wechat_pay_support.query_jsapi_order_by_out_trade_no', return_value=self._paid_trade_payload()), \
                patch('wechat_pay_support.create_wechat_refund', side_effect=WeChatPayError('timeout')):
            self.assertEqual(self.client.post(path, headers=headers, json=self._wechat_refund_data()).status_code, 502)
        refund = ManualRefund.query.one()
        with patch('wechat_pay_support.query_manual_refund',
                   return_value=self._manual_refund_payload(refund.out_refund_no, status='SUCCESS')), \
                patch('wechat_pay_support.create_wechat_refund') as create:
            response = self.client.post(f'/admin/orders/{self.order.order_sn}/manual-refunds',
                                        headers=headers, json={'out_refund_no': refund.out_refund_no})
            create.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ManualRefund.query.one().status, 'SUCCESS')
        self.assertEqual(ManualRefund.query.count(), 1)

    def test_wechat_refund_mismatched_application_response_stays_unconfirmed(self):
        headers = self._paid_admin_headers()
        path = f'/admin/orders/{self.order.order_sn}/wechat-refunds'
        with patch('wechat_pay_support.query_jsapi_order_by_out_trade_no', return_value=self._paid_trade_payload()), \
                patch('wechat_pay_support.create_wechat_refund') as create:
            create.side_effect = lambda _tx, refund_no, _fen, _reason: {
                **self._manual_refund_payload(refund_no),
                'out_trade_no': 'OTHER_ORDER',
            }
            response = self.client.post(path, headers=headers, json=self._wechat_refund_data())
        self.assertEqual(response.status_code, 502)
        self.assertEqual(ManualRefund.query.one().status, 'APPLYING')
        self.assertIsNone(ManualRefund.query.one().refund_id)
        self.assertEqual(self.client.put(f'/admin/orders/{self.order.order_sn}/status',
                                         headers=headers, json={'status': 30}).status_code, 409)

    def test_wechat_refund_rejects_wrong_trade_and_existing_manual_refund(self):
        headers = self._paid_admin_headers()
        path = f'/admin/orders/{self.order.order_sn}/wechat-refunds'
        bad_trade = self._paid_trade_payload()
        bad_trade['transaction_id'] = 'OTHER'
        with patch('wechat_pay_support.query_jsapi_order_by_out_trade_no', return_value=bad_trade), \
                patch('wechat_pay_support.create_wechat_refund') as create:
            self.assertEqual(self.client.post(path, headers=headers, json=self._wechat_refund_data()).status_code, 502)
            create.assert_not_called()
        self.assertEqual(ManualRefund.query.count(), 0)
        self.client.post(f'/admin/orders/{self.order.order_sn}/manual-refund-requests',
                         headers=headers, json={'operator_note': '商户平台人工处理'})
        with patch('wechat_pay_support.create_wechat_refund') as create:
            self.assertEqual(self.client.post(path, headers=headers, json=self._wechat_refund_data()).status_code, 409)
            create.assert_not_called()

    def test_manual_refund_request_pauses_fulfillment_without_wechat_money_call(self):
        headers = self._paid_admin_headers()
        path = f'/admin/orders/{self.order.order_sn}/manual-refund-requests'
        self.assertEqual(self.client.post(path, json={'operator_note': 'test'}).status_code, 401)

        with patch('wechat_pay_support.query_manual_refund') as query:
            response = self.client.post(path, headers=headers, json={'operator_note': '客服 A：用户申请整单退款'})
            query.assert_not_called()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()['refund']['status'], 'REQUESTED')
        refund = ManualRefund.query.one()
        self.assertIsNone(refund.out_refund_no)
        self.assertIsNone(refund.checked_at)
        self.assertEqual(refund.refund_fen, 1600)
        self.assertEqual(self.client.put(f'/admin/orders/{self.order.order_sn}/status',
                                         headers=headers, json={'status': 30}).status_code, 409)
        self.assertEqual(self.client.get(f'/client/orders/{self.order.order_sn}', headers=self.a)
                         .get_json()['manual_refund_status_text'], '待人工退款，已停止配送')
        self.assertFalse(self.client.get('/admin/orders', headers=headers).get_json()['orders'][0]['can_request_refund'])
        self.assertEqual(self.client.post(path, headers=headers, json={'operator_note': '重复请求'}).status_code, 409)
        self.assertEqual(ManualRefund.query.count(), 1)

    def test_failed_manual_refund_query_keeps_requested_hold(self):
        headers = self._paid_admin_headers()
        request_path = f'/admin/orders/{self.order.order_sn}/manual-refund-requests'
        self.assertEqual(self.client.post(request_path, headers=headers,
                                          json={'operator_note': '客服 A：用户申请整单退款'}).status_code, 201)
        with patch('wechat_pay_support.query_manual_refund', side_effect=WeChatPayError('暂时不可查询')):
            response = self.client.post(f'/admin/orders/{self.order.order_sn}/manual-refunds',
                                        headers=headers, json={'out_refund_no': 'REFUND_ORDER_A'})
        self.assertEqual(response.status_code, 502)
        refund = ManualRefund.query.one()
        self.assertEqual(refund.status, 'REQUESTED')
        self.assertIsNone(refund.out_refund_no)
        self.assertEqual(self.client.put(f'/admin/orders/{self.order.order_sn}/status',
                                         headers=headers, json={'status': 30}).status_code, 409)

    def test_manual_refund_query_fills_request_in_place(self):
        headers = self._paid_admin_headers()
        request_path = f'/admin/orders/{self.order.order_sn}/manual-refund-requests'
        self.assertEqual(self.client.post(request_path, headers=headers,
                                          json={'operator_note': '客服 A：用户申请整单退款'}).status_code, 201)
        pending_id = ManualRefund.query.one().id
        with patch('wechat_pay_support.query_manual_refund', return_value=self._manual_refund_payload()):
            response = self.client.post(f'/admin/orders/{self.order.order_sn}/manual-refunds',
                                        headers=headers, json={'out_refund_no': 'REFUND_ORDER_A'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ManualRefund.query.count(), 1)
        refund = ManualRefund.query.one()
        self.assertEqual(refund.id, pending_id)
        self.assertEqual(refund.out_refund_no, 'REFUND_ORDER_A')
        self.assertEqual(refund.status, 'PROCESSING')
        self.assertIsNotNone(refund.checked_at)

    def test_manual_refund_is_verified_and_refreshed_without_sending_money(self):
        headers = self._paid_admin_headers()
        path = f'/admin/orders/{self.order.order_sn}/manual-refunds'
        with patch('wechat_pay_support.query_manual_refund', return_value=self._manual_refund_payload()):
            response = self.client.post(path, headers=headers, json={
                'out_refund_no': 'REFUND_ORDER_A', 'operator_note': '客服在商户平台人工退款'
            })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()['refund']['status'], 'PROCESSING')
        self.assertEqual(ManualRefund.query.count(), 1)
        self.assertEqual(self.client.get(f'/client/orders/{self.order.order_sn}', headers=self.a)
                         .get_json()['manual_refund_status_text'], '退款处理中，已停止配送')
        self.assertEqual(self.client.get(f'/client/orders/{self.order.order_sn}', headers=self.a)
                         .get_json()['order_status'], 20)
        self.assertEqual(self.client.put(f'/admin/orders/{self.order.order_sn}/status',
                                         headers=headers, json={'status': 30}).status_code, 409)

        with patch('wechat_pay_support.query_manual_refund', return_value=self._manual_refund_payload(status='SUCCESS')):
            response = self.client.post(path, headers=headers, json={'out_refund_no': 'REFUND_ORDER_A'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['refund']['status'], 'SUCCESS')
        self.assertEqual(ManualRefund.query.count(), 1)
        refunded = self.client.get(f'/client/orders/{self.order.order_sn}', headers=self.a).get_json()
        self.assertEqual(refunded['order_status'], 70)
        self.assertEqual(refunded['status_text'], '已退款')
        self.assertIsNone(refunded['manual_refund_status_text'])

    def test_manual_refund_rejects_wrong_trade_and_amount(self):
        headers = self._paid_admin_headers()
        path = f'/admin/orders/{self.order.order_sn}/manual-refunds'
        for field, value in [('out_trade_no', 'OTHER_ORDER'), ('transaction_id', 'OTHER_TX')]:
            payload = self._manual_refund_payload()
            payload[field] = value
            with self.subTest(field=field), patch('wechat_pay_support.query_manual_refund', return_value=payload):
                self.assertEqual(self.client.post(path, headers=headers, json={
                    'out_refund_no': 'REFUND_ORDER_A', 'operator_note': '人工退款'
                }).status_code, 502)
        for key, value in [('total', 1500), ('refund', 1500), ('currency', 'USD')]:
            payload = self._manual_refund_payload()
            payload['amount'][key] = value
            with self.subTest(key=key), patch('wechat_pay_support.query_manual_refund', return_value=payload):
                self.assertEqual(self.client.post(path, headers=headers, json={
                    'out_refund_no': 'REFUND_ORDER_A', 'operator_note': '人工退款'
                }).status_code, 502)
        self.assertEqual(ManualRefund.query.count(), 0)

    def test_manual_refund_cannot_replace_active_attempt_but_can_retry_closed(self):
        headers = self._paid_admin_headers()
        path = f'/admin/orders/{self.order.order_sn}/manual-refunds'
        with patch('wechat_pay_support.query_manual_refund', return_value=self._manual_refund_payload()):
            self.assertEqual(self.client.post(path, headers=headers, json={
                'out_refund_no': 'REFUND_ORDER_A', 'operator_note': '首次人工退款'
            }).status_code, 201)
        next_payload = self._manual_refund_payload('REFUND_ORDER_B')
        with patch('wechat_pay_support.query_manual_refund', return_value=next_payload):
            self.assertEqual(self.client.post(path, headers=headers, json={
                'out_refund_no': 'REFUND_ORDER_B', 'operator_note': '第二次人工退款'
            }).status_code, 409)

        with patch('wechat_pay_support.query_manual_refund', return_value=self._manual_refund_payload(status='CLOSED')):
            self.assertEqual(self.client.post(path, headers=headers,
                                              json={'out_refund_no': 'REFUND_ORDER_A'}).status_code, 200)
        with patch('wechat_pay_support.query_manual_refund', return_value=next_payload):
            self.assertEqual(self.client.post(path, headers=headers, json={
                'out_refund_no': 'REFUND_ORDER_B', 'operator_note': '首次退款关闭后重试'
            }).status_code, 201)
        self.assertEqual(ManualRefund.query.count(), 2)
        self.assertEqual(self.client.get(path, headers=headers).get_json()['refunds'][0]['out_refund_no'],
                         'REFUND_ORDER_B')

    def test_manual_refund_requires_paid_order_and_admin_auth(self):
        path = f'/admin/orders/{self.order.order_sn}/manual-refunds'
        self.assertEqual(self.client.post(path, json={'out_refund_no': 'REFUND_ORDER_A'}).status_code, 401)
        token = self.client.post('/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']
        headers = {'Authorization': f'Bearer {token}'}
        with patch('wechat_pay_support.query_manual_refund') as query:
            self.assertEqual(self.client.post(path, headers=headers, json={
                'out_refund_no': 'REFUND_ORDER_A', 'operator_note': 'test'
            }).status_code, 409)
            query.assert_not_called()

    def test_manual_refund_rejects_legacy_after_sale_state(self):
        headers = self._paid_admin_headers()
        self.order.refund_status = 30
        db.session.commit()
        path = f'/admin/orders/{self.order.order_sn}/manual-refunds'
        with patch('wechat_pay_support.query_manual_refund') as query:
            self.assertEqual(self.client.post(path, headers=headers, json={
                'out_refund_no': 'REFUND_ORDER_A', 'operator_note': '人工退款'
            }).status_code, 409)
            query.assert_not_called()
        self.assertFalse(self.client.get('/admin/orders', headers=headers).get_json()['orders'][0]['can_verify_refund'])

    def test_manual_refund_blocks_supplier_and_station_progress(self):
        headers = self._paid_admin_headers()
        zone = DeliveryZone(
            zone_name='退款测试区域', center_lng=Decimal('116.1'), center_lat=Decimal('39.9'),
            merchant_username='merchant-refund', merchant_password='merchant-test-password', is_active=True
        )
        supplier = Supplier(name='退款测试供应商', username='supplier-refund', password='supplier-test-password',
                            is_active=True, is_deleted=False)
        db.session.add_all((zone, supplier))
        db.session.flush()
        self.order.zone_id = zone.id
        supplier_order = SupplierOrder(order_sn=self.order.order_sn, supplier_id=supplier.id, status=10)
        db.session.add(supplier_order)
        db.session.commit()

        with patch('wechat_pay_support.query_manual_refund', return_value=self._manual_refund_payload()):
            self.assertEqual(self.client.post(f'/admin/orders/{self.order.order_sn}/manual-refunds',
                                              headers=headers, json={'out_refund_no': 'REFUND_ORDER_A',
                                                                     'operator_note': '人工退款'}).status_code, 201)

        supplier_token = self.client.post('/supplier/login',
                                          json={'username': supplier.username, 'password': 'supplier-test-password'})
        supplier_headers = {'Authorization': f"Bearer {supplier_token.get_json()['token']}"}
        supplier_path = f'/supplier/orders/{supplier_order.id}/status?supplier_id={supplier.id}'
        supplier_list = f'/supplier/orders?supplier_id={supplier.id}'
        self.assertEqual(self.client.get(f'/supplier/order-alerts?supplier_id={supplier.id}',
                                         headers=supplier_headers).get_json()['pending_count'], 0)
        self.assertEqual(self.client.get(supplier_list + '&status=10', headers=supplier_headers).get_json()['supplier_orders'], [])

        stopped = self.client.get(supplier_list + '&status=stopped', headers=supplier_headers).get_json()['supplier_orders']
        self.assertEqual(stopped[0]['status_text'], '订单申请退款，停止备货')
        self.assertFalse(stopped[0]['can_prepare'])
        self.assertEqual(self.client.get('/admin/orders?status=20', headers=headers).get_json()['orders'], [])
        after_sale = self.client.get('/admin/orders?status=after_sale', headers=headers).get_json()['orders']
        self.assertEqual(after_sale[0]['status_text'], '售后停止')
        self.assertTrue(after_sale[0]['fulfillment_notice'])
        self.assertEqual(self.client.get('/admin/supplier-orders?status=10', headers=headers).get_json()['supplier_orders'], [])
        self.assertEqual(len(self.client.get('/admin/supplier-orders?status=stopped', headers=headers).get_json()['supplier_orders']), 1)
        self.assertEqual(self.client.put(supplier_path, headers=supplier_headers,
                                         json={'status': 20}).status_code, 409)
        self.assertEqual(self.client.put(f'/admin/supplier-orders/{supplier_order.id}/status', headers=headers,
                                         json={'status': 20}).status_code, 409)
        merchant_path = f'/merchant/orders/{self.order.order_sn}/start-delivery?zone_id={zone.id}'
        self.assertEqual(self.client.post(merchant_path, headers={'X-Merchant-Key': get_merchant_key(zone)}).status_code, 409)

        with patch('wechat_pay_support.query_manual_refund',
                   return_value=self._manual_refund_payload(status='CLOSED')):
            self.assertEqual(self.client.post(f'/admin/orders/{self.order.order_sn}/manual-refunds',
                                              headers=headers, json={'out_refund_no': 'REFUND_ORDER_A'}).status_code, 200)
        self.assertEqual(self.client.put(supplier_path, headers=supplier_headers,
                                         json={'status': 20}).status_code, 409)
        self.assertEqual(self.client.get(supplier_list + '&status=10', headers=supplier_headers).get_json()['supplier_orders'], [])

    def test_supplier_order_detail_shows_recipient_only_to_assigned_supplier(self):
        product = Product.query.first()
        self.order.order_status = 20
        self.order.receiver_name = '测试收货人'
        self.order.receiver_phone = '13800000000'
        self.order.receiver_address = '测试路 1 号 203 室'
        self.order.remark = '请放门口'
        db.session.add(OrderItem(
            order_sn=self.order.order_sn, product_id=product.id,
            product_name='青菜肉类组合', price=Decimal('8.00'),
            quantity=2, unit='份', processing_option='切片'
        ))
        first_supplier = Supplier(name='蔬菜供应商', username='vegetable-detail', password='detail-password', is_active=True)
        second_supplier = Supplier(name='肉类供应商', username='meat-detail', password='detail-password', is_active=True)
        db.session.add_all((first_supplier, second_supplier))
        db.session.flush()
        first_order = SupplierOrder(order_sn=self.order.order_sn, supplier_id=first_supplier.id, status=10)
        second_order = SupplierOrder(order_sn=self.order.order_sn, supplier_id=second_supplier.id, status=10)
        db.session.add_all((first_order, second_order))
        db.session.commit()

        login = self.client.post('/supplier/login', json={
            'username': first_supplier.username, 'password': 'detail-password'
        })
        headers = {'Authorization': f"Bearer {login.get_json()['token']}"}
        path = f'/supplier/orders/{first_order.id}/detail?supplier_id={first_supplier.id}'
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.get(f'/supplier/orders/{second_order.id}/detail?supplier_id={first_supplier.id}',
                                         headers=headers).status_code, 404)
        self.assertEqual(self.client.get(f'/supplier/orders/{second_order.id}/detail?supplier_id={second_supplier.id}',
                                         headers=headers).status_code, 403)
        detail = self.client.get(path, headers=headers)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.get_json()['products'], [{
            'name': '青菜肉类组合', 'quantity': 2, 'unit': '份',
            'processing_option': '切片', 'is_preorder': False
        }])
        self.assertEqual(detail.get_json()['order_status_text'], '待配货')
        self.assertEqual(detail.get_json()['receiver_name'], '测试收货人')
        self.assertEqual(detail.get_json()['receiver_phone'], '13800000000')
        self.assertEqual(detail.get_json()['receiver_address'], '测试路 1 号 203 室')
        self.assertEqual(detail.get_json()['remark'], '请放门口')
        supplier_list = self.client.get(f'/supplier/orders?supplier_id={first_supplier.id}', headers=headers)
        self.assertNotIn('13800000000', supplier_list.get_data(as_text=True))

        self.order.refund_status = 30
        db.session.commit()
        refunded = self.client.get(path, headers=headers).get_json()
        self.assertEqual(refunded['order_status_text'], '已退款')
        self.assertEqual(refunded['fulfillment_notice'], '已退款，停止备货')

    def test_successful_refund_is_separate_from_supplier_preparation(self):
        headers = self._paid_admin_headers()
        supplier = Supplier(name='退款供应商', username='refunded-supplier', password='supplier-password', is_active=True, is_deleted=False)
        db.session.add(supplier)
        db.session.flush()
        db.session.add(SupplierOrder(order_sn=self.order.order_sn, supplier_id=supplier.id, status=10))
        db.session.add(ManualRefund(order_sn=self.order.order_sn, transaction_id='wechat-transaction-id',
                                    order_total_fen=1600, refund_fen=1600, status='SUCCESS'))
        db.session.commit()
        login = self.client.post('/supplier/login', json={'username': supplier.username, 'password': 'supplier-password'}).get_json()
        supplier_headers = {'Authorization': f"Bearer {login['token']}"}
        path = f'/supplier/orders?supplier_id={supplier.id}'
        self.assertEqual(self.client.get(path + '&status=10', headers=supplier_headers).get_json()['supplier_orders'], [])
        refunded = self.client.get(path + '&status=refunded', headers=supplier_headers).get_json()['supplier_orders']
        self.assertEqual(refunded[0]['status_text'], '已退款，停止备货')
        self.assertFalse(refunded[0]['can_prepare'])
        self.assertEqual(self.client.get(f'/supplier/order-alerts?supplier_id={supplier.id}',
                                         headers=supplier_headers).get_json()['pending_count'], 0)
        settlement = self.client.get(f'/supplier/settlement?supplier_id={supplier.id}',
                                     headers=supplier_headers).get_json()['summary']
        self.assertEqual(settlement['pending_count'], 0)
        self.assertEqual(settlement['refunded_count'], 1)
        self.assertEqual(self.client.get('/admin/orders?status=20', headers=headers).get_json()['orders'], [])
        self.assertEqual(self.client.get('/admin/orders?status=after_sale', headers=headers)
                         .get_json()['orders'][0]['status_text'], '已退款')
        self.assertEqual(self.client.get('/admin/supplier-orders?status=10', headers=headers).get_json()['supplier_orders'], [])
        self.assertEqual(self.client.get('/admin/supplier-orders?status=refunded', headers=headers).get_json()['supplier_orders'][0]['status_text'], '已退款，停止备货')

    def test_supplier_preparation_waits_until_payment_is_confirmed(self):
        supplier = Supplier(name='付款提醒供应商', username='payment-alert-supplier',
                            password='supplier-password', is_active=True, is_deleted=False)
        db.session.add(supplier)
        db.session.flush()
        supplier_order = SupplierOrder(order_sn=self.order.order_sn, supplier_id=supplier.id, status=10)
        db.session.add(supplier_order)
        db.session.commit()

        login = self.client.post('/supplier/login', json={
            'username': supplier.username, 'password': 'supplier-password'
        }).get_json()
        supplier_headers = {'Authorization': f"Bearer {login['token']}"}
        path = f'/supplier/orders?supplier_id={supplier.id}'
        alerts_path = f'/supplier/order-alerts?supplier_id={supplier.id}'
        self.assertEqual(self.client.get(alerts_path).status_code, 401)
        self.assertEqual(self.client.get(alerts_path, headers=supplier_headers).get_json()['pending_count'], 0)
        self.assertEqual(self.client.get(path + '&status=10', headers=supplier_headers)
                         .get_json()['supplier_orders'], [])
        unpaid = self.client.get(path + '&status=unpaid', headers=supplier_headers).get_json()['supplier_orders']
        self.assertEqual(unpaid[0]['status_text'], '待付款，暂不备货')
        self.assertFalse(unpaid[0]['can_prepare'])
        self.assertEqual(self.client.put(f'/supplier/orders/{supplier_order.id}/status?supplier_id={supplier.id}',
                                         headers=supplier_headers, json={'status': 20}).status_code, 409)

        self.order.order_status = 20
        db.session.commit()
        ready = self.client.get(path + '&status=10', headers=supplier_headers).get_json()['supplier_orders']
        self.assertEqual(len(ready), 1)
        self.assertTrue(ready[0]['can_prepare'])
        self.assertEqual(self.client.get(alerts_path, headers=supplier_headers).get_json()['pending_ids'], [supplier_order.id])
        self.assertEqual(self.client.get(path + '&status=unpaid', headers=supplier_headers)
                         .get_json()['supplier_orders'], [])

    def test_legacy_refund_success_is_also_removed_from_preparation(self):
        headers = self._paid_admin_headers()
        supplier = Supplier(name='历史退款供应商', username='legacy-refund-supplier',
                            password='supplier-password', is_active=True, is_deleted=False)
        db.session.add(supplier)
        db.session.flush()
        self.order.refund_status = 30
        db.session.add(SupplierOrder(order_sn=self.order.order_sn, supplier_id=supplier.id, status=10))
        db.session.commit()
        self.assertEqual(self.client.get('/admin/orders?status=20', headers=headers).get_json()['orders'], [])
        self.assertEqual(self.client.get('/admin/orders?status=70', headers=headers)
                         .get_json()['orders'][0]['status_text'], '已退款')
        self.assertEqual(self.client.get('/admin/supplier-orders?status=10', headers=headers).get_json()['supplier_orders'], [])
        self.assertEqual(self.client.get('/admin/supplier-orders?status=refunded', headers=headers)
                         .get_json()['supplier_orders'][0]['status_text'], '已退款，停止备货')

    def test_flash_sale_price_is_used_by_cart_and_order_snapshot(self):
        headers = self._paid_admin_headers()
        now = datetime.now(timezone.utc)
        window = {
            'flash_price': '5.00',
            'flash_start_at': (now - timedelta(hours=1)).isoformat(),
            'flash_end_at': (now + timedelta(hours=1)).isoformat(),
        }
        product_id = self.cart.product_id
        bad = self.client.put(f'/admin/products/{product_id}', headers=headers,
                              json={**window, 'flash_price': '9.00'})
        self.assertEqual(bad.status_code, 400)
        saved = self.client.put(f'/admin/products/{product_id}', headers=headers, json=window)
        self.assertEqual(saved.status_code, 200, saved.get_json())
        listed = self.client.get('/client/products').get_json()['products'][0]
        self.assertTrue(listed['flash_active'])
        self.assertEqual(listed['price'], '5.00')
        cart = self.client.get('/client/cart', headers=self.a).get_json()
        self.assertEqual(cart['total_price'], '10.00')

        zone = DeliveryZone(zone_name='促销区域', center_lng=Decimal('116.1'), center_lat=Decimal('39.9'), delivery_fee=Decimal('0'))
        db.session.add(zone)
        db.session.commit()
        with patch('client_routes.check_delivery_available', return_value={'available': True, 'zone': zone}):
            changed = self.client.post('/client/orders', headers=self.a,
                                       json={'address_id': self.address_id, 'expected_total_amount': '16.00'})
            self.assertEqual(changed.status_code, 409)
            placed = self.client.post('/client/orders', headers=self.a,
                                      json={'address_id': self.address_id, 'expected_total_amount': '10.00'})
        self.assertEqual(placed.status_code, 201, placed.get_json())
        self.assertEqual(OrderItem.query.filter_by(order_sn=placed.get_json()['order_sn']).first().price, Decimal('5.00'))
        expired = {**window,
                   'flash_start_at': (now - timedelta(hours=3)).isoformat(),
                   'flash_end_at': (now - timedelta(hours=1)).isoformat()}
        self.assertEqual(self.client.put(f'/admin/products/{product_id}', headers=headers, json=expired).status_code, 200)
        detail = self.client.get(f'/client/products/{product_id}').get_json()
        self.assertFalse(detail['flash_active'])
        self.assertEqual(detail['price'], '8.00')
        removed = self.client.put(f'/admin/products/{product_id}', headers=headers, json={
            'flash_price': None, 'flash_start_at': None, 'flash_end_at': None
        })
        self.assertEqual(removed.status_code, 200)
        product = self.client.get(f'/admin/products/{product_id}', headers=headers).get_json()
        self.assertIsNone(product['flash_price'])
        self.assertIsNone(product['flash_start_at'])
        self.assertIsNone(product['flash_end_at'])

    def test_flash_only_listing_excludes_regular_and_expired_products_across_pages(self):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        first = self.cart.product
        first.flash_price = Decimal('5.00')
        first.flash_start_at = now - timedelta(hours=1)
        first.flash_end_at = now + timedelta(hours=1)
        active = Product(name='second flash', price=Decimal('12.00'), unit='item', is_active=True,
                         flash_price=Decimal('9.00'), flash_start_at=now - timedelta(hours=1),
                         flash_end_at=now + timedelta(hours=1))
        expired = Product(name='expired flash', price=Decimal('12.00'), unit='item', is_active=True,
                          flash_price=Decimal('9.00'), flash_start_at=now - timedelta(hours=3),
                          flash_end_at=now - timedelta(hours=1))
        regular = Product(name='regular', price=Decimal('12.00'), unit='item', is_active=True)
        db.session.add_all([active, expired, regular])
        db.session.commit()
        first_page = self.client.get('/client/products?flash_only=true&page=1&page_size=1').get_json()
        second_page = self.client.get('/client/products?flash_only=true&page=2&page_size=1').get_json()
        third_page = self.client.get('/client/products?flash_only=true&page=3&page_size=1').get_json()
        self.assertTrue(first_page['has_more'])
        self.assertFalse(second_page['has_more'])
        self.assertEqual(third_page['products'], [])
        ids = [first_page['products'][0]['id'], second_page['products'][0]['id']]
        self.assertEqual(set(ids), {first.id, active.id})
        self.assertTrue(all(row['flash_active'] for row in first_page['products'] + second_page['products']))

    def test_delivery_rules_are_editable_and_enforced_at_checkout(self):
        headers = self._paid_admin_headers()
        create = self.client.post('/admin/delivery-zones', headers=headers, json={
            'zone_name': '起送测试区', 'center_lng': '116.1', 'center_lat': '39.9',
            'minimum_order_amount': '20.00', 'delivery_fee': '5.00',
            'free_delivery_threshold': '30.00',
        })
        self.assertEqual(create.status_code, 201, create.get_json())
        zone_id = create.get_json()['id']
        zone = db.session.get(DeliveryZone, zone_id)
        rule = self.client.get('/client/delivery-zones').get_json()['zones'][0]
        self.assertEqual(rule['minimum_order_amount'], '20.00')
        self.assertEqual(rule['free_delivery_threshold'], '30.00')

        with patch('client_routes.check_delivery_available', return_value={'available': True, 'zone': zone, 'distance': 100}):
            checked = self.client.post('/client/delivery/check', json={'lat': '39.9', 'lng': '116.1'})
            self.assertEqual(checked.get_json()['minimum_order_amount'], '20.00')
            short = self.client.post('/client/orders', headers=self.a, json={'address_id': self.address_id})
            self.assertEqual(short.status_code, 400)
            self.assertIn('还差¥4.00', short.get_json()['message'])
            self.assertEqual(OrderMaster.query.count(), 1)

            for bad in ('NaN', '-1', '1.001', '100000000'):
                invalid = self.client.put(f'/admin/delivery-zones/{zone_id}', headers=headers,
                                          json={'delivery_fee': bad})
                self.assertEqual(invalid.status_code, 400)
            self.assertEqual(self.client.put(f'/admin/delivery-zones/{zone_id}', headers=headers,
                                             json={'free_delivery_threshold': '19.99'}).status_code, 400)

            updated = self.client.put(f'/admin/delivery-zones/{zone_id}', headers=headers,
                                      json={'minimum_order_amount': '16.00', 'free_delivery_threshold': '20.00'})
            self.assertEqual(updated.status_code, 200)
            paid_fee = self.client.post('/client/orders', headers=self.a,
                                        json={'address_id': self.address_id, 'expected_total_amount': '21.00'})
            self.assertEqual(paid_fee.status_code, 201, paid_fee.get_json())
            self.assertEqual(db.session.get(OrderMaster, paid_fee.get_json()['order_sn']).delivery_fee, Decimal('5.00'))

            self.assertEqual(self.client.put(f'/admin/delivery-zones/{zone_id}', headers=headers,
                                             json={'free_delivery_threshold': '16.00'}).status_code, 200)
            db.session.add(Cart(user_id=self.a_id, product_id=self.cart.product_id, quantity=2))
            db.session.commit()
            stale = self.client.post('/client/orders', headers=self.a,
                                     json={'address_id': self.address_id, 'expected_total_amount': '21.00'})
            self.assertEqual(stale.status_code, 409)
            free = self.client.post('/client/orders', headers=self.a,
                                    json={'address_id': self.address_id, 'expected_total_amount': '16.00'})
            self.assertEqual(free.status_code, 201, free.get_json())
            self.assertEqual(db.session.get(OrderMaster, free.get_json()['order_sn']).delivery_fee, Decimal('0.00'))

        cleared = self.client.put(f'/admin/delivery-zones/{zone_id}', headers=headers,
                                  json={'free_delivery_threshold': None})
        self.assertEqual(cleared.status_code, 200)
        self.assertIsNone(self.client.get(f'/admin/delivery-zones/{zone_id}', headers=headers)
                          .get_json()['free_delivery_threshold'])

    def test_nearby_free_delivery_uses_address_distance_and_server_quote(self):
        from delivery_pricing import delivery_fee_for_order

        headers = self._paid_admin_headers()
        create = self.client.post('/admin/delivery-zones', headers=headers, json={
            'zone_name': '两公里测试区', 'center_lng': '116.1', 'center_lat': '39.9',
            'radius': 5000, 'nearby_free_radius': 2000,
            'delivery_fee': '5.00', 'free_delivery_threshold': '30.00',
        })
        self.assertEqual(create.status_code, 201, create.get_json())
        zone = db.session.get(DeliveryZone, create.get_json()['id'])
        self.assertEqual(delivery_fee_for_order(zone, Decimal('16.00'), 2000), Decimal('0.00'))
        self.assertEqual(delivery_fee_for_order(zone, Decimal('16.00'), 2000.01), Decimal('5.00'))
        self.assertEqual(delivery_fee_for_order(zone, Decimal('30.00'), 4000), Decimal('0.00'))
        self.assertEqual(self.client.put(f'/admin/delivery-zones/{zone.id}', headers=headers,
                                         json={'nearby_free_radius': 5001}).status_code, 400)
        self.assertEqual(self.client.put(f'/admin/delivery-zones/{zone.id}', headers=headers,
                                         json={'radius': 1999}).status_code, 400)

        with patch('client_routes.check_delivery_available') as check:
            check.return_value = {'available': True, 'zone': zone, 'distance': 2000}
            near = self.client.post('/client/delivery/check', json={
                'lat': '39.9', 'lng': '116.1', 'goods_total': '16.00',
            }).get_json()
            self.assertEqual(near['effective_delivery_fee'], '0.00')
            self.assertEqual(near['delivery_fee'], '0.00')
            self.assertEqual(near['base_delivery_fee'], '5.00')
            self.assertEqual(near['nearby_free_radius'], 2000)
            legacy = self.client.post('/client/delivery/check', json={'lat': '39.9', 'lng': '116.1'}).get_json()
            self.assertEqual(legacy['delivery_fee'], '0.00')
            placed_near = self.client.post('/client/orders', headers=self.a,
                                           json={'address_id': self.address_id, 'expected_total_amount': '16.00'})
            self.assertEqual(placed_near.status_code, 201, placed_near.get_json())

            db.session.add(Cart(user_id=self.a_id, product_id=self.cart.product_id, quantity=2))
            db.session.commit()
            check.return_value = {'available': True, 'zone': zone, 'distance': 2000.01}
            outer = self.client.post('/client/delivery/check', json={
                'lat': '39.9', 'lng': '116.1', 'goods_total': '16.00',
            }).get_json()
            self.assertEqual(outer['effective_delivery_fee'], '5.00')
            self.assertEqual(outer['delivery_fee'], '5.00')
            self.assertEqual(outer['distance'], 2001)
            placed_outer = self.client.post('/client/orders', headers=self.a,
                                            json={'address_id': self.address_id, 'expected_total_amount': '21.00'})
            self.assertEqual(placed_outer.status_code, 201, placed_outer.get_json())
            self.assertEqual(db.session.get(OrderMaster, placed_outer.get_json()['order_sn']).delivery_fee, Decimal('5.00'))

    def test_admin_can_cancel_supplier_preparation_during_manual_refund(self):
        headers = self._paid_admin_headers()
        supplier = Supplier(name='取消备货供应商', username='cancel-supplier', password='supplier-password',
                            is_active=True, is_deleted=False)
        db.session.add(supplier)
        db.session.flush()
        supplier_order = SupplierOrder(order_sn=self.order.order_sn, supplier_id=supplier.id, status=10)
        db.session.add(supplier_order)
        db.session.commit()
        with patch('wechat_pay_support.query_manual_refund', return_value=self._manual_refund_payload()):
            self.assertEqual(self.client.post(f'/admin/orders/{self.order.order_sn}/manual-refunds',
                                              headers=headers, json={'out_refund_no': 'REFUND_ORDER_A',
                                                                     'operator_note': '人工退款'}).status_code, 201)
        self.assertEqual(self.client.put(f'/admin/supplier-orders/{supplier_order.id}/status', headers=headers,
                                         json={'status': 40}).status_code, 200)
        self.assertEqual(db.session.get(SupplierOrder, supplier_order.id).status, 40)

    def test_supplier_id_cannot_be_switched(self):
        one = Supplier(name='One', username='one', password='supplier-password', is_active=True, is_deleted=False)
        two = Supplier(name='Two', username='two', password='supplier-password-2', is_active=True, is_deleted=False)
        db.session.add_all((one, two))
        db.session.commit()
        token = self.client.post('/supplier/login', json={'username': 'one', 'password': 'supplier-password'}).get_json()['token']
        headers = {'Authorization': f'Bearer {token}'}
        self.assertEqual(self.client.get(f'/supplier/profile?supplier_id={one.id}', headers=headers).status_code, 200)
        self.assertEqual(self.client.get(f'/supplier/profile?supplier_id={two.id}', headers=headers).status_code, 403)
        self.assertEqual(self.client.get(f'/supplier/orders?supplier_id={two.id}', headers=headers).status_code, 403)
        self.assertEqual(self.client.get(f'/supplier/profile?supplier_id={one.id}').status_code, 401)


if __name__ == '__main__':
    unittest.main()
