"""Persistent automatic-print switch and its effective order cutoff."""

from datetime import datetime, timezone

from flask import current_app

from extensions import db
from feie_printer import activation_time
from models import OrderPrintJob, PrintSettings


def print_state():
    config = current_app.config
    configured = all(config.get(key) for key in ('FEIE_USER', 'FEIE_UKEY', 'FEIE_PRINTER_SN'))
    initial_cutoff = activation_time(config.get('FEIE_ACTIVATED_AT'))
    settings = db.session.get(PrintSettings, 1)
    enabled = (settings.is_enabled if settings else bool(initial_cutoff)) and bool(configured)
    cutoff = max(filter(None, (initial_cutoff, settings.enabled_at if settings else None)), default=None)
    return enabled and cutoff is not None, cutoff, bool(configured)


def set_print_enabled(enabled, now=None):
    """Turning back on starts with newly paid orders; unsent jobs are not backfilled."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    settings = db.session.get(PrintSettings, 1)
    if enabled and not print_state()[2]:
        raise ValueError('飞鹅账号、UKEY 或设备编号未配置，无法开启自动打印')
    was_enabled = print_state()[0]
    if settings is None:
        settings = PrintSettings(id=1)
        db.session.add(settings)
    if enabled and not was_enabled:
        settings.enabled_at = now
    settings.is_enabled = enabled
    if not enabled:
        for job in OrderPrintJob.query.filter_by(status='queued').all():
            job.status = 'skipped'
            job.last_error = '自动打印已关闭，未发送小票'
    db.session.commit()
    return print_state()
