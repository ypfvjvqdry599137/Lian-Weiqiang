import os
import sys
import unittest

from flask import Flask
import werkzeug
from werkzeug.security import generate_password_hash

if not hasattr(werkzeug, '__version__'):
    werkzeug.__version__ = '3.0.0'

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from admin_routes import admin_bp
from client_routes import client_bp
from extensions import db
from models import CustomerServiceSettings


class CustomerServiceSettingsTestCase(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI='sqlite://',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            AUTH_SIGNING_KEY='service-test-signing-key-with-more-than-32-chars',
            ADMIN_PASSWORD_HASH=generate_password_hash('admin-test-password', method='pbkdf2:sha256:1000'),
        )
        db.init_app(self.app)
        self.app.register_blueprint(admin_bp)
        self.app.register_blueprint(client_bp)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self.client = self.app.test_client()
        token = self.client.post('/admin/auth/login', json={'password': 'admin-test-password'}).get_json()['token']
        self.admin_headers = {'Authorization': f'Bearer {token}'}

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_public_settings_follow_admin_edit_and_can_be_disabled(self):
        self.assertEqual(self.client.get('/admin/customer-service').status_code, 401)
        self.assertEqual(self.client.get('/client/customer-service').get_json(), {
            'phone': '', 'service_hours': '', 'wechat_enabled': False,
        })

        saved = self.client.put('/admin/customer-service', headers=self.admin_headers, json={
            'phone': ' 400-123-4567 ',
            'service_hours': '每天 08:00–20:00',
            'wechat_enabled': True,
        })
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(self.client.get('/client/customer-service').get_json(), {
            'phone': '400-123-4567',
            'service_hours': '每天 08:00–20:00',
            'wechat_enabled': True,
        })

        disabled = self.client.put('/admin/customer-service', headers=self.admin_headers, json={
            'phone': '', 'service_hours': '', 'wechat_enabled': False,
        })
        self.assertEqual(disabled.status_code, 200)
        self.assertEqual(self.client.get('/client/customer-service').get_json()['phone'], '')

    def test_invalid_phone_cannot_replace_saved_settings(self):
        valid = {'phone': '0595-12345678', 'service_hours': '工作日 09:00–18:00', 'wechat_enabled': False}
        self.assertEqual(self.client.put('/admin/customer-service', headers=self.admin_headers, json=valid).status_code, 200)
        invalid = {**valid, 'phone': 'not-a-phone'}
        self.assertEqual(self.client.put('/admin/customer-service', headers=self.admin_headers, json=invalid).status_code, 400)
        self.assertEqual(self.client.get('/client/customer-service').get_json()['phone'], valid['phone'])


if __name__ == '__main__':
    unittest.main()
