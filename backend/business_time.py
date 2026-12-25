"""Presentation helpers for timestamps stored as UTC in the database."""

from datetime import timedelta, timezone


BUSINESS_TZ = timezone(timedelta(hours=8))


def format_business_time(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(BUSINESS_TZ).strftime('%Y-%m-%d %H:%M:%S')
