import io
import os
import sys
import tempfile
import unittest

from flask import Flask
from PIL import Image
import werkzeug
from werkzeug.security import generate_password_hash

if not hasattr(werkzeug, '__version__'):
    werkzeug.__version__ = '3.0.0'

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from admin_routes import admin_bp
from client_routes import client_bp
from extensions import db
from models import HomeContent


class HomeContentTestCase(unittest.TestCase):
    def setUp(self):
        self.uploads = tempfile.TemporaryDirectory()
        self.app = Flask(__name__)
        self.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI='sqlite://',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            AUTH_SIGNING_KEY='home-test-signing-key-with-more-than-32-chars',
            ADMIN_PASSWORD_HASH=generate_password_hash('admin-test-password', method='pbkdf2:sha256:1000'),
            PUBLIC_BASE_URL='https://example.test',
            UPLOAD_FOLDER=self.uploads.name,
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
        self.uploads.cleanup()

    def upload_image(self, filename='banner.jpg'):
        image = Image.new('RGB', (48, 32), 'green')
        data = io.BytesIO()
        image.save(data, 'JPEG')
        data.seek(0)
        response = self.client.post(
            '/admin/uploads/product-image',
            data={'image': (data, filename)},
            headers=self.admin_headers,
            content_type='multipart/form-data',
        )
        self.assertEqual(response.status_code, 201)
        return response.get_json()

    def test_admin_can_change_banner_and_announcement_for_public_home(self):
        self.assertEqual(self.client.get('/admin/home-content').status_code, 401)
        default = self.client.get('/client/home-content').get_json()
        self.assertEqual(default['banner_url'], 'https://example.test/admin-panel/images/home-default.jpg')
        self.assertEqual(default['announcement'], '')

        image = self.upload_image()
        saved = self.client.put('/admin/home-content', headers=self.admin_headers, json={
            'banner_url': image['image_url'],
            'announcement': '今天新鲜到家',
            'announcement_enabled': True,
        })
        self.assertEqual(saved.status_code, 200)
        public = self.client.get('/client/home-content').get_json()
        self.assertEqual(public['banner_url'], image['image_url'])
        self.assertEqual(public['announcement'], '今天新鲜到家')

        hidden = self.client.put('/admin/home-content', headers=self.admin_headers, json={
            'banner_url': image['image_url'],
            'announcement': '今天新鲜到家',
            'announcement_enabled': False,
        })
        self.assertEqual(hidden.status_code, 200)
        self.assertEqual(self.client.get('/client/home-content').get_json()['announcement'], '')
        self.assertEqual(self.client.get('/admin/home-content', headers=self.admin_headers).get_json()['announcement_text'], '今天新鲜到家')

    def test_uploaded_category_icon_is_available_to_client(self):
        image = self.upload_image()
        created = self.client.post('/admin/categories', headers=self.admin_headers, json={
            'name': '时令水果', 'icon': image['thumbnail_url'], 'sort_order': 10, 'is_active': True,
        })
        self.assertEqual(created.status_code, 201)
        categories = self.client.get('/client/categories').get_json()['categories']
        self.assertEqual(categories[0]['icon'], image['thumbnail_url'])

    def test_chinese_jpg_filename_can_be_uploaded(self):
        image = self.upload_image('鲜配居新鲜食材套餐.jpg')
        self.assertTrue(image['image_url'].endswith('-detail.jpg'))
        self.assertTrue(image['thumbnail_url'].endswith('-thumb.jpg'))


if __name__ == '__main__':
    unittest.main()
