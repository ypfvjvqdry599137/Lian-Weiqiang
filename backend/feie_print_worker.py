"""One dedicated worker for paid-order receipts. Never auto-resend uncertain jobs."""

import logging
import time
from datetime import datetime, timedelta

from app import create_app
from extensions import db
from feie_printer import FeieRejected, activation_time, print_order, query_printed
from models import OrderMaster, OrderPrintJob
from status_utils import has_refund_hold


LOG = logging.getLogger(__name__)
ACTIVE_STATUSES = (20, 30, 40, 50)


def printable(order):
    return bool(order and order.paid_at and order.order_status in ACTIVE_STATUSES
                and not order.refund_status and not has_refund_hold(order))


def collect_jobs(cutoff, printer_sn):
    candidates = (OrderMaster.query.outerjoin(OrderPrintJob, OrderPrintJob.order_sn == OrderMaster.order_sn)
                  .filter(OrderMaster.paid_at >= cutoff,
                          OrderMaster.order_status.in_(ACTIVE_STATUSES),
                          OrderPrintJob.order_sn.is_(None))
                  .order_by(OrderMaster.paid_at, OrderMaster.order_sn).all())
    for order in candidates:
        if printable(order) and db.session.get(OrderPrintJob, order.order_sn) is None:
            db.session.add(OrderPrintJob(order_sn=order.order_sn, printer_sn=printer_sn))
    db.session.commit()


def recover_interrupted_jobs(now):
    interrupted = (OrderPrintJob.query.filter_by(status='sending')
                   .filter(OrderPrintJob.sent_at < now - timedelta(minutes=1)).all())
    for job in interrupted:
        job.status = 'uncertain'
        job.last_error = '进程在发送中中断；先核对机器及飞鹅打印记录，再决定是否重发'
    if interrupted:
        db.session.commit()


def dispatch_one(user, ukey, now=None):
    now = now or datetime.utcnow()
    job = (OrderPrintJob.query.filter_by(status='queued')
           .order_by(OrderPrintJob.created_at, OrderPrintJob.order_sn).first())
    if job is None:
        return False
    if not printable(job.order):
        job.status = 'skipped'
        job.last_error = '订单已取消或进入售后，未打印'
        db.session.commit()
        return True
    job.status = 'sending'
    job.attempts += 1
    job.sent_at = now
    job.last_error = None
    db.session.commit()  # Persist before the external call so a crash cannot silently resend.
    try:
        receipt_id = print_order(user, ukey, job.printer_sn, job.order)
    except FeieRejected as exc:
        job.status = 'failed'
        job.last_error = str(exc)[:255]
    except Exception:
        job.status = 'uncertain'
        job.last_error = '结果不明；先核对机器及飞鹅打印记录，再决定是否重发'
        LOG.exception('Feie print outcome unknown for %s', job.order_sn)
    else:
        job.status = 'accepted'
        job.feie_order_id = receipt_id
        job.next_check_at = now + timedelta(seconds=10)
        LOG.info('Feie accepted order %s, receipt %s', job.order_sn, receipt_id)
    db.session.commit()
    return True


def check_one(user, ukey, now=None):
    now = now or datetime.utcnow()
    job = (OrderPrintJob.query.filter_by(status='accepted')
           .filter(OrderPrintJob.next_check_at <= now)
           .order_by(OrderPrintJob.next_check_at).first())
    if job is None:
        return False
    try:
        if query_printed(user, ukey, job.feie_order_id):
            job.status = 'printed'
            job.printed_at = now
            job.last_error = None
        else:
            job.next_check_at = now + timedelta(seconds=30)
    except Exception:
        job.next_check_at = now + timedelta(minutes=2)
        LOG.exception('Feie print confirmation failed for %s', job.order_sn)
    db.session.commit()
    return True


def main():
    logging.basicConfig(level=logging.INFO)
    app = create_app()
    with app.app_context():
        user = app.config.get('FEIE_USER')
        ukey = app.config.get('FEIE_UKEY')
        printer_sn = app.config.get('FEIE_PRINTER_SN')
        cutoff = activation_time(app.config.get('FEIE_ACTIVATED_AT'))
        if not all((user, ukey, printer_sn, cutoff)):
            LOG.info('Feie worker idle: configure FEIE_USER, FEIE_UKEY, FEIE_PRINTER_SN and FEIE_ACTIVATED_AT')
            return
        while True:
            try:
                now = datetime.utcnow()
                recover_interrupted_jobs(now)
                collect_jobs(cutoff, printer_sn)
                dispatched = dispatch_one(user, ukey, now)
                checked = check_one(user, ukey, now)
                db.session.remove()
                time.sleep(2 if dispatched or checked else 5)
            except Exception:
                db.session.rollback()
                db.session.remove()
                LOG.exception('Feie worker cycle failed')
                time.sleep(10)


if __name__ == '__main__':
    main()
