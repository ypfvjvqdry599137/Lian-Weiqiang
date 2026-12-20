from flask import current_app, request

from extensions import db


DEFAULT_BANNER_PATH = '/admin-panel/images/home-default.jpg'


def get_home_content():
    from models import HomeContent
    return db.session.get(HomeContent, 1)


def home_content_payload(row):
    base = (current_app.config.get('PUBLIC_BASE_URL') or request.host_url.rstrip('/')).rstrip('/')
    announcement = (row.announcement or '').strip() if row else ''
    return {
        'banner_url': (row.banner_url or '').strip() if row and row.banner_url else base + DEFAULT_BANNER_PATH,
        'announcement': announcement if row and row.announcement_enabled else '',
        'announcement_enabled': bool(row.announcement_enabled) if row else False,
    }
