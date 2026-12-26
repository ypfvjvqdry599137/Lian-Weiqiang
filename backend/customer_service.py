import re

from extensions import db


def get_settings():
    from models import CustomerServiceSettings

    return db.session.get(CustomerServiceSettings, 1)


def settings_payload(row):
    return {
        'phone': row.phone if row else '',
        'service_hours': row.service_hours if row else '',
        'wechat_enabled': bool(row.wechat_enabled) if row else False,
    }


def validate_settings(data):
    if not isinstance(data, dict):
        raise ValueError('请求内容无效')

    phone = data.get('phone')
    service_hours = data.get('service_hours')
    wechat_enabled = data.get('wechat_enabled')
    if not isinstance(phone, str) or len(phone) > 32:
        raise ValueError('客服电话格式无效')
    phone = phone.strip()
    if phone and (not re.fullmatch(r'[+0-9()（）\-\s]+', phone)
                  or not 7 <= sum(char.isdigit() for char in phone) <= 16):
        raise ValueError('请填写有效的客服电话')
    if not isinstance(service_hours, str) or len(service_hours) > 100:
        raise ValueError('服务时间最多 100 字')
    if not isinstance(wechat_enabled, bool):
        raise ValueError('请设置是否启用微信客服')

    return phone, service_hours.strip(), wechat_enabled
