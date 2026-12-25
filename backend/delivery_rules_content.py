"""Editable introduction for the customer delivery and shipping rules page."""

from extensions import db
from models import DeliveryRulesContent


DEFAULT_INTRO = '配送范围和运费按收货地址所属区域计算，实际费用以提交订单页为准。'


def get_delivery_rules_intro():
    row = db.session.get(DeliveryRulesContent, 1)
    return row.intro if row else DEFAULT_INTRO
