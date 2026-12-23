"""Feie cloud receipt API and the customer order receipt formatter."""

import hashlib
import html
import json
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import urlencode
from urllib.request import Request, urlopen


API_ROOT = 'https://api.de.feieyun.com/Api/Open/'
SHANGHAI = timezone(timedelta(hours=8))


class FeieRejected(Exception):
    """Feie explicitly rejected a request; it is safe to offer a retry."""


class FeieUnknown(Exception):
    """The request outcome is unknown; do not automatically resend a receipt."""


def activation_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError('timezone required')
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    except ValueError as exc:
        raise ValueError('FEIE_ACTIVATED_AT must be an ISO 8601 timestamp with timezone') from exc


def call_feie(user, ukey, operation, **params):
    stime = str(int(time.time()))
    signature = hashlib.sha1(f'{user}{ukey}{stime}'.encode('utf-8')).hexdigest()
    fields = {'user': user, 'stime': stime, 'sig': signature,
              'apiname': f'Open_{operation}', **params}
    request = Request(API_ROOT + operation,
                      data=urlencode(fields).encode('utf-8'),
                      headers={'Content-Type': 'application/x-www-form-urlencoded'},
                      method='POST')
    try:
        with urlopen(request, timeout=10) as response:
            result = json.loads(response.read().decode('utf-8'))
    except Exception as exc:
        raise FeieUnknown('飞鹅请求超时或响应无法确认；请核对打印记录') from exc
    if not isinstance(result, dict) or 'ret' not in result:
        raise FeieUnknown('飞鹅返回内容无法确认；请核对打印记录')
    if result['ret'] != 0:
        raise FeieRejected(f"飞鹅拒绝：{str(result.get('msg') or result['ret'])[:180]}")
    return result.get('data')


def print_order(user, ukey, printer_sn, order):
    content = render_receipt(order)
    receipt_id = call_feie(user, ukey, 'printMsg', sn=printer_sn, content=content, times=1)
    if not isinstance(receipt_id, str) or not receipt_id:
        raise FeieUnknown('飞鹅已响应但未返回打印任务号；请核对打印记录')
    return receipt_id


def query_printed(user, ukey, receipt_id):
    result = call_feie(user, ukey, 'queryOrderState', orderid=receipt_id)
    if not isinstance(result, bool):
        raise FeieUnknown('飞鹅打印状态返回异常')
    return result


def safe(value, limit=120):
    text = str(value if value is not None else '').replace('\r', ' ').replace('\n', ' ')
    return html.escape(text[:limit], quote=False)


def render_receipt(order):
    paid_at = order.paid_at.replace(tzinfo=timezone.utc).astimezone(SHANGHAI) if order.paid_at else None
    lines = [
        '<CB>鲜配居</CB>',
        '<C>配送订单</C>',
        '------------------------------',
        f'订单号：{safe(order.order_sn, 32)}',
        f'付款时间：{paid_at:%Y-%m-%d %H:%M}' if paid_at else '付款时间：待确认',
        f'配送安排：{safe(order.delivery_promise, 100)}' if order.delivery_promise else '',
        '------------------------------',
    ]
    for item in order.items:
        lines.append(f'{safe(item.product_name, 80)}  x{item.quantity} {safe(item.unit, 16)}')
        lines.append(f'单价 ¥{item.price}')
        if item.processing_option:
            lines.append(f'加工：{safe(item.processing_option, 80)}')
    lines.extend([
        '------------------------------',
        f'商品金额：¥{order.total_amount}',
        f'配送费：¥{order.delivery_fee}',
        f'<B>实付：¥{order.final_amount}</B>',
        '------------------------------',
        f'收货人：{safe(order.receiver_name, 50)}',
        f'电话：{safe(order.receiver_phone, 20)}',
        f'地址：{safe(order.receiver_address, 500)}',
        f'备注：{safe(order.remark, 300)}' if order.remark else '',
        '',
    ])
    content = '<BR>'.join(line for line in lines if line or line == '')
    if len(content.encode('utf-8')) > 5000:
        raise FeieRejected('小票内容超过飞鹅 5000 字节上限，请在后台查看订单')
    return content
