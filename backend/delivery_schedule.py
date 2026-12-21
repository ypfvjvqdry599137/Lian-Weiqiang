"""Daily order cutoff and the delivery promise shown to customers."""

from datetime import datetime, time, timedelta, timezone
import re

from extensions import db


CHINA_TIMEZONE = timezone(timedelta(hours=8))
CLOCK_PATTERN = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')


def validate_schedule(data):
    values = {}
    for key in ('cutoff_time', 'morning_start', 'morning_end'):
        value = data.get(key)
        if not isinstance(value, str) or not CLOCK_PATTERN.fullmatch(value):
            raise ValueError(f'{key} 必须是 HH:MM 格式')
        values[key] = value
    if not time.fromisoformat(values['morning_start']) < time.fromisoformat(values['morning_end']):
        raise ValueError('配送结束时间必须晚于开始时间')
    if time.fromisoformat(values['morning_end']) > time(12, 0):
        raise ValueError('次日上午配送时段不能晚于 12:00')
    if time.fromisoformat(values['cutoff_time']) <= time.fromisoformat(values['morning_end']):
        raise ValueError('截单时间必须晚于上午配送结束时间')
    return values


def current_schedule():
    from models import DeliverySchedule
    return db.session.get(DeliverySchedule, 1)


def schedule_payload(schedule):
    if not schedule:
        return {'enabled': False}
    return {
        'enabled': bool(schedule.is_enabled),
        'cutoff_time': schedule.cutoff_time,
        'morning_start': schedule.morning_start,
        'morning_end': schedule.morning_end,
        'timezone': 'Asia/Shanghai',
    }


def delivery_promise(schedule, zone, at_utc=None):
    """Return a promise using the payment time. UTC inputs are timezone aware."""
    if not schedule or not schedule.is_enabled:
        return None
    now = (at_utc or datetime.now(timezone.utc)).astimezone(CHINA_TIMEZONE)
    cutoff = time.fromisoformat(schedule.cutoff_time)
    morning_start = time.fromisoformat(schedule.morning_start)
    if now.time().replace(tzinfo=None) < morning_start:
        return f'{now:%Y-%m-%d} {schedule.morning_start}–{schedule.morning_end} 配送'
    if now.time().replace(tzinfo=None) >= cutoff:
        day = now.date() + timedelta(days=1)
        return f'{day:%Y-%m-%d} {schedule.morning_start}–{schedule.morning_end} 配送'
    return f'预计付款后{(zone.delivery_time if zone else None) or "30分钟"}送达'


def delivery_preview(schedule, zone, at_utc=None):
    payload = schedule_payload(schedule)
    if payload['enabled']:
        now = (at_utc or datetime.now(timezone.utc)).astimezone(CHINA_TIMEZONE)
        local_time = now.time().replace(tzinfo=None)
        payload['promise'] = delivery_promise(schedule, zone, now)
        payload['is_scheduled_morning'] = (
            local_time < time.fromisoformat(schedule.morning_start)
            or local_time >= time.fromisoformat(schedule.cutoff_time)
        )
        payload['payment_time_basis'] = True
    return payload
