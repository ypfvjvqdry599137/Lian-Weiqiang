"""Supplier ingredient specials used only for future supply-order price snapshots."""

from datetime import datetime, timezone
from decimal import Decimal


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def special_remaining(ingredient):
    limit = ingredient.special_quantity_limit
    return None if limit is None else max(Decimal('0'), limit - (ingredient.special_used_quantity or 0))


def special_is_active(ingredient, supplier_id=None, at_utc=None):
    now = at_utc or utc_now()
    remaining = special_remaining(ingredient)
    return bool(
        ingredient.is_active and ingredient.special_price is not None
        and ingredient.price is not None and ingredient.special_price < ingredient.price
        and ingredient.special_supplier_id == (supplier_id or ingredient.supplier_id)
        and ingredient.special_start_at is not None and ingredient.special_start_at <= now
        and (ingredient.special_end_at is None or now < ingredient.special_end_at)
        and (remaining is None or remaining > 0)
    )


def special_payload(ingredient, at_utc=None):
    remaining = special_remaining(ingredient)
    return {
        'special_price': str(ingredient.special_price) if ingredient.special_price is not None else None,
        'special_supplier_id': ingredient.special_supplier_id,
        'special_start_at': ingredient.special_start_at.isoformat() + 'Z' if ingredient.special_start_at else None,
        'special_end_at': ingredient.special_end_at.isoformat() + 'Z' if ingredient.special_end_at else None,
        'special_quantity_limit': str(ingredient.special_quantity_limit) if ingredient.special_quantity_limit is not None else None,
        'special_used_quantity': str(ingredient.special_used_quantity or 0),
        'special_remaining': str(remaining) if remaining is not None else None,
        'special_active': special_is_active(ingredient, at_utc=at_utc),
    }
