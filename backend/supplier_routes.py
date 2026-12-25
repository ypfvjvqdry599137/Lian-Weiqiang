from flask import Blueprint, request, jsonify
from hmac import compare_digest
from werkzeug.security import check_password_hash, generate_password_hash
from auth import STAFF_TOKEN_AGE, issue_token, read_token, token_binding
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone, timedelta
from extensions import db
from business_time import format_business_time
from status_utils import (
    display_order_status,
    get_order_status_text,
    get_supplier_order_status_text,
    has_refund_hold,
    supplier_order_block_reason,
    supplier_order_matches_filter,
    sync_order_status_after_supplier_update,
)

supplier_bp = Blueprint('supplier', __name__, url_prefix='/supplier')
BUSINESS_TZ = timezone(timedelta(hours=8))


@supplier_bp.before_request
def authenticate_supplier():
    if request.method == 'OPTIONS' or request.endpoint == 'supplier.supplier_login':
        return None

    from models import Supplier
    payload = read_token('supplier', STAFF_TOKEN_AGE)
    if not payload:
        return jsonify({'message': '请先登录供应商后台'}), 401
    supplier = db.session.get(Supplier, payload['sub'])
    if not supplier or not supplier.is_active or supplier.is_deleted or payload['bind'] != token_binding(supplier.password):
        return jsonify({'message': '登录已失效，请重新登录'}), 401
    if request.args.get('supplier_id') != str(supplier.id):
        return jsonify({'message': '无权访问其他供应商数据'}), 403
    return None


def get_supplier_order_item_total(item):
    if item.total_price is not None:
        return item.total_price

    unit_price = item.unit_price
    if unit_price is None and item.ingredient:
        unit_price = item.ingredient.price
    if unit_price is None:
        return Decimal('0')
    return item.quantity * unit_price


def get_supplier_order_supplier_name(order):
    if getattr(order, 'supplier_name_snapshot', None):
        return order.supplier_name_snapshot
    if order.supplier:
        return order.supplier.name
    return '已删除供应商'

def get_supplier_order_total(order):
    if order.status == 40:
        return Decimal('0')
    return sum((get_supplier_order_item_total(item) for item in order.items), Decimal('0'))


def is_today(value):
    if not value:
        return False
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(BUSINESS_TZ).date() == datetime.now(BUSINESS_TZ).date()


def to_business_datetime(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(BUSINESS_TZ)


def get_month_range(month_value):
    now = datetime.now(BUSINESS_TZ)

    if month_value:
        try:
            year, month = [int(part) for part in month_value.split('-', 1)]
            start_local = datetime(year, month, 1, tzinfo=BUSINESS_TZ)
        except (ValueError, TypeError):
            return None
    else:
        start_local = datetime(now.year, now.month, 1, tzinfo=BUSINESS_TZ)

    if start_local.month == 12:
        end_local = datetime(start_local.year + 1, 1, 1, tzinfo=BUSINESS_TZ)
    else:
        end_local = datetime(start_local.year, start_local.month + 1, 1, tzinfo=BUSINESS_TZ)

    return start_local, end_local, start_local.strftime('%Y-%m')

# ==================== 供应商登录和信息获取 ====================

@supplier_bp.route('/login', methods=['POST'])
def supplier_login():
    from models import Supplier # Lazy import
    data = request.get_json()
    if not data:
        return jsonify({'message': '无效请求'}), 400
    
    username = data.get('username')
    password = data.get('password')
    
    if not all([username, password]):
        return jsonify({'message': '请输入账号和密码'}), 400
    
    supplier = Supplier.query.filter_by(username=username, is_deleted=False).first()
    if not supplier:
        return jsonify({'message': '账号或密码错误'}), 401
    stored = supplier.password or ''
    hashed = stored.startswith(('scrypt:', 'pbkdf2:'))
    valid = check_password_hash(stored, password) if hashed else compare_digest(stored, password)
    if not valid:
        return jsonify({'message': '账号或密码错误'}), 401
    
    if not supplier.is_active or supplier.is_deleted:
        return jsonify({'message': '供应商账号已被禁用'}), 403

    if not hashed:
        supplier.password = generate_password_hash(password, method='pbkdf2:sha256:600000')
        db.session.commit()
    
    return jsonify({
        'message': '登录成功',
        'supplier_id': supplier.id,
        'supplier_name': supplier.name,
        'token': issue_token('supplier', supplier.id, supplier.password)
    }), 200

@supplier_bp.route('/profile', methods=['GET'])
def get_supplier_profile():
    from models import Supplier # Lazy import
    supplier_id = request.args.get('supplier_id') # 从请求参数获取供应商ID，实际应用中应从token获取
    if not supplier_id:
        return jsonify({'message': '未授权'}), 401
    
    supplier = Supplier.query.get(supplier_id)
    if not supplier:
        return jsonify({'message': '供应商不存在'}), 404
        
    return jsonify({
        'id': supplier.id,
        'name': supplier.name,
        'contact_person': supplier.contact_person,
        'phone': supplier.phone,
        'username': supplier.username,
        'is_active': supplier.is_active,
        'created_at': supplier.created_at.strftime('%Y-%m-%d %H:%M:%S')
    }), 200

# ==================== 备货单管理 ====================

@supplier_bp.route('/order-alerts', methods=['GET'])
def get_supplier_order_alerts():
    from models import OrderMaster, SupplierOrder
    from sqlalchemy.orm import joinedload, selectinload

    supplier_id = request.args.get('supplier_id')
    orders = SupplierOrder.query.filter_by(supplier_id=supplier_id, status=10).options(
        joinedload(SupplierOrder.order).selectinload(OrderMaster.manual_refunds)
    ).order_by(SupplierOrder.id.desc()).all()
    pending_ids = [order.id for order in orders if supplier_order_block_reason(order.order) is None]
    return jsonify({'pending_count': len(pending_ids), 'pending_ids': pending_ids})


@supplier_bp.route('/orders', methods=['GET'])
def get_supplier_orders():
    from models import SupplierOrder # Lazy import
    supplier_id = request.args.get('supplier_id')
    status_filter = request.args.get('status')

    if not supplier_id:
        return jsonify({'message': '未授权'}), 401

    query = SupplierOrder.query.filter_by(supplier_id=supplier_id)
    orders = [so for so in query.order_by(SupplierOrder.created_at.desc()).all()
              if supplier_order_matches_filter(so, status_filter)]
    summary_orders = SupplierOrder.query.filter_by(supplier_id=supplier_id).all()
    today_orders = [so for so in summary_orders if so.status != 40 and not supplier_order_block_reason(so.order) and is_today(so.created_at)]
    output = []
    for so in orders:
        block_reason = supplier_order_block_reason(so.order)
        status_text = block_reason or get_supplier_order_status_text(so.status)

        
        items_output = []
        if so.items:
            for item in so.items:
                unit_price = item.unit_price if item.unit_price is not None else (item.ingredient.price if item.ingredient else None)
                total_price = get_supplier_order_item_total(item)
                items_output.append({
                    'id': item.id,
                    'ingredient_id': item.ingredient_id,
                    'ingredient_name': item.ingredient_name,
                    'quantity': str(item.quantity),
                    'unit': item.unit,
                    'unit_price': str(unit_price) if unit_price is not None else None,
                    'total_price': str(total_price),
                    'is_special': bool(item.is_special)
                })
        
        output.append({
            'id': so.id,
            'order_sn': so.order_sn,
            'supplier_id': so.supplier_id,
            'supplier_name': get_supplier_order_supplier_name(so),
            'zone_id': so.order.zone_id if so.order else None,
            'zone_name': so.order.zone.zone_name if (so.order and so.order.zone) else None,
            'station_id': so.order.zone.station.id if (so.order and so.order.zone and so.order.zone.station) else None,
            'station_name': so.order.zone.station.station_name if (so.order and so.order.zone and so.order.zone.station) else None,
            'status': so.status,
            'status_text': status_text,
            'fulfillment_notice': block_reason,
            'can_prepare': not block_reason and so.status in (10, 20),
            'notes': so.notes,
            'items': items_output,
            'total_cost': str(get_supplier_order_total(so)),
            'created_at': format_business_time(so.created_at),
            'updated_at': format_business_time(so.updated_at)
        })

    summary = {
        'today_total_cost': str(sum((get_supplier_order_total(so) for so in today_orders), Decimal('0'))),
        'filtered_total_cost': str(sum((get_supplier_order_total(so) for so in orders), Decimal('0'))),
        'today_order_count': len(today_orders)
    }
    return jsonify({"supplier_orders": output, "summary": summary}), 200

@supplier_bp.route('/orders/<int:order_id>/detail', methods=['GET'])
def get_supplier_order_detail(order_id):
    from models import SupplierOrder

    supplier_id = request.args.get('supplier_id')
    supplier_order = SupplierOrder.query.filter_by(id=order_id, supplier_id=supplier_id).first_or_404()
    order = supplier_order.order
    if order is None:
        return jsonify({'message': '关联订单不存在'}), 404

    block_reason = supplier_order_block_reason(order)
    return jsonify({
        'supplier_order_id': supplier_order.id,
        'order_sn': order.order_sn,
        'order_status_text': get_order_status_text(display_order_status(order)),
        'supplier_status_text': block_reason or get_supplier_order_status_text(supplier_order.status),
        'fulfillment_notice': block_reason,
        'created_at': order.created_at.isoformat() + 'Z' if order.created_at else None,
        'delivery_promise': order.delivery_promise,
        'receiver_name': order.receiver_name,
        'receiver_phone': order.receiver_phone,
        'receiver_address': order.receiver_address,
        'remark': order.remark,
        'products': [{
            'name': item.product_name,
            'quantity': item.quantity,
            'unit': item.unit,
            'processing_option': item.processing_option,
            'is_preorder': item.is_preorder,
        } for item in sorted(order.items, key=lambda item: item.id)],
    }), 200

@supplier_bp.route('/orders/<int:order_id>/status', methods=['PUT'])
def update_supplier_order_status(order_id):
    from models import OrderMaster, SupplierOrder # Lazy import
    supplier_id = request.args.get('supplier_id')

    if not supplier_id:
        return jsonify({'message': '未授权'}), 401

    so = SupplierOrder.query.filter_by(id=order_id, supplier_id=supplier_id).first_or_404()
    order = OrderMaster.query.filter_by(order_sn=so.order_sn).populate_existing().with_for_update().first_or_404()
    if supplier_order_block_reason(order):
        return jsonify({'message': '订单未付款或正在售后处理，不能推进备货'}), 409
    data = request.get_json()
    
    try:
        new_status = int(data.get('status'))
    except (TypeError, ValueError):
        new_status = None
    # 供应商只能更新为 备货中 或 已完成
    if new_status not in [20, 30]:
        return jsonify({'message': '无效的备货单状态，供应商只能更新为备货中或已完成'}), 400
    
    # 状态流转检查
    if so.status == 10 and new_status == 30: # 待备货可以直接到已完成
        pass
    elif so.status == 10 and new_status == 20: # 待备货到备货中
        pass
    elif so.status == 20 and new_status == 30: # 备货中到已完成
        pass
    else:
        return jsonify({'message': f'备货单当前状态 {so.status} 无法更新为 {new_status}'}), 400

    so.status = new_status
    order, order_status_updated = sync_order_status_after_supplier_update(so.order_sn)
    db.session.commit()

    status_text = get_supplier_order_status_text(new_status)
    message = f'备货单已更新为{status_text}'
    if order_status_updated:
        message += '，关联订单已进入待配送'

    return jsonify({
        "message": message,
        "id": order_id,
        "new_status": new_status,
        "status_text": status_text,
        "order_sn": so.order_sn,
        "order_status": order.order_status if order else None,
        "order_status_text": get_order_status_text(order.order_status) if order else None,
        "order_status_updated": order_status_updated
    }), 200


@supplier_bp.route('/settlement', methods=['GET'])
def get_supplier_settlement():
    from models import Supplier, SupplierOrder # Lazy import

    supplier_id = request.args.get('supplier_id')
    month_value = request.args.get('month')

    if not supplier_id or not supplier_id.isdigit():
        return jsonify({'message': '未授权'}), 401

    supplier_id = int(supplier_id)
    supplier = Supplier.query.get(supplier_id)
    if not supplier:
        return jsonify({'message': '供应商不存在'}), 404

    month_range = get_month_range(month_value)
    if month_range is None:
        return jsonify({'message': '月份格式错误，请使用 YYYY-MM'}), 400

    start_local, end_local, normalized_month = month_range
    start_utc = start_local.astimezone(timezone.utc).replace(tzinfo=None)
    end_utc = end_local.astimezone(timezone.utc).replace(tzinfo=None)

    orders = SupplierOrder.query.filter(
        SupplierOrder.supplier_id == supplier_id,
        SupplierOrder.created_at >= start_utc,
        SupplierOrder.created_at < end_utc
    ).order_by(SupplierOrder.created_at.desc()).all()

    summary = {
        'month': normalized_month,
        'supplier_name': supplier.name,
        'order_count': len(orders),
        'completed_count': 0,
        'pending_count': 0,
        'canceled_count': 0,
        'on_hold_count': 0,
        'unpaid_count': 0,
        'refunded_count': 0,
        'total_cost': Decimal('0'),
        'payable_total': Decimal('0'),
        'pending_total': Decimal('0'),
        'canceled_total': Decimal('0')
    }
    daily_totals = {}
    orders_output = []

    for order in orders:
        order_total = get_supplier_order_total(order)
        block_reason = supplier_order_block_reason(order.order)
        created_at = to_business_datetime(order.created_at)
        day_key = created_at.strftime('%Y-%m-%d')
        daily = daily_totals.setdefault(day_key, {
            'date': day_key,
            'order_count': 0,
            'completed_count': 0,
            'pending_count': 0,
            'total_cost': Decimal('0'),
            'payable_total': Decimal('0'),
            'pending_total': Decimal('0')
        })

        daily['order_count'] += 1
        if block_reason and order.status in (10, 20, 30):
            if block_reason.startswith('已退款'):
                summary['refunded_count'] += 1
            elif block_reason.startswith('待付款'):
                summary['unpaid_count'] += 1
            else:
                summary['on_hold_count'] += 1
        elif order.status == 30:
            summary['completed_count'] += 1
            summary['payable_total'] += order_total
            summary['total_cost'] += order_total
            daily['completed_count'] += 1
            daily['payable_total'] += order_total
            daily['total_cost'] += order_total
        elif order.status in [10, 20]:
            summary['pending_count'] += 1
            summary['pending_total'] += order_total
            summary['total_cost'] += order_total
            daily['pending_count'] += 1
            daily['pending_total'] += order_total
            daily['total_cost'] += order_total
        elif order.status == 40:
            summary['canceled_count'] += 1

        items_output = []
        for item in order.items:
            unit_price = item.unit_price if item.unit_price is not None else (item.ingredient.price if item.ingredient else None)
            item_total = get_supplier_order_item_total(item)
            items_output.append({
                'ingredient_name': item.ingredient_name,
                'quantity': str(item.quantity),
                'unit': item.unit,
                'unit_price': str(unit_price) if unit_price is not None else None,
                'total_price': str(item_total),
                'is_special': bool(item.is_special)
            })

        status_text = block_reason or get_supplier_order_status_text(order.status)


        orders_output.append({
            'id': order.id,
            'order_sn': order.order_sn,
            'zone_id': order.order.zone_id if order.order else None,
            'zone_name': order.order.zone.zone_name if (order.order and order.order.zone) else None,
            'station_id': order.order.zone.station.id if (order.order and order.order.zone and order.order.zone.station) else None,
            'station_name': order.order.zone.station.station_name if (order.order and order.order.zone and order.order.zone.station) else None,
            'status': order.status,
            'status_text': status_text,
            'total_cost': str(order_total),
            'fulfillment_notice': block_reason,
            'items': items_output,
            'created_at': created_at.strftime('%Y-%m-%d %H:%M:%S')
        })

    summary_output = {
        key: (str(value) if isinstance(value, Decimal) else value)
        for key, value in summary.items()
    }

    daily_output = []
    for day_key in sorted(daily_totals.keys(), reverse=True):
        item = daily_totals[day_key]
        daily_output.append({
            key: (str(value) if isinstance(value, Decimal) else value)
            for key, value in item.items()
        })

    return jsonify({
        'month': normalized_month,
        'summary': summary_output,
        'daily_totals': daily_output,
        'supplier_orders': orders_output
    }), 200

# ==================== 原料管理 (供应商视角) ====================
# 供应商只能管理自己提供的原料

def parse_optional_price(value):
    if value is None or value == '':
        return None
    price = Decimal(str(value))
    if price < 0:
        raise ValueError('negative price')
    return price


def get_pending_price_request(ingredient_id, supplier_id):
    from models import IngredientPriceChangeRequest
    return IngredientPriceChangeRequest.query.filter_by(
        ingredient_id=ingredient_id,
        supplier_id=supplier_id,
        status=10
    ).order_by(IngredientPriceChangeRequest.created_at.desc()).first()


def serialize_pending_price_request(request_item):
    if not request_item:
        return None
    return {
        'id': request_item.id,
        'old_price': str(request_item.old_price) if request_item.old_price is not None else None,
        'requested_price': str(request_item.requested_price) if request_item.requested_price is not None else None,
        'status': request_item.status,
        'status_text': '待审核',
        'created_at': request_item.created_at.strftime('%Y-%m-%d %H:%M:%S') if request_item.created_at else None
    }


def serialize_supplier_ingredient(ing):
    from supply_specials import special_payload

    pending_request = get_pending_price_request(ing.id, ing.supplier_id)
    return {
        'id': ing.id,
        'name': ing.name,
        'unit': ing.unit,
        'category_id': ing.category_id,
        'category_name': ing.category.name if ing.category else None,
        'supplier_id': ing.supplier_id,
        'supplier_name': ing.supplier.name if ing.supplier else None,
        'zone_id': ing.zone_id,
        'zone_name': ing.zone.zone_name if ing.zone else None,
        'price': str(ing.price) if ing.price is not None else None,
        'stock': ing.stock,
        'is_active': ing.is_active,
        'pending_price_request': serialize_pending_price_request(pending_request),
        'created_at': ing.created_at.strftime('%Y-%m-%d %H:%M:%S') if ing.created_at else None,
        **special_payload(ing)
    }


@supplier_bp.route('/ingredients', methods=['GET'])
def get_supplier_ingredients():
    from models import Ingredient # Lazy import
    supplier_id = request.args.get('supplier_id')
    is_active = request.args.get('is_active')
    
    if not supplier_id or not supplier_id.isdigit():
        return jsonify({'message': '未授权'}), 401

    supplier_id = int(supplier_id)
    query = Ingredient.query.filter_by(supplier_id=supplier_id)
    if is_active is not None:
        query = query.filter_by(is_active=is_active.lower() == 'true')
    
    ingredients = query.order_by(Ingredient.created_at.desc()).all()
    return jsonify({"ingredients": [serialize_supplier_ingredient(ing) for ing in ingredients]}), 200

@supplier_bp.route('/ingredients/<int:ingredient_id>', methods=['GET'])
def get_supplier_ingredient(ingredient_id):
    from models import Ingredient # Lazy import
    supplier_id = request.args.get('supplier_id')
    if not supplier_id or not supplier_id.isdigit():
        return jsonify({'message': '未授权'}), 401

    supplier_id = int(supplier_id)
    ing = Ingredient.query.filter_by(id=ingredient_id, supplier_id=supplier_id).first_or_404()
    return jsonify(serialize_supplier_ingredient(ing)), 200

@supplier_bp.route('/ingredients/<int:ingredient_id>', methods=['PUT'])
def update_supplier_ingredient(ingredient_id):
    from models import Ingredient, IngredientPriceChangeRequest # Lazy import
    supplier_id = request.args.get('supplier_id')
    if not supplier_id or not supplier_id.isdigit():
        return jsonify({'message': '未授权'}), 401

    supplier_id = int(supplier_id)
    ing = Ingredient.query.filter_by(id=ingredient_id, supplier_id=supplier_id).first_or_404()
    data = request.get_json() or {}
    messages = []

    if 'stock' in data:
        try:
            stock = int(data.get('stock') or 0)
        except (ValueError, TypeError):
            return jsonify({'message': '库存格式不正确'}), 400
        if stock < 0:
            return jsonify({'message': '库存不能小于0'}), 400
        ing.stock = stock
        messages.append('库存已更新')

    if 'price' in data:
        try:
            requested_price = parse_optional_price(data.get('price'))
        except (InvalidOperation, ValueError, TypeError):
            return jsonify({'message': '价格格式不正确，且不能小于0'}), 400

        if requested_price != ing.price:
            pending_request = get_pending_price_request(ing.id, supplier_id)
            if pending_request:
                pending_request.old_price = ing.price
                pending_request.requested_price = requested_price
                pending_request.updated_at = datetime.utcnow()
            else:
                pending_request = IngredientPriceChangeRequest(
                    ingredient_id=ing.id,
                    supplier_id=supplier_id,
                    old_price=ing.price,
                    requested_price=requested_price,
                    status=10
                )
                db.session.add(pending_request)
            messages.append('价格变更已提交主后台审核，通过后才会生效')
        else:
            messages.append('价格未变化，无需审核')
    
    db.session.commit()
    return jsonify({
        "message": '；'.join(messages) if messages else '没有需要保存的变化',
        "ingredient": serialize_supplier_ingredient(ing)
    }), 200
@supplier_bp.route('/ingredients', methods=['POST'])
def create_supplier_ingredient():
    supplier_id = request.args.get('supplier_id')
    if not supplier_id:
        return jsonify({'message': '未授权'}), 401

    return jsonify({"message": "供应商不能新增原料，请联系主后台添加"}), 403

@supplier_bp.route('/ingredients/<int:ingredient_id>', methods=['DELETE'])
def delete_supplier_ingredient(ingredient_id):
    supplier_id = request.args.get('supplier_id')
    if not supplier_id:
        return jsonify({'message': '未授权'}), 401

    return jsonify({"message": "供应商不能删除原料，请联系主后台处理"}), 403
