from decimal import Decimal, InvalidOperation


ZERO = Decimal('0.00')
MAX_AMOUNT = Decimal('99999999.99')
MAX_RADIUS = 50000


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


def parse_radius(value, label, *, allow_zero=False):
    if isinstance(value, bool):
        raise ValueError(f'{label}必须是整数米数')
    try:
        radius = int(value)
    except (ValueError, TypeError, OverflowError):
        raise ValueError(f'{label}必须是整数米数') from None
    if str(value).strip() != str(radius) or radius < (0 if allow_zero else 1) or radius > MAX_RADIUS:
        raise ValueError(f'{label}必须是{0 if allow_zero else 1}到{MAX_RADIUS}米的整数')
    return radius


def delivery_rule_values(data, zone=None):
    minimum = parse_amount(data.get('minimum_order_amount', getattr(zone, 'minimum_order_amount', ZERO)), '起送金额')
    fee = parse_amount(data.get('delivery_fee', getattr(zone, 'delivery_fee', ZERO)), '配送费')
    free_above = parse_amount(data.get('free_delivery_threshold', getattr(zone, 'free_delivery_threshold', None)),
                              '免配送费门槛', optional=True)
    radius = parse_radius(data.get('radius', getattr(zone, 'radius', 3000)), '配送半径')
    nearby_free_radius = parse_radius(data.get('nearby_free_radius', getattr(zone, 'nearby_free_radius', 0)),
                                      '近距离免费半径', allow_zero=True)
    if free_above is not None and free_above < minimum:
        raise ValueError('免配送费门槛不能低于起送金额')
    if nearby_free_radius > radius:
        raise ValueError('近距离免费半径不能超过配送半径')
    return minimum, fee, free_above, nearby_free_radius, radius


def delivery_rule_payload(zone):
    return {
        'minimum_order_amount': str(getattr(zone, 'minimum_order_amount', ZERO) or ZERO),
        'delivery_fee': str(zone.delivery_fee or ZERO),
        'free_delivery_threshold': str(zone.free_delivery_threshold) if getattr(zone, 'free_delivery_threshold', None) is not None else None,
        'nearby_free_radius': getattr(zone, 'nearby_free_radius', 0) or 0,
    }


def delivery_fee_for_order(zone, goods_total, distance=None):
    nearby_radius = getattr(zone, 'nearby_free_radius', 0) or 0
    if distance is not None and nearby_radius > 0 and distance <= nearby_radius:
        return ZERO
    threshold = getattr(zone, 'free_delivery_threshold', None)
    return ZERO if threshold is not None and goods_total >= threshold else (zone.delivery_fee or ZERO)
