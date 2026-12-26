import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

from flask import Flask
import werkzeug
from werkzeug.security import generate_password_hash

if not hasattr(werkzeug, '__version__'):
    werkzeug.__version__ = '3.0.0'

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from admin_routes import admin_bp
from auth import issue_token
from client_routes import client_bp, mark_order_paid
from delivery_schedule import (delivery_options, delivery_preview, delivery_promise,
                               slot_label, validate_schedule, validate_slot_settings)
from extensions import db
from models import (Cart, ClientIdentity, DeliverySchedule, DeliveryZone,
                    FulfillmentIssue, OrderMaster, Product, User, UserAddress)


class DeliveryScheduleTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI='sqlite://',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            AUTH_SIGNING_KEY='delivery-schedule-test-key-at-least-32-characters',
            ADMIN_PASSWORD_HASH=generate_password_hash('test-password'),
        )
        db.init_app(self.app)
        self.app.register_blueprint(admin_bp)
        self.app.register_blueprint(client_bp)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self.client = self.app.test_client()
        token = issue_token('admin', 1, self.app.config['ADMIN_PASSWORD_HASH'])
        self.admin_headers = {'Authorization': f'Bearer {token}'}
        self.zone = DeliveryZone(zone_name='测试区', center_lng=Decimal('118'),
                                 center_lat=Decimal('25'), delivery_time='30分钟')
        db.session.add(self.zone)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_admin_settings_and_public_quote(self):
        settings = {'enabled': True, 'cutoff_time': '18:00',
                    'morning_start': '08:00', 'morning_end': '10:00'}
        self.assertEqual(self.client.put('/admin/delivery-schedule', json=settings).status_code, 401)
        self.assertEqual(self.client.put('/admin/delivery-schedule', headers=self.admin_headers,
                                         json=settings).status_code, 200)
        self.assertEqual(self.client.get('/admin/delivery-schedule', headers=self.admin_headers)
                         .get_json()['cutoff_time'], '18:00')
        with patch('client_routes.check_delivery_available', return_value={
            'available': True, 'zone': self.zone, 'distance': 100,
        }):
            quote = self.client.post('/client/delivery/check', json={
                'lat': 25, 'lng': 118, 'goods_total': '20.00',
            })
        self.assertEqual(quote.status_code, 200)
        self.assertEqual(quote.get_json()['delivery_schedule']['cutoff_time'], '18:00')
        self.assertEqual(self.client.put('/admin/delivery-schedule', headers=self.admin_headers,
                                         json={**settings, 'morning_end': '07:00'}).status_code, 400)
        self.assertEqual(self.client.put('/admin/delivery-schedule', headers=self.admin_headers,
                                         json={'enabled': False}).get_json()['enabled'], False)

    def test_admin_can_enable_selectable_windows(self):
        settings = {'enabled': True, 'cutoff_time': '18:00',
                    'morning_start': '08:00', 'morning_end': '10:00',
                    'slot_selection_enabled': True, 'lead_minutes': 45, 'morning_capacity': 3,
                    'daytime_slots': [{'start': '10:00', 'end': '12:00', 'capacity': 5}]}
        saved = self.client.put('/admin/delivery-schedule', headers=self.admin_headers, json=settings)
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.get_json()['slot_selection_enabled'])
        self.assertEqual(saved.get_json()['daytime_slots'], settings['daytime_slots'])
        with patch('client_routes.check_delivery_available', return_value={
            'available': True, 'zone': self.zone, 'distance': 100,
        }):
            quote = self.client.post('/client/delivery/check', json={
                'lat': 25, 'lng': 118, 'goods_total': '20.00',
            })
        self.assertTrue(quote.get_json()['delivery_schedule']['options'])
        invalid = self.client.put('/admin/delivery-schedule', headers=self.admin_headers,
                                  json={**settings, 'daytime_slots': [
                                      {'start': '09:00', 'end': '12:00', 'capacity': 5}]})
        self.assertEqual(invalid.status_code, 400)

    def test_boundary_and_payment_snapshot(self):
        schedule = DeliverySchedule(id=1, is_enabled=True, cutoff_time='18:00',
                                    morning_start='08:00', morning_end='10:00')
        db.session.add(schedule)
        db.session.commit()
        def utc(hour, minute):
            return datetime(2026, 11, 17, hour, minute, tzinfo=timezone.utc)

        self.assertEqual(delivery_promise(schedule, self.zone, utc(9, 59)), '预计付款后30分钟送达')
        self.assertEqual(delivery_promise(schedule, self.zone, utc(10, 0)),
                         '2026-11-18 08:00–10:00 配送')
        self.assertEqual(delivery_promise(schedule, self.zone, utc(16, 30)),
                         '2026-11-18 08:00–10:00 配送')
        self.assertEqual(delivery_promise(schedule, self.zone, utc(23, 0)),
                         '2026-11-18 08:00–10:00 配送')
        self.assertFalse(delivery_preview(schedule, self.zone, utc(9, 59))['is_scheduled_morning'])
        self.assertTrue(delivery_preview(schedule, self.zone, utc(10, 0))['is_scheduled_morning'])
        self.assertTrue(delivery_preview(schedule, self.zone, utc(23, 0))['is_scheduled_morning'])

        user = User(openid='schedule-test-user')
        db.session.add(user)
        db.session.flush()
        order = OrderMaster(order_sn='SCHEDULE-TEST', user_id=user.id,
                            zone_id=self.zone.id, order_status=10)
        db.session.add(order)
        db.session.commit()
        with patch('client_routes.split_order_to_supplier_orders'):
            self.assertTrue(mark_order_paid(order, 'wechat-transaction', '2026-11-17T18:00:00+08:00'))
        self.assertEqual(order.delivery_promise, '2026-11-18 08:00–10:00 配送')
        self.assertEqual(order.paid_at, datetime(2026, 11, 17, 10, 0))
        schedule.cutoff_time = '19:00'
        self.assertEqual(order.delivery_promise, '2026-11-18 08:00–10:00 配送')

    def test_prepay_returns_current_delivery_arrangement(self):
        schedule = DeliverySchedule(id=1, is_enabled=True, cutoff_time='18:00',
                                    morning_start='08:00', morning_end='10:00')
        user = User(openid='prepay-schedule-user')
        db.session.add_all((schedule, user))
        db.session.flush()
        db.session.add(ClientIdentity(openid=user.openid, user_id=user.id))
        db.session.add(OrderMaster(order_sn='PREPAY-SCHEDULE', user_id=user.id,
                                   zone_id=self.zone.id, order_status=10,
                                   final_amount=Decimal('20.00')))
        db.session.commit()
        headers = {'Authorization': f'Bearer {issue_token("client", user.id, user.openid)}'}
        with patch('wechat_pay_support.create_jsapi_prepay', return_value={
            'prepay_id': 'test-prepay', 'payment': {'package': 'prepay_id=test-prepay'},
        }):
            response = self.client.post('/client/orders/PREPAY-SCHEDULE/wechat-pay', headers=headers)
        self.assertEqual(response.status_code, 200)
        arrangement = response.get_json()['delivery_schedule']
        self.assertTrue(arrangement['enabled'])
        self.assertEqual(arrangement['cutoff_time'], '18:00')
        self.assertTrue(arrangement['promise'])

    def test_closed_or_refunding_order_has_no_customer_delivery_promise(self):
        schedule = DeliverySchedule(id=1, is_enabled=True, cutoff_time='18:00',
                                    morning_start='08:00', morning_end='10:00')
        user = User(openid='closed-schedule-user')
        db.session.add_all((schedule, user))
        db.session.flush()
        db.session.add(ClientIdentity(openid=user.openid, user_id=user.id))
        order = OrderMaster(order_sn='CLOSED-SCHEDULE', user_id=user.id,
                            zone_id=self.zone.id, order_status=10)
        db.session.add(order)
        db.session.commit()
        headers = {'Authorization': f'Bearer {issue_token("client", user.id, user.openid)}'}

        def promises():
            listed = self.client.get('/client/orders', headers=headers).get_json()['orders'][0]
            detail = self.client.get('/client/orders/CLOSED-SCHEDULE', headers=headers).get_json()
            return listed['delivery_promise'], detail['delivery_promise']

        self.assertTrue(all(promises()))
        order.order_status = 60
        db.session.commit()
        self.assertEqual(promises(), (None, None))
        order.order_status = 20
        order.paid_at = datetime(2026, 12, 25, 10, 0)
        order.delivery_promise = '2026-12-26 08:00–10:00 配送'
        db.session.commit()
        self.assertEqual(promises(), (order.delivery_promise, order.delivery_promise))
        order.refund_status = 10
        db.session.commit()
        self.assertEqual(promises(), (None, None))
        order.refund_status = 30
        db.session.commit()
        self.assertEqual(promises(), (None, None))
        self.assertEqual(order.delivery_promise, '2026-12-26 08:00–10:00 配送')

    def test_invalid_times(self):
        for values in (
            {'cutoff_time': '18:00', 'morning_start': '10:00', 'morning_end': '08:00'},
            {'cutoff_time': '09:00', 'morning_start': '08:00', 'morning_end': '10:00'},
            {'cutoff_time': '18:00', 'morning_start': '08:00', 'morning_end': '13:00'},
        ):
            with self.assertRaises(ValueError):
                validate_schedule(values)

    def test_selectable_slots_follow_cutoff_lead_time_and_capacity(self):
        settings = {'cutoff_time': '18:00', 'morning_start': '08:00', 'morning_end': '10:00'}
        slots = [{'start': '10:00', 'end': '12:00', 'capacity': 1},
                 {'start': '16:00', 'end': '18:00', 'capacity': 1}]
        values = validate_slot_settings({'slot_selection_enabled': True, 'lead_minutes': 30,
                                         'morning_capacity': 2, 'daytime_slots': slots}, settings)
        schedule = DeliverySchedule(id=1, is_enabled=True, **settings, **values)
        db.session.add(schedule)
        db.session.commit()

        at_utc = datetime(2026, 11, 17, 7, 0, tzinfo=timezone.utc)  # 15:00 China time
        choices = delivery_options(schedule, at_utc)
        self.assertEqual([item['label'] for item in choices], [
            '2026-11-17 16:00–18:00 配送', '2026-11-18 08:00–10:00 配送'])
        self.assertEqual(slot_label(choices[0]['key']), choices[0]['label'])
        held = OrderMaster(order_sn='HELD-SLOT', user_id=self._new_user().id,
                           order_status=10, delivery_slot_key=choices[0]['key'],
                           delivery_slot_reserved_until=(at_utc + timedelta(minutes=15)).replace(tzinfo=None))
        db.session.add(held)
        db.session.commit()
        self.assertEqual(len(delivery_options(schedule, at_utc)), 1)
        self.assertEqual(len(delivery_options(schedule, at_utc, exclude_order_sn='HELD-SLOT')), 2)
        self.assertEqual(len(delivery_options(schedule, at_utc + timedelta(minutes=16))), 2)
        after_cutoff = datetime(2026, 11, 17, 10, 0, tzinfo=timezone.utc)
        after_choices = delivery_options(schedule, after_cutoff)
        self.assertEqual([item['label'] for item in after_choices],
                         ['2026-11-18 08:00–10:00 配送'])
        self.assertTrue(after_choices[0]['requires_cutoff_notice'])

        with self.assertRaises(ValueError):
            validate_slot_settings({'slot_selection_enabled': True, 'daytime_slots':
                                    [{'start': '09:00', 'end': '11:00', 'capacity': 1}]}, settings)

    def _new_user(self):
        user = User(openid=f'slot-user-{User.query.count()}')
        db.session.add(user)
        db.session.flush()
        db.session.add(ClientIdentity(openid=user.openid, user_id=user.id))
        return user

    def test_stale_slot_must_be_changed_before_prepay(self):
        values = validate_slot_settings({'slot_selection_enabled': True,
                                         'daytime_slots': [{'start': '10:00', 'end': '12:00', 'capacity': 1}]},
                                        {'cutoff_time': '18:00', 'morning_start': '08:00', 'morning_end': '10:00'})
        schedule = DeliverySchedule(id=1, is_enabled=True, cutoff_time='18:00',
                                    morning_start='08:00', morning_end='10:00', **values)
        user = self._new_user()
        order = OrderMaster(order_sn='STALE-SLOT', user_id=user.id, zone_id=self.zone.id,
                            order_status=10, final_amount=Decimal('20.00'),
                            delivery_slot_key='2020-01-01|10:00|12:00')
        db.session.add_all((schedule, order))
        db.session.commit()
        headers = {'Authorization': f'Bearer {issue_token("client", user.id, user.openid)}'}

        response = self.client.post('/client/orders/STALE-SLOT/wechat-pay', headers=headers)
        self.assertEqual(response.status_code, 409)
        choices = response.get_json()['delivery_options']
        self.assertTrue(choices)
        detail = self.client.get('/client/orders/STALE-SLOT', headers=headers).get_json()
        self.assertTrue(detail['can_change_delivery_slot'])
        self.assertEqual(detail['delivery_options'][0]['key'], choices[0]['key'])
        changed = self.client.put('/client/orders/STALE-SLOT/delivery-slot', headers=headers,
                                  json={'delivery_slot_key': choices[0]['key']})
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(order.delivery_slot_key, choices[0]['key'])
        with patch('wechat_pay_support.create_jsapi_prepay', return_value={
            'prepay_id': 'slot-prepay', 'payment': {'package': 'prepay_id=slot-prepay'},
        }):
            response = self.client.post('/client/orders/STALE-SLOT/wechat-pay', headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['delivery_schedule']['selected_slot_key'], choices[0]['key'])
        self.assertGreater(order.delivery_slot_reserved_until, datetime.now(timezone.utc).replace(tzinfo=None))

    def test_checkout_rechecks_selected_window_and_saves_it(self):
        values = validate_slot_settings({'slot_selection_enabled': True,
                                         'daytime_slots': [{'start': '10:00', 'end': '12:00', 'capacity': 0}]},
                                        {'cutoff_time': '18:00', 'morning_start': '08:00', 'morning_end': '10:00'})
        schedule = DeliverySchedule(id=1, is_enabled=True, cutoff_time='18:00',
                                    morning_start='08:00', morning_end='10:00', **values)
        user = self._new_user()
        address = UserAddress(user_id=user.id, receiver_name='测试用户', receiver_phone='13800000000',
                              detail_address='1号', full_address='测试地址1号',
                              lng=Decimal('118'), lat=Decimal('25'))
        product = Product(name='测试菜品', price=Decimal('12.00'), unit='份', is_active=True)
        db.session.add_all((schedule, address, product))
        db.session.flush()
        db.session.add(Cart(user_id=user.id, product_id=product.id, quantity=1))
        db.session.commit()
        headers = {'Authorization': f'Bearer {issue_token("client", user.id, user.openid)}'}
        payload = {'address_id': address.id, 'delivery_slot_key': '2020-01-01|10:00|12:00'}
        with patch('client_routes.check_delivery_available', return_value={
            'available': True, 'zone': self.zone, 'distance': 100,
        }), patch('client_routes.split_order_to_supplier_orders', return_value=0):
            stale = self.client.post('/client/orders', headers=headers, json=payload)
            self.assertEqual(stale.status_code, 409)
            selected = stale.get_json()['delivery_options'][0]
            accepted = self.client.post('/client/orders', headers=headers,
                                        json={**payload, 'delivery_slot_key': selected['key']})
        self.assertEqual(accepted.status_code, 201)
        order = db.session.get(OrderMaster, accepted.get_json()['order_sn'])
        self.assertEqual(order.delivery_slot_key, selected['key'])
        self.assertIsNotNone(order.delivery_slot_reserved_until)

    def test_payment_crossing_cutoff_moves_selected_slot_to_next_morning(self):
        values = validate_slot_settings({'slot_selection_enabled': True,
                                         'daytime_slots': [{'start': '16:00', 'end': '18:00', 'capacity': 1}]},
                                        {'cutoff_time': '18:00', 'morning_start': '08:00', 'morning_end': '10:00'})
        schedule = DeliverySchedule(id=1, is_enabled=True, cutoff_time='18:00',
                                    morning_start='08:00', morning_end='10:00', **values)
        user = self._new_user()
        order = OrderMaster(order_sn='CUTOFF-SLOT', user_id=user.id, zone_id=self.zone.id,
                            order_status=10, delivery_slot_key='2026-11-17|16:00|18:00')
        db.session.add_all((schedule, order))
        db.session.commit()
        with patch('client_routes.split_order_to_supplier_orders'):
            self.assertTrue(mark_order_paid(order, 'slot-transaction', '2026-11-17T18:00:00+08:00'))
        self.assertEqual(order.delivery_slot_key, '2026-11-18|08:00|10:00')
        self.assertEqual(order.delivery_promise, '2026-11-18 08:00–10:00 配送')

    def test_paid_order_without_capacity_creates_fulfillment_issue(self):
        values = validate_slot_settings({'slot_selection_enabled': True, 'morning_capacity': 1,
                                         'daytime_slots': [{'start': '16:00', 'end': '18:00', 'capacity': 1}]},
                                        {'cutoff_time': '18:00', 'morning_start': '08:00', 'morning_end': '10:00'})
        schedule = DeliverySchedule(id=1, is_enabled=True, cutoff_time='18:00',
                                    morning_start='08:00', morning_end='10:00', **values)
        user = self._new_user()
        order = OrderMaster(order_sn='NO-CAPACITY', user_id=user.id, zone_id=self.zone.id,
                            order_status=10, delivery_slot_key='2026-11-17|16:00|18:00')
        occupied = OrderMaster(order_sn='OCCUPIED-MORNING', user_id=user.id, zone_id=self.zone.id,
                               order_status=20, paid_at=datetime(2026, 11, 17, 10, 0),
                               delivery_slot_key='2026-11-18|08:00|10:00')
        db.session.add_all((schedule, order, occupied))
        db.session.commit()
        with patch('client_routes.split_order_to_supplier_orders'):
            self.assertTrue(mark_order_paid(order, 'late-transaction', '2026-11-17T18:00:00+08:00'))
        self.assertEqual(order.delivery_promise, '配送时段待商家确认')
        self.assertEqual(FulfillmentIssue.query.filter_by(order_sn=order.order_sn).count(), 1)


if __name__ == '__main__':
    unittest.main()
