"""WeChat mini program order-shipping API (same-city delivery)."""

import json
import time
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from flask import current_app


SHANGHAI = timezone(timedelta(hours=8))
_token = None
_token_expires_at = 0


class ShippingApiError(RuntimeError):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def _post(url, body):
    request = Request(url, data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                      headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode('utf-8'))
    except HTTPError as exc:
        raise ShippingApiError(f'微信接口 HTTP {exc.code}') from exc
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        raise ShippingApiError('微信接口网络或响应异常') from exc
    if not isinstance(payload, dict):
        raise ShippingApiError('微信接口响应格式异常')
    code = payload.get('errcode', 0)
    if code != 0:
        raise ShippingApiError(str(payload.get('errmsg') or '微信接口拒绝请求')[:200], code)
    return payload


def access_token():
    global _token, _token_expires_at
    if _token and time.monotonic() < _token_expires_at:
        return _token
    appid = current_app.config.get('WECHAT_MINI_PROGRAM_APPID')
    secret = current_app.config.get('WECHAT_MINI_PROGRAM_SECRET')
    if not appid or not secret:
        raise ShippingApiError('未配置小程序 AppID 或 AppSecret')
    payload = _post('https://api.weixin.qq.com/cgi-bin/stable_token',
                    {'grant_type': 'client_credential', 'appid': appid,
                     'secret': secret, 'force_refresh': False})
    token = payload.get('access_token')
    if not token:
        raise ShippingApiError('微信未返回接口调用凭据')
    _token = token
    _token_expires_at = time.monotonic() + max(60, int(payload.get('expires_in', 300)) - 300)
    return _token


def _order_api(action, body):
    token = quote(access_token(), safe='')
    return _post(f'https://api.weixin.qq.com/wxa/sec/order/{action}?access_token={token}', body)


def get_shipping_order(transaction_id):
    order = _order_api('get_order', {'transaction_id': transaction_id}).get('order')
    if not isinstance(order, dict):
        raise ShippingApiError('微信未返回订单发货状态')
    return order


def item_description(order):
    description = '；'.join(f'{item.product_name}×{item.quantity}' for item in order.items)
    return description[:117] + '...' if len(description) > 120 else description


def upload_same_city_shipping(order, now=None):
    """Report an order already marked as out for local delivery."""
    now = now or datetime.now(timezone.utc)
    timestamp = now.astimezone(SHANGHAI).isoformat(timespec='milliseconds')
    return _order_api('upload_shipping_info', {
        'order_key': {'order_number_type': 2, 'transaction_id': order.transaction_id},
        'logistics_type': 2,
        'delivery_mode': 1,
        'shipping_list': [{'item_desc': item_description(order)}],
        'upload_time': timestamp,
        'payer': {'openid': order.user.openid},
    })


def validate_shipping_order(remote, order):
    if remote.get('transaction_id') != order.transaction_id:
        raise ShippingApiError('微信订单交易号不匹配', 'MISMATCH')
    if remote.get('openid') != order.user.openid:
        raise ShippingApiError('微信订单付款人不匹配', 'MISMATCH')
    if remote.get('merchant_trade_no') != order.order_sn:
        raise ShippingApiError('微信订单商户单号不匹配', 'MISMATCH')
    mchid = current_app.config.get('WECHAT_PAY_MCHID')
    if mchid and remote.get('merchant_id') != mchid:
        raise ShippingApiError('微信订单商户号不匹配', 'MISMATCH')
    amount_fen = int((Decimal(order.final_amount) * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    if remote.get('paid_amount') != amount_fen:
        raise ShippingApiError('微信订单支付金额不匹配', 'MISMATCH')
