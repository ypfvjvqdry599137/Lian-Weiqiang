import os
import sys
import unittest
from decimal import Decimal
from datetime import datetime, timedelta, timezone

from flask import Flask
import werkzeug
from werkzeug.security import generate_password_hash

if not hasattr(werkzeug, '__version__'):
    werkzeug.__version__ = '3.0.0'

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from admin_routes import admin_bp
from extensions import db
from fulfillment import resolve_ingredient_route, split_order_to_supplier_orders
from fulfillment_admin_routes import fulfillment_admin_bp
from models import (
    Category,
    DeliveryStation,
    DeliveryZone,
    Ingredient,
    OrderItem,
    OrderMaster,
    Product,
    ProductIngredient,
    Supplier,
    SupplierOrder,
    User,
)


class SupplierRoutingTestCase(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI='sqlite://',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            AUTH_SIGNING_KEY='supplier-test-signing-key-with-more-than-32-chars',
            ADMIN_PASSWORD_HASH=generate_password_hash('admin-test-password'),
        )
        db.init_app(self.app)
        self.app.register_blueprint(admin_bp)
        self.app.register_blueprint(fulfillment_admin_bp)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self.client = self.app.test_client()
        token = self.client.post('/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']
        self.headers = {'Authorization': f'Bearer {token}'}

        self.vegetables = Category(name='蔬菜')
        self.meat = Category(name='肉类')
        self.zone = DeliveryZone(
            zone_name='测试区域', center_lng=Decimal('118.7'), center_lat=Decimal('24.8'), radius=3000
        )
        db.session.add_all((self.vegetables, self.meat, self.zone))
        db.session.flush()
        self.station = DeliveryStation(zone_id=self.zone.id, station_name='测试配送站')
        db.session.add(self.station)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def create_supplier(self, name, username, category_id):
        response = self.client.post('/admin/suppliers', headers=self.headers, json={
            'name': name,
            'username': username,
            'password': 'supplier-test-password',
            'service_zone_ids': [self.zone.id],
            'supply_category_ids': [category_id],
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()['id']

    def test_supplier_categories_are_saved_and_can_be_edited(self):
        supplier_id = self.create_supplier('蔬菜供应商', 'vegetable-supplier', self.vegetables.id)
        db.session.expire_all()
        response = self.client.get(f'/admin/suppliers/{supplier_id}', headers=self.headers)
        self.assertEqual(response.get_json()['supply_category_ids'], [self.vegetables.id])

        response = self.client.put(f'/admin/suppliers/{supplier_id}', headers=self.headers, json={
            'supply_category_ids': [self.vegetables.id, self.meat.id],
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        db.session.expire_all()
        saved = self.client.get(f'/admin/suppliers/{supplier_id}', headers=self.headers).get_json()
        self.assertEqual(saved['supply_category_ids'], [self.vegetables.id, self.meat.id])

        duplicate = self.client.post('/admin/suppliers', headers=self.headers, json={
            'name': '重复账号', 'username': 'vegetable-supplier', 'password': 'another-password',
        })
        self.assertEqual(duplicate.status_code, 409)
        self.assertIn('已存在', duplicate.get_json()['message'])

        retired = Supplier(name='已删除供应商', username='retired-supplier', password='unused', is_deleted=True)
        db.session.add(retired)
        db.session.commit()
        reused = self.client.post('/admin/suppliers', headers=self.headers, json={
            'name': '复用旧账号', 'username': 'retired-supplier', 'password': 'another-password',
        })
        self.assertEqual(reused.status_code, 409)
        self.assertIn('已存在', reused.get_json()['message'])

    def test_pushplus_topic_is_admin_controlled(self):
        supplier_id = self.create_supplier('蔬菜提醒', 'vegetable-alert', self.vegetables.id)
        response = self.client.put(f'/admin/suppliers/{supplier_id}', headers=self.headers,
                                   json={'pushplus_topic': 'vegetables_private'})
        self.assertEqual(response.status_code, 200)
        saved = self.client.get(f'/admin/suppliers/{supplier_id}', headers=self.headers).get_json()
        self.assertEqual(saved['pushplus_topic'], 'vegetables_private')
        other_id = self.create_supplier('肉类提醒', 'meat-alert', self.meat.id)
        duplicate = self.client.put(f'/admin/suppliers/{other_id}', headers=self.headers,
                                    json={'pushplus_topic': 'vegetables_private'})
        self.assertEqual(duplicate.status_code, 409)
        bad = self.client.put(f'/admin/suppliers/{supplier_id}', headers=self.headers,
                              json={'pushplus_topic': 'wrong group/code'})
        self.assertEqual(bad.status_code, 400)
        cleared = self.client.put(f'/admin/suppliers/{supplier_id}', headers=self.headers,
                                  json={'pushplus_topic': None})
        self.assertEqual(cleared.status_code, 200)
        self.assertIsNone(self.client.get(f'/admin/suppliers/{supplier_id}', headers=self.headers)
                          .get_json()['pushplus_topic'])

    def test_pushplus_message_templates_are_editable_by_admin(self):
        url = '/admin/pushplus/templates'
        self.assertEqual(self.client.get(url).status_code, 401)
        defaults = self.client.get(url, headers=self.headers)
        self.assertEqual(defaults.status_code, 200)
        rows = defaults.get_json()['templates']
        self.assertEqual([row['kind'] for row in rows], ['new', 'stop'])
        self.assertTrue(all(row['title'].startswith('鲜配居：') for row in rows))
        self.assertTrue(all(not row['is_custom'] for row in rows))

        edit_url = f'{url}/new'
        self.assertEqual(self.client.put(edit_url, json={'content': '订单 {order_sn}'}).status_code, 401)
        for invalid in ('无订单号', '订单 {order_sn.__class__}', '订单 {unknown}', '订单 {order_sn'):
            response = self.client.put(edit_url, headers=self.headers, json={'content': invalid})
            self.assertEqual(response.status_code, 400, invalid)
        custom = '订单 {order_sn} 已付款，备货单 {supplier_order_id}：{items}。'
        response = self.client.put(edit_url, headers=self.headers, json={'content': custom})
        self.assertEqual(response.status_code, 200, response.get_json())
        rows = self.client.get(url, headers=self.headers).get_json()['templates']
        self.assertEqual(rows[0]['content'], custom)
        self.assertTrue(rows[0]['is_custom'])
        self.assertEqual(self.client.delete(edit_url, headers=self.headers).status_code, 200)
        rows = self.client.get(url, headers=self.headers).get_json()['templates']
        self.assertFalse(rows[0]['is_custom'])
        self.assertEqual(self.client.put(f'{url}/wrong', headers=self.headers,
                                         json={'content': custom}).status_code, 404)

    def test_rule_does_not_route_vegetables_to_meat_supplier(self):
        vegetables_id = self.create_supplier('蔬菜供应商', 'vegetable-supplier', self.vegetables.id)
        meat_id = self.create_supplier('肉类供应商', 'meat-supplier', self.meat.id)
        ingredient = Ingredient(
            name='青菜', unit='份', category_id=self.vegetables.id,
            supplier_id=vegetables_id, stock=10,
        )
        db.session.add(ingredient)
        db.session.commit()
        wrong_rule = self.client.post('/admin/zone-supply-rules', headers=self.headers, json={
            'zone_id': self.zone.id,
            'station_id': self.station.id,
            'category_id': self.vegetables.id,
            'supplier_id': meat_id,
        })
        self.assertEqual(wrong_rule.status_code, 400, wrong_rule.get_json())
        self.assertIn('供货品类', wrong_rule.get_json()['message'])

        valid_rule = self.client.post('/admin/zone-supply-rules', headers=self.headers, json={
            'zone_id': self.zone.id,
            'station_id': self.station.id,
            'category_id': self.vegetables.id,
            'supplier_id': vegetables_id,
        })
        self.assertEqual(valid_rule.status_code, 201, valid_rule.get_json())
        rule_id = valid_rule.get_json()['id']
        invalid_update = self.client.put(f'/admin/zone-supply-rules/{rule_id}', headers=self.headers, json={
            'supplier_id': meat_id,
        })
        self.assertEqual(invalid_update.status_code, 400, invalid_update.get_json())
        saved_rule = self.client.get(f'/admin/zone-supply-rules/{rule_id}', headers=self.headers).get_json()
        self.assertEqual(saved_rule['supplier_id'], vegetables_id)

        route = resolve_ingredient_route(ingredient, self.zone)
        self.assertEqual(route['supplier'].id, vegetables_id)
        self.assertEqual(route['source'], 'zone_rule')

    def test_product_without_ingredients_creates_fulfillment_issue(self):
        user = User(openid='missing-recipe-user')
        product = Product(name='未配原料商品', price=Decimal('8.00'), unit='份')
        db.session.add_all((user, product))
        db.session.flush()
        order = OrderMaster(order_sn='MISSING_RECIPE_ORDER', user_id=user.id, zone_id=self.zone.id)
        db.session.add(order)
        db.session.add(OrderItem(
            order_sn=order.order_sn, product_id=product.id, product_name=product.name,
            price=product.price, quantity=1, unit=product.unit,
        ))
        db.session.commit()

        result = split_order_to_supplier_orders(order.order_sn)
        db.session.commit()
        self.assertEqual(result['supplier_order_count'], 0)
        self.assertEqual([issue['issue_type'] for issue in result['issues']], ['missing_ingredient'])

    def test_mixed_product_generates_one_supply_order_per_category_supplier(self):
        vegetables_id = self.create_supplier('蔬菜供应商', 'vegetable-supplier', self.vegetables.id)
        meat_id = self.create_supplier('肉类供应商', 'meat-supplier', self.meat.id)
        for category_id, supplier_id in ((self.vegetables.id, vegetables_id), (self.meat.id, meat_id)):
            response = self.client.post('/admin/zone-supply-rules', headers=self.headers, json={
                'zone_id': self.zone.id,
                'station_id': self.station.id,
                'category_id': category_id,
                'supplier_id': supplier_id,
                'is_primary': True,
            })
            self.assertEqual(response.status_code, 201, response.get_json())

        user = User(openid='supplier-routing-user')
        product = Product(name='蔬菜肉类组合', price=Decimal('20.00'), unit='份')
        vegetables = Ingredient(
            name='青菜', unit='份', category_id=self.vegetables.id,
            supplier_id=vegetables_id, stock=10,
        )
        meat = Ingredient(
            name='猪肉', unit='份', category_id=self.meat.id,
            supplier_id=meat_id, stock=10,
        )
        db.session.add_all((user, product, vegetables, meat))
        db.session.flush()
        db.session.add_all((
            ProductIngredient(product_id=product.id, ingredient_id=vegetables.id, quantity_needed=Decimal('1')),
            ProductIngredient(product_id=product.id, ingredient_id=meat.id, quantity_needed=Decimal('2')),
        ))
        order = OrderMaster(
            order_sn='MIXED_SUPPLIER_ORDER', user_id=user.id, zone_id=self.zone.id,
            order_status=20, total_amount=Decimal('20.00'), final_amount=Decimal('20.00'),
        )
        db.session.add(order)
        db.session.add(OrderItem(
            order_sn=order.order_sn, product_id=product.id, product_name=product.name,
            price=product.price, quantity=1, unit=product.unit,
        ))
        db.session.commit()

        result = split_order_to_supplier_orders(order.order_sn)
        db.session.commit()
        self.assertEqual(result['supplier_order_count'], 2)
        self.assertEqual(result['issues'], [])
        orders = SupplierOrder.query.filter_by(order_sn=order.order_sn).all()
        self.assertEqual({item.supplier_id: [part.ingredient_name for part in item.items] for item in orders}, {
            vegetables_id: ['青菜'],
            meat_id: ['猪肉'],
        })

    def test_supply_special_limit_splits_order_and_keeps_price_snapshot(self):
        supplier_id = self.create_supplier('蔬菜供应商', 'special-supplier', self.vegetables.id)
        user = User(openid='special-test-user')
        product = Product(name='青菜套餐', price=Decimal('20.00'), unit='份')
        ingredient = Ingredient(
            name='青菜', unit='斤', category_id=self.vegetables.id,
            supplier_id=supplier_id, price=Decimal('10.00'), stock=20,
        )
        db.session.add_all((user, product, ingredient))
        db.session.flush()
        db.session.add(ProductIngredient(
            product_id=product.id, ingredient_id=ingredient.id, quantity_needed=Decimal('1.00'),
        ))
        db.session.commit()

        special_url = f'/admin/ingredients/{ingredient.id}/special'
        self.assertEqual(self.client.put(special_url, json={
            'price': '6.00', 'quantity_limit': '2.00',
        }).status_code, 401)
        response = self.client.put(special_url, headers=self.headers, json={
            'price': '6.00', 'quantity_limit': '2.00',
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertTrue(response.get_json()['special']['special_active'])

        def create_order(sn, quantity):
            order = OrderMaster(order_sn=sn, user_id=user.id, zone_id=self.zone.id)
            db.session.add(order)
            db.session.add(OrderItem(
                order_sn=sn, product_id=product.id, product_name=product.name,
                price=product.price, quantity=quantity, unit=product.unit,
            ))
            db.session.commit()
            self.assertEqual(split_order_to_supplier_orders(sn)['supplier_order_count'], 1)
            db.session.commit()
            return SupplierOrder.query.filter_by(order_sn=sn).one()

        first = create_order('SPECIAL_ORDER_1', 3)
        self.assertEqual(
            [(line.quantity, line.unit_price, line.total_price, line.is_special) for line in first.items],
            [(Decimal('2.00'), Decimal('6.00'), Decimal('12.00'), True),
             (Decimal('1.00'), Decimal('10.00'), Decimal('10.00'), False)],
        )
        self.assertEqual(ingredient.special_used_quantity, Decimal('2.00'))
        self.assertEqual(create_order('SPECIAL_ORDER_2', 1).items[0].unit_price, Decimal('10.00'))

        self.assertEqual(self.client.delete(special_url, headers=self.headers).status_code, 200)
        self.assertEqual(first.items[0].unit_price, Decimal('6.00'))
        self.assertTrue(first.items[0].is_special)

    def test_supply_special_validation_and_expiry(self):
        supplier_id = self.create_supplier('蔬菜供应商', 'expiring-supplier', self.vegetables.id)
        ingredient = Ingredient(name='白菜', unit='斤', category_id=self.vegetables.id,
                                supplier_id=supplier_id, price=Decimal('10.00'), stock=10)
        db.session.add(ingredient)
        db.session.commit()
        url = f'/admin/ingredients/{ingredient.id}/special'
        for payload in (
            {'price': '10.00', 'quantity_limit': '2'},
            {'price': '9.00'},
            {'price': '9.00', 'quantity_limit': '0'},
            {'price': '9.00', 'end_at': (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()},
        ):
            self.assertEqual(self.client.put(url, headers=self.headers, json=payload).status_code, 400)
        end = datetime.now(timezone.utc) + timedelta(hours=1)
        self.assertEqual(self.client.put(url, headers=self.headers, json={
            'price': '8.00', 'end_at': end.isoformat(),
        }).status_code, 200)
        from supply_specials import special_is_active
        self.assertTrue(special_is_active(ingredient, supplier_id))
        self.assertFalse(special_is_active(ingredient, supplier_id, end.replace(tzinfo=None)))
        self.assertFalse(special_is_active(ingredient, supplier_id + 1))


if __name__ == '__main__':
    unittest.main()
