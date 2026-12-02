from decimal import Decimal, InvalidOperation


ZERO = Decimal('0.00')
MAX_AMOUNT = Decimal('99999999.99')


def parse_amount(value, label, *, optional=False):
    if optional and value in (None, ''):
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f'{label}必须是非负金额，最多两位小数') from None
    if not amount.is_finite() or amount < 0 or amount > MAX_AMOUNT or amount.as_tuple().exponent < -2:
        raise ValueError(f'{label}必须是非负金额，最多两位小数')
    if optional and amount == 0:
        raise ValueError(f'{label}须大于0；不设置请留空')
    return amount


def delivery_rule_values(data, zone=None):
    minimum = parse_amount(data.get('minimum_order_amount', getattr(zone, 'minimum_order_amount', ZERO)), '起送金额')
    fee = parse_amount(data.get('delivery_fee', getattr(zone, 'delivery_fee', ZERO)), '配送费')
    free_above = parse_amount(data.get('free_delivery_threshold', getattr(zone, 'free_delivery_threshold', None)),
                              '免配送费门槛', optional=True)
    if free_above is not None and free_above < minimum:
        raise ValueError('免配送费门槛不能低于起送金额')
    return minimum, fee, free_above


def delivery_rule_payload(zone):
    return {
        'minimum_order_amount': str(getattr(zone, 'minimum_order_amount', ZERO) or ZERO),
        'delivery_fee': str(zone.delivery_fee or ZERO),
        'free_delivery_threshold': str(zone.free_delivery_threshold) if getattr(zone, 'free_delivery_threshold', None) is not None else None,
    }


def delivery_fee_for_order(zone, goods_total):
    threshold = getattr(zone, 'free_delivery_threshold', None)
    return ZERO if threshold is not None and goods_total >= threshold else (zone.delivery_fee or ZERO)
