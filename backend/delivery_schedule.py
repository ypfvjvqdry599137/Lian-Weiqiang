"""Daily order cutoff and the delivery promise shown to customers."""

from datetime import datetime, time, timedelta, timezone
import json
import re

from extensions import db


CHINA_TIMEZONE = timezone(timedelta(hours=8))
CLOCK_PATTERN = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')
SLOT_KEY_PATTERN = re.compile(r'^(\d{4}-\d{2}-\d{2})\|((?:[01]\d|2[0-3]):[0-5]\d)\|((?:[01]\d|2[0-3]):[0-5]\d)$')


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


def validate_slot_settings(data, schedule_values):
    enabled = data.get('slot_selection_enabled', False)
    if not isinstance(enabled, bool):
        raise ValueError('请明确设置是否允许选择配送时段')
    if not enabled:
        return {'slot_selection_enabled': False}
    try:
        lead = int(data.get('lead_minutes', 45))
        morning_capacity = int(data.get('morning_capacity', 0))
    except (TypeError, ValueError) as exc:
        raise ValueError('提前准备时间和接单量须为整数') from exc
    if not 0 <= lead <= 240 or not 0 <= morning_capacity <= 10000:
        raise ValueError('提前准备时间须为 0–240 分钟，接单量须为 0–10000')
    raw_slots = data.get('daytime_slots')
    if not isinstance(raw_slots, list) or not 1 <= len(raw_slots) <= 12:
        raise ValueError('请设置 1–12 个白天配送时段')
    slots = []
    last_end = schedule_values['morning_end']
    for raw in raw_slots:
        if not isinstance(raw, dict):
            raise ValueError('配送时段格式不正确')
        start, end, capacity = raw.get('start'), raw.get('end'), raw.get('capacity')
        if not isinstance(start, str) or not CLOCK_PATTERN.fullmatch(start) or not isinstance(end, str) or not CLOCK_PATTERN.fullmatch(end):
            raise ValueError('配送时段须使用 HH:MM 格式')
        if start < last_end or start >= end or end > schedule_values['cutoff_time']:
            raise ValueError('白天配送时段不能重叠，须在上午配送结束后、截单时间前结束')
        try:
            capacity = int(capacity)
        except (TypeError, ValueError) as exc:
            raise ValueError('时段接单量须为整数') from exc
        if not 0 <= capacity <= 10000:
            raise ValueError('时段接单量须为 0–10000，0 表示不限')
        slots.append({'start': start, 'end': end, 'capacity': capacity})
        last_end = end
    return {
        'slot_selection_enabled': True,
        'lead_minutes': lead,
        'morning_capacity': morning_capacity,
        'daytime_slots_json': json.dumps(slots, ensure_ascii=False),
    }


def daytime_slots(schedule):
    return json.loads(schedule.daytime_slots_json or '[]') if schedule else []


def slot_label(key):
    match = SLOT_KEY_PATTERN.fullmatch(key or '')
    if not match:
        return None
    return f'{match.group(1)} {match.group(2)}–{match.group(3)} 配送'


def delivery_options(schedule, at_utc=None, exclude_order_sn=None):
    """Available windows at payment time; a zero capacity means unlimited."""
    if not schedule or not schedule.is_enabled or not schedule.slot_selection_enabled:
        return []
    from models import OrderMaster
    from status_utils import has_refund_hold

    now_utc = at_utc or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        raise ValueError('配送时段计算需要带时区的时间')
    now = now_utc.astimezone(CHINA_TIMEZONE)
    cutoff = time.fromisoformat(schedule.cutoff_time)
    today = now.date()
    candidate_specs = []
    morning = {'start': schedule.morning_start, 'end': schedule.morning_end,
               'capacity': schedule.morning_capacity or 0}
    if now.time().replace(tzinfo=None) < cutoff:
        candidate_specs.extend((today, slot) for slot in [morning, *daytime_slots(schedule)])
    candidate_specs.append((today + timedelta(days=1), morning))

    choices = []
    earliest = now + timedelta(minutes=schedule.lead_minutes or 0)
    for day, slot in candidate_specs:
        start_at = datetime.combine(day, time.fromisoformat(slot['start']), CHINA_TIMEZONE)
        if start_at < earliest:
            continue
        key = f"{day.isoformat()}|{slot['start']}|{slot['end']}"
        capacity = slot['capacity']
        if capacity:
            occupied = 0
            for order in OrderMaster.query.filter_by(delivery_slot_key=key).all():
                if order.order_sn == exclude_order_sn or order.order_status == 60 or has_refund_hold(order):
                    continue
                if order.paid_at or (order.order_status == 10 and order.delivery_slot_reserved_until
                                     and order.delivery_slot_reserved_until > now_utc.replace(tzinfo=None)):
                    occupied += 1
            if occupied >= capacity:
                continue
        choices.append({'key': key, 'label': slot_label(key),
                        'is_scheduled_morning': slot['start'] == schedule.morning_start,
                        'requires_cutoff_notice': (now.time().replace(tzinfo=None) >= cutoff
                                                   and day > today),
                        'capacity': capacity})
    return choices


def schedule_payload(schedule):
    if not schedule:
        return {'enabled': False}
    return {
        'enabled': bool(schedule.is_enabled),
        'cutoff_time': schedule.cutoff_time,
        'morning_start': schedule.morning_start,
        'morning_end': schedule.morning_end,
        'slot_selection_enabled': bool(schedule.slot_selection_enabled),
        'lead_minutes': schedule.lead_minutes if schedule.lead_minutes is not None else 45,
        'morning_capacity': schedule.morning_capacity or 0,
        'daytime_slots': daytime_slots(schedule),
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


def delivery_preview(schedule, zone, at_utc=None, exclude_order_sn=None):
    payload = schedule_payload(schedule)
    if payload['enabled']:
        now = (at_utc or datetime.now(timezone.utc)).astimezone(CHINA_TIMEZONE)
        if payload['slot_selection_enabled']:
            options = delivery_options(schedule, at_utc, exclude_order_sn=exclude_order_sn)
            payload['options'] = options
            payload['promise'] = options[0]['label'] if options else None
            payload['is_scheduled_morning'] = bool(options and options[0]['is_scheduled_morning'])
            payload['requires_cutoff_notice'] = bool(options and options[0]['requires_cutoff_notice'])
            payload['payment_time_basis'] = True
            return payload
        local_time = now.time().replace(tzinfo=None)
        payload['promise'] = delivery_promise(schedule, zone, now)
        payload['is_scheduled_morning'] = (
            local_time < time.fromisoformat(schedule.morning_start)
            or local_time >= time.fromisoformat(schedule.cutoff_time)
        )
        payload['payment_time_basis'] = True
    return payload
