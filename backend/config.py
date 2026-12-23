import os


def load_env_file(path):
    if not os.path.exists(path):
        return
    with open(path, 'r', encoding='utf-8') as env_file:
        for raw_line in env_file:
            line = raw_line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_env_file(os.path.join(os.path.dirname(BASE_DIR), '.env'))
load_env_file(os.path.join(BASE_DIR, '.env'))


class Config:
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL')
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    UPLOAD_FOLDER = os.environ.get('UPLOAD_FOLDER') or \
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'uploads')
    PUBLIC_BASE_URL = os.environ.get('PUBLIC_BASE_URL')
    AUTH_SIGNING_KEY = os.environ.get('AUTH_SIGNING_KEY')
    ADMIN_PASSWORD_HASH = os.environ.get('ADMIN_PASSWORD_HASH')
    WECHAT_MINI_PROGRAM_APPID = os.environ.get('WECHAT_MINI_PROGRAM_APPID') or os.environ.get('WECHAT_APPID')
    WECHAT_MINI_PROGRAM_SECRET = os.environ.get('WECHAT_MINI_PROGRAM_SECRET') or os.environ.get('WECHAT_APP_SECRET')
    WECHAT_PAY_MCHID = os.environ.get('WECHAT_PAY_MCHID')
    WECHAT_PAY_API_V3_KEY = os.environ.get('WECHAT_PAY_API_V3_KEY')
    WECHAT_PAY_SERIAL_NO = os.environ.get('WECHAT_PAY_SERIAL_NO') or os.environ.get('WECHAT_PAY_CERT_SERIAL')
    WECHAT_PAY_PRIVATE_KEY_PATH = os.environ.get('WECHAT_PAY_PRIVATE_KEY_PATH')
    WECHAT_PAY_PRIVATE_KEY = os.environ.get('WECHAT_PAY_PRIVATE_KEY')
    WECHAT_PAY_PUBLIC_KEY_ID = os.environ.get('WECHAT_PAY_PUBLIC_KEY_ID')
    WECHAT_PAY_PUBLIC_KEY_PATH = os.environ.get('WECHAT_PAY_PUBLIC_KEY_PATH')
    WECHAT_PAY_PUBLIC_KEY = os.environ.get('WECHAT_PAY_PUBLIC_KEY')
    WECHAT_PAY_NOTIFY_URL = os.environ.get('WECHAT_PAY_NOTIFY_URL')
    TENCENT_MAP_KEY = os.environ.get('TENCENT_MAP_KEY')
    TENCENT_MAP_JS_KEY = os.environ.get('TENCENT_MAP_JS_KEY') or os.environ.get('TENCENT_MAP_WEB_KEY') or TENCENT_MAP_KEY
    TENCENT_MAP_SERVER_KEY = os.environ.get('TENCENT_MAP_SERVER_KEY') or TENCENT_MAP_KEY
    PUSHPLUS_TOKEN = os.environ.get('PUSHPLUS_TOKEN', '').strip()
    PUSHPLUS_ACTIVATED_AT = os.environ.get('PUSHPLUS_ACTIVATED_AT', '').strip()
    FEIE_USER = os.environ.get('FEIE_USER', '').strip()
    FEIE_UKEY = os.environ.get('FEIE_UKEY', '').strip()
    FEIE_PRINTER_SN = os.environ.get('FEIE_PRINTER_SN', '').strip()
    FEIE_ACTIVATED_AT = os.environ.get('FEIE_ACTIVATED_AT', '').strip()
    MAX_CONTENT_LENGTH = int(os.environ.get('MAX_UPLOAD_MB', '8')) * 1024 * 1024
