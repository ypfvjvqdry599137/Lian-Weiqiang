"""Reconcile delivered local orders with WeChat's shipping records."""

import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import or_

from app import create_app
from extensions import db
from models import OrderMaster, WeChatShippingJob
from status_utils import has_refund_hold
from wechat_shipping import (ShippingApiError, get_shipping_order,
                             upload_same_city_shipping, validate_shipping_order)


LOG = logging.getLogger(__name__)
SHIPPED_STATUSES = (30, 40, 50)
TRANSIENT_CODES = {-1, 40001, 42001, 10060001, 10060012, 10060019}


def eligible(order):
    return bool(order and order.order_status in SHIPPED_STATUSES and order.paid_at
                and order.transaction_id and order.user and order.user.openid
                and order.items and not order.refund_status and not has_refund_hold(order))


def collect_jobs():
    # The platform may already have been updated manually. Every job queries it first.
    candidates = (OrderMaster.query.outerjoin(WeChatShippingJob, WeChatShippingJob.order_sn == OrderMaster.order_sn)
                  .filter(OrderMaster.order_status.in_(SHIPPED_STATUSES),
                          OrderMaster.paid_at.isnot(None), OrderMaster.transaction_id.isnot(None),
                          WeChatShippingJob.order_sn.is_(None))
                  .order_by(OrderMaster.paid_at, OrderMaster.order_sn).limit(100).all())
    for order in candidates:
        db.session.add(WeChatShippingJob(order_sn=order.order_sn))
    if candidates:
        db.session.commit()
    return len(candidates)


def process_one(now=None):
    now = now or datetime.utcnow()
    job = (WeChatShippingJob.query.filter(WeChatShippingJob.status.in_(('queued', 'retry')),
                                         or_(WeChatShippingJob.next_attempt_at.is_(None),
                                             WeChatShippingJob.next_attempt_at <= now))
           .order_by(WeChatShippingJob.created_at, WeChatShippingJob.order_sn).first())
    if job is None:
        return False
    order = job.order
    if not eligible(order):
        job.status = 'skipped'
        job.last_error = '订单已退款、取消或不再处于配送流程，未上报微信'
        db.session.commit()
        return True

    job.attempts += 1
    job.last_attempt_at = now
    job.next_attempt_at = now + timedelta(minutes=min(60, 2 ** min(job.attempts, 6)))
    job.status = 'retry'
    db.session.commit()  # After interruption, the next attempt checks WeChat before any upload.

    try:
        remote = get_shipping_order(order.transaction_id)
        validate_shipping_order(remote, order)
        state = remote.get('order_state')
        if state in (3, 4) or (state == 2 and (remote.get('shipping') or {}).get('finish_shipping') is not False):
            job.status = 'synced'
            job.synced_at = now
            job.last_error = None
        elif state == 2:
            job.status = 'failed'
            job.last_error = '微信记录为部分发货，请在微信平台核对，不自动重复上报'
        elif state == 5:
            job.status = 'skipped'
            job.last_error = '微信订单已退款，未上报发货'
        elif state == 1:
            db.session.refresh(order)
            db.session.expire(order, ['manual_refunds'])
            if not eligible(order):
                job.status = 'skipped'
                job.last_error = '订单状态已变化，未上报发货'
            else:
                upload_same_city_shipping(order)
                job.status = 'synced'
                job.synced_at = now
                job.last_error = None
        else:
            raise ShippingApiError(f'微信订单发货状态未知：{state}')
    except ShippingApiError as exc:
        job.last_error = str(exc)[:255]
        if (exc.code not in TRANSIENT_CODES and exc.code is not None) or job.attempts >= 8:
            job.status = 'failed'
        LOG.warning('WeChat shipping sync failed for %s (code %s): %s', job.order_sn, exc.code, exc)
    except Exception:
        job.last_error = '微信发货结果暂时无法确认，稍后先查询微信状态再重试'
        LOG.exception('WeChat shipping outcome unknown for %s', job.order_sn)
    db.session.commit()
    return True


def main():
    logging.basicConfig(level=logging.INFO)
    app = create_app()
    with app.app_context():
        if not (app.config.get('WECHAT_MINI_PROGRAM_APPID') and
                app.config.get('WECHAT_MINI_PROGRAM_SECRET')):
            LOG.warning('WeChat shipping worker idle: AppID or AppSecret missing')
            return
        while True:
            try:
                collect_jobs()
                did_work = process_one()
                db.session.remove()
                time.sleep(3 if did_work else 20)
            except Exception:
                db.session.rollback()
                db.session.remove()
                LOG.exception('WeChat shipping worker cycle failed')
                time.sleep(20)


if __name__ == '__main__':
    main()
