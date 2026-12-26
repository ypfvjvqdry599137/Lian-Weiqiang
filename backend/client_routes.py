from flask import Blueprint, request, jsonify, current_app, g
from decimal import Decimal, ROUND_CEILING
from decimal import InvalidOperation
import random
import string
from datetime import datetime, timedelta, timezone
import math
from extensions import db
from business_time import format_business_time
from product_features import normalize_text, normalize_processing_options, product_feature_payload
from product_images import thumbnail_url
from promotions import effective_product_price, flash_payload
from delivery_pricing import delivery_fee_for_order, delivery_rule_payload, parse_amount
from delivery_schedule import (CHINA_TIMEZONE, current_schedule, delivery_preview,
                               delivery_promise, delivery_options, slot_label)
from supplier_helpers import supplier_serves_zone
from auth import CLIENT_TOKEN_AGE, issue_token, read_token, token_binding
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload, selectinload

client_bp = Blueprint('client', __name__, url_prefix='/client')

PUBLIC_CLIENT_ENDPOINTS = {
    'client.wechat_login',
    'client.wechat_pay_notify',
    'client.get_delivery_zones',
    'client.get_home_content',
    'client.get_customer_service',
    'client.check_delivery',
    'client.get_categories',
    'client.get_products',
    'client.get_product_detail',
}


@client_bp.before_request
def authenticate_client():
    if request.method == 'OPTIONS' or request.endpoint in PUBLIC_CLIENT_ENDPOINTS:
        return None

    from models import ClientIdentity, User
    payload = read_token('client', CLIENT_TOKEN_AGE)
    if not payload:
        return jsonify({'message': '请先微信登录'}), 401

    identity = ClientIdentity.query.filter_by(user_id=payload['sub']).first()
    user = db.session.get(User, payload['sub'])
    if not identity or not user or user.openid != identity.openid or token_binding(identity.openid) != payload['bind']:
        return jsonify({'message': '登录已失效，请重新登录'}), 401

    g.client_user = user
    return None


def current_client_user():
    return g.client_user


@client_bp.route('/home-content', methods=['GET'])
def get_home_content():
    from home_content import get_home_content as load_home_content, home_content_payload
    return jsonify(home_content_payload(load_home_content()))


@client_bp.route('/customer-service', methods=['GET'])
def get_customer_service():
    from customer_service import get_settings, settings_payload

    return jsonify(settings_payload(get_settings()))


def stringify_decimal(value):
    return str(value) if value is not None else None


def normalize_address_payload(data):
    full_address = (data.get('full_address') or data.get('address') or data.get('detail_address') or '').strip()
    detail_address = (data.get('detail_address') or data.get('name') or full_address).strip()
    return full_address, detail_address

# ============================================
# 工具函数：计算两点距离（Haversine公式）
# ============================================
def calculate_distance(lat1, lng1, lat2, lng2):
    lat1 = float(lat1)
    lng1 = float(lng1)
    lat2 = float(lat2)
    lng2 = float(lng2)
    R = 6371000  # 地球半径（米）
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lng2 - lng1)
    
    a = math.sin(delta_phi/2) * math.sin(delta_phi/2) + \
        math.cos(phi1) * math.cos(phi2) * \
        math.sin(delta_lambda/2) * math.sin(delta_lambda/2)
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))
    return R * c  # 返回距离（米）

# ============================================
# 工具函数：检查地址是否在配送范围内
# ============================================
def check_delivery_available(lat, lng):
    from models import DeliveryZone
    zones = DeliveryZone.query.filter_by(is_active=True).all()
    for zone in zones:
        distance = calculate_distance(lat, lng, zone.center_lat, zone.center_lng)
        if distance <= zone.radius:
            return {
                'available': True,
                'zone': zone,
                'distance': distance
            }
    return {'available': False}

# ============================================
# 工具函数：生成订单号
# ============================================
def generate_order_sn():
    timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
    random_str = ''.join(random.choices(string.digits, k=6))
    return f'ORD{timestamp}{random_str}'

# ============================================
# 1. 用户地址管理API
# ============================================

@client_bp.route('/addresses', methods=['GET'])
def get_addresses():
    from models import UserAddress
    user = current_client_user()
    addresses = UserAddress.query.filter_by(user_id=user.id).order_by(UserAddress.is_default.desc(), UserAddress.created_at.desc()).all()
    result = []
    for addr in addresses:
        result.append({
            'id': addr.id,
            'receiver_name': addr.receiver_name,
            'receiver_phone': addr.receiver_phone,
            'province': addr.province,
            'city': addr.city,
            'district': addr.district,
            'detail_address': addr.detail_address,
            'full_address': addr.full_address,
            'address': addr.full_address or addr.detail_address,
            'lng': stringify_decimal(addr.lng),
            'lat': stringify_decimal(addr.lat),
            'is_default': addr.is_default
        })
    return jsonify({'addresses': result})

@client_bp.route('/addresses', methods=['POST'])
def add_address():
    from models import UserAddress
    data = request.get_json()
    user = current_client_user()
    
    # 如果设为默认，先取消其他地址的默认
    if data.get('is_default'):
        UserAddress.query.filter_by(user_id=user.id, is_default=True).update({'is_default': False})

    full_address, detail_address = normalize_address_payload(data)
    if not full_address:
        return jsonify({'message': '请选择收货地址'}), 400
    if data.get('lng') is None or data.get('lat') is None:
        return jsonify({'message': '请选择带经纬度的地图地址'}), 400
    
    address = UserAddress(
        user_id=user.id,
        receiver_name=data.get('receiver_name'),
        receiver_phone=data.get('receiver_phone'),
        province=data.get('province'),
        city=data.get('city'),
        district=data.get('district'),
        detail_address=detail_address,
        full_address=full_address,
        lng=data.get('lng'),
        lat=data.get('lat'),
        is_default=data.get('is_default', False)
    )
    db.session.add(address)
    db.session.commit()
    
    return jsonify({'message': '添加成功', 'id': address.id})

@client_bp.route('/addresses/<int:addr_id>', methods=['PUT'])
def update_address(addr_id):
    from models import UserAddress
    data = request.get_json()
    user = current_client_user()
    address = UserAddress.query.filter_by(id=addr_id, user_id=user.id).first_or_404()
    
    # 如果设为默认，先取消其他地址的默认
    if data.get('is_default'):
        UserAddress.query.filter_by(user_id=user.id, is_default=True).update({'is_default': False})
    
    full_address, detail_address = normalize_address_payload(data)
    next_lng = data.get('lng', address.lng)
    next_lat = data.get('lat', address.lat)
    if next_lng is None or next_lat is None:
        return jsonify({'message': '请选择带经纬度的地图地址'}), 400

    address.receiver_name = data.get('receiver_name', address.receiver_name)
    address.receiver_phone = data.get('receiver_phone', address.receiver_phone)
    address.province = data.get('province', address.province)
    address.city = data.get('city', address.city)
    address.district = data.get('district', address.district)
    address.detail_address = detail_address or address.detail_address
    address.full_address = full_address or address.full_address
    address.lng = next_lng
    address.lat = next_lat
    address.is_default = data.get('is_default', address.is_default)
    
    db.session.commit()
    return jsonify({'message': '更新成功'})

@client_bp.route('/addresses/<int:addr_id>', methods=['DELETE'])
def delete_address(addr_id):
    from models import UserAddress
    user = current_client_user()
    address = UserAddress.query.filter_by(id=addr_id, user_id=user.id).first_or_404()
    db.session.delete(address)
    db.session.commit()
    return jsonify({'message': '删除成功'})

@client_bp.route('/addresses/default', methods=['GET'])
def get_default_address():
    from models import UserAddress
    user = current_client_user()
    address = UserAddress.query.filter_by(user_id=user.id, is_default=True).first()
    if not address:
        address = UserAddress.query.filter_by(user_id=user.id).first()
    
    if address:
        return jsonify({
            'id': address.id,
            'receiver_name': address.receiver_name,
            'receiver_phone': address.receiver_phone,
            'full_address': address.full_address,
            'address': address.full_address or address.detail_address,
            'lng': stringify_decimal(address.lng),
            'lat': stringify_decimal(address.lat)
        })
    return jsonify({'address': None})

# ============================================
# 2. 配送范围检查API
# ============================================

@client_bp.route('/delivery-zones', methods=['GET'])
def get_delivery_zones():
    from models import DeliveryZone
    from delivery_rules_content import get_delivery_rules_intro
    zones = DeliveryZone.query.filter_by(is_active=True).all()
    result = []
    for zone in zones:
        result.append({
            'id': zone.id,
            'zone_name': zone.zone_name,
            'center_lng': str(zone.center_lng),
            'center_lat': str(zone.center_lat),
            'radius': zone.radius,
            **delivery_rule_payload(zone),
            'delivery_time': zone.delivery_time,
            'station_id': zone.station.id if zone.station else None,
            'station_name': zone.station.station_name if zone.station else None,
            'station_address': zone.station.address if zone.station else None
        })
    return jsonify({'zones': result, 'rules_intro': get_delivery_rules_intro()})

@client_bp.route('/delivery/check', methods=['POST'])
def check_delivery():
    data = request.get_json(silent=True) or {}
    lat = data.get('lat')
    lng = data.get('lng')
    
    if not lat or not lng:
        return jsonify({'message': '缺少坐标参数'}), 400
    
    result = check_delivery_available(lat, lng)
    if result['available']:
        zone = result['zone']
        rule = delivery_rule_payload(zone)
        # 旧版小程序直接用 delivery_fee 结算；近距离免费不依赖购物车金额。
        # 同时保留基础运费供新版页面展示外圈规则。
        rule['base_delivery_fee'] = rule['delivery_fee']
        if rule['nearby_free_radius'] > 0 and result['distance'] <= rule['nearby_free_radius']:
            rule['delivery_fee'] = '0.00'
        goods_total = data.get('goods_total')
        try:
            quoted_fee = (str(delivery_fee_for_order(zone, parse_amount(goods_total, '商品金额'), result['distance']))
                          if goods_total is not None else None)
        except ValueError as exc:
            return jsonify({'message': str(exc)}), 400
        return jsonify({
            'available': True,
            'zone_id': zone.id,
            'zone_name': zone.zone_name,
            'radius': zone.radius,
            **rule,
            'delivery_time': zone.delivery_time,
            'distance': math.ceil(result['distance']),
            'effective_delivery_fee': quoted_fee,
            'delivery_schedule': delivery_preview(current_schedule(), zone),
        })
    return jsonify({'available': False, 'message': '该地址不在配送范围内'})

# ============================================
# 3. 商品浏览API（保持不变，移除自提点依赖）
# ============================================

@client_bp.route('/categories', methods=['GET'])
def get_categories():
    from models import Category
    categories = Category.query.filter_by(is_active=True).order_by(Category.sort_order).all()
    result = []
    for cat in categories:
        result.append({
            'id': cat.id,
            'name': cat.name,
            'icon': cat.icon
        })
    return jsonify({'categories': result})

@client_bp.route('/products', methods=['GET'])
def get_products():
    from models import Product
    category_id = request.args.get('category_id')
    is_recommend = request.args.get('is_recommend')
    flash_only = request.args.get('flash_only') == 'true'
    page_raw = request.args.get('page')
    page_size_raw = request.args.get('page_size', '20')

    if page_raw is not None:
        try:
            page = int(page_raw)
            page_size = int(page_size_raw)
        except ValueError:
            return jsonify({'message': '分页参数无效'}), 400
        if page < 1 or not 1 <= page_size <= 50:
            return jsonify({'message': '分页参数无效'}), 400
    
    query = Product.query.filter_by(is_active=True)
    if category_id:
        query = query.filter_by(category_id=category_id)
    if is_recommend == 'true':
        query = query.filter_by(is_recommend=True)
    pricing_time = datetime.utcnow()
    if flash_only:
        query = query.filter(
            Product.flash_price.isnot(None),
            Product.flash_start_at <= pricing_time,
            Product.flash_end_at > pricing_time,
        )
    
    query = query.options(joinedload(Product.category), selectinload(Product.stock))
    query = query.order_by(Product.sort_order.desc(), Product.sales_count.desc(), Product.id.desc())
    if page_raw is None:
        products = query.all()
        has_more = False
    else:
        products = query.offset((page - 1) * page_size).limit(page_size + 1).all()
        has_more = len(products) > page_size
        products = products[:page_size]
    result = []
    for product in products:
        available_stock = 0
        if product.stock:
            available_stock = product.stock.total_stock - product.stock.lock_stock
        
        result.append({
            'id': product.id,
            'name': product.name,
            'description': product.description,
            'category_id': product.category_id,
            'category_name': product.category.name if product.category else None,
            'price': str(effective_product_price(product, pricing_time)),
            'original_price': str(product.price) if flash_payload(product, pricing_time)['flash_active'] else (str(product.original_price) if product.original_price else None),
            **flash_payload(product, pricing_time),
            'image_url': product.image_url,
            'thumbnail_url': thumbnail_url(product.image_url),
            'unit': product.unit,
            'sales_count': product.sales_count,
            **product_feature_payload(product),
            'available_stock': available_stock
        })
    return jsonify({'products': result, 'has_more': has_more})

@client_bp.route('/products/<int:product_id>', methods=['GET'])
def get_product_detail(product_id):
    from models import Product
    product = Product.query.get_or_404(product_id)
    if not product.is_active:
        return jsonify({'message': '商品已下架'}), 404
    
    available_stock = 0
    if product.stock:
        available_stock = product.stock.total_stock - product.stock.lock_stock
    pricing_time = datetime.utcnow()
    
    return jsonify({
        'id': product.id,
        'name': product.name,
        'description': product.description,
        'category_id': product.category_id,
        'category_name': product.category.name if product.category else None,
        'price': str(effective_product_price(product, pricing_time)),
        'original_price': str(product.price) if flash_payload(product, pricing_time)['flash_active'] else (str(product.original_price) if product.original_price else None),
        **flash_payload(product, pricing_time),
        'image_url': product.image_url,
        'images': product.images,
        'unit': product.unit,
        'specs': product.specs,
        'sales_count': product.sales_count,
        **product_feature_payload(product),
        'available_stock': available_stock
    })

# ============================================
# 4. 购物车管理API
# ============================================

@client_bp.route('/cart', methods=['GET'])
def get_cart():
    from models import Cart
    user = current_client_user()
    cart_items = Cart.query.filter_by(user_id=user.id).all()
    
    result = []
    total_price = Decimal('0.00')
    pricing_time = datetime.utcnow()
    
    for item in cart_items:
        product = item.product
        if not product or not product.is_active:
            continue
        
        effective_price = effective_product_price(product, pricing_time)
        item_price = effective_price * item.quantity
        total_price += item_price
        
        result.append({
            'id': item.id,
            'product_id': product.id,
            'product_name': product.name,
            'product_image': product.image_url,
            'price': str(effective_price),
            'unit': product.unit,
            'quantity': item.quantity,
            'processing_option': item.processing_option,
            'item_price': str(item_price),
            **product_feature_payload(product)
        })
    
    return jsonify({
        'cart_items': result,
        'total_price': str(total_price)
    })

@client_bp.route('/cart', methods=['POST'])
def add_to_cart():
    from models import Product, Cart
    data = request.get_json()
    if not data:
        return jsonify({'message': '无效请求'}), 400
    
    product_id = data.get('product_id')
    quantity = data.get('quantity', 1)
    processing_option = normalize_text(data.get('processing_option'))
    
    if not product_id:
        return jsonify({'message': '请选择商品'}), 400
    
    product = Product.query.get_or_404(product_id)
    if not product.is_active:
        return jsonify({'message': '商品已下架'}), 400

    product_options = normalize_processing_options(product.processing_options)
    if product_options:
        if not processing_option:
            processing_option = product_options[0]
        elif processing_option not in product_options:
            return jsonify({'message': '请选择正确的加工方式'}), 400
    else:
        processing_option = None

    user = current_client_user()
    
    # 检查是否已在购物车
    cart_item = Cart.query.filter_by(user_id=user.id, product_id=product_id).first()
    if cart_item:
        cart_item.quantity += quantity
        cart_item.processing_option = processing_option
    else:
        cart_item = Cart(user_id=user.id, product_id=product_id, quantity=quantity, processing_option=processing_option)
        db.session.add(cart_item)
    
    db.session.commit()
    return jsonify({'message': '已添加到购物车'})

@client_bp.route('/cart/<int:cart_id>', methods=['PUT'])
def update_cart_item(cart_id):
    from models import Cart
    user = current_client_user()
    cart_item = Cart.query.filter_by(id=cart_id, user_id=user.id).first_or_404()
    
    data = request.get_json()
    quantity = data.get('quantity')
    
    if quantity <= 0:
        db.session.delete(cart_item)
    else:
        cart_item.quantity = quantity
    
    db.session.commit()
    return jsonify({'message': '购物车已更新'})

@client_bp.route('/cart/<int:cart_id>', methods=['DELETE'])
def remove_from_cart(cart_id):
    from models import Cart
    user = current_client_user()
    cart_item = Cart.query.filter_by(id=cart_id, user_id=user.id).first_or_404()
    db.session.delete(cart_item)
    db.session.commit()
    return jsonify({'message': '已从购物车移除'})

# ============================================
# 5. 订单管理API（配送模式）
# ============================================

# ============================================
# 工具函数：将订单拆分为供应商备货单
# ============================================
def get_stock_units(quantity):
    quantity = Decimal(str(quantity or 0))
    if quantity <= 0:
        return 0
    return int(quantity.to_integral_value(rounding=ROUND_CEILING))


def restore_supplier_order_ingredient_stock(order):
    for supplier_order in order.supplier_orders:
        if supplier_order.status != 10:
            continue
        for item in supplier_order.items:
            if item.ingredient:
                item.ingredient.stock = (item.ingredient.stock or 0) + get_stock_units(item.quantity)

def get_recipe_key(ingredient):
    return (
        ingredient.name or '',
        ingredient.unit or '',
        ingredient.category_id or 0
    )


def select_product_ingredient_relations(product, zone_id):
    groups = {}
    for pi in product.ingredients:
        ingredient = pi.ingredient
        if not ingredient or not ingredient.supplier:
            continue
        if not ingredient.is_active or not ingredient.supplier.is_active:
            continue

        group = groups.setdefault(get_recipe_key(ingredient), {
            'name': ingredient.name,
            'zone_matches': [],
            'global_matches': [],
            'other_zone_matches': []
        })
        if ingredient.zone_id and not supplier_serves_zone(ingredient.supplier, ingredient.zone_id):
            group['other_zone_matches'].append(pi)
            continue
        if zone_id and ingredient.zone_id == zone_id:
            group['zone_matches'].append(pi)
        elif ingredient.zone_id is None:
            group['global_matches'].append(pi)
        else:
            group['other_zone_matches'].append(pi)

    selected = []
    missing = []
    for group in groups.values():
        if zone_id and group['zone_matches']:
            selected.extend(group['zone_matches'])
        elif group['global_matches']:
            selected.extend(group['global_matches'])
        elif group['other_zone_matches']:
            missing.append(group['name'])

    return selected, missing


# 工具函数：将订单拆分为供应商备货单
# 同名同单位原料支持按配送区域覆盖：当前区域原料优先，否则使用通用原料。
def split_order_to_supplier_orders(order_sn):
    from fulfillment import split_order_to_supplier_orders as build_supply_orders

    return build_supply_orders(order_sn)
def can_user_cancel_order(order):
    if order.order_status != 10:
        return False
    return all(supplier_order.status == 10 for supplier_order in order.supplier_orders)


def can_user_hide_order(order):
    from status_utils import display_order_status, has_refund_hold

    status = display_order_status(order)
    return status == 70 or (status in (50, 60) and not has_refund_hold(order))


def visible_delivery_promise(order):
    from status_utils import display_order_status, has_refund_hold

    if display_order_status(order) in (60, 70) or has_refund_hold(order):
        return None
    if order.paid_at:
        return order.delivery_promise
    if order.delivery_slot_key:
        return slot_label(order.delivery_slot_key)
    return delivery_promise(current_schedule(), order.zone) if order.zone else None


@client_bp.route('/orders', methods=['POST'])
def create_order():
    from models import Cart, UserAddress, Product, OrderMaster, OrderItem, DeliverySchedule
    data = request.get_json()
    if not data:
        return jsonify({'message': '无效请求'}), 400
    
    user = current_client_user()
    
    # 获取购物车
    cart_items = Cart.query.filter_by(user_id=user.id).all()
    if not cart_items:
        return jsonify({'message': '购物车为空'}), 400
    
    # 获取收货地址
    address_id = data.get('address_id')
    address = UserAddress.query.filter_by(id=address_id, user_id=user.id).first() if address_id else None
    
    # 检查配送范围
    delivery_check = check_delivery_available(address.lat, address.lng) if address else {'available': False}
    if not delivery_check['available']:
        return jsonify({'message': '该地址不在配送范围内'}), 400
    
    zone = delivery_check['zone']
    
    # 计算总金额并检查库存
    total_amount = Decimal('0.00')
    order_items_data = []
    pricing_time = datetime.utcnow()
    
    for item in cart_items:
        product = item.product
        if not product or not product.is_active:
            continue
        
        # 检查库存
        if product.stock:
            available = product.stock.total_stock - product.stock.lock_stock
            if item.quantity > available:
                return jsonify({'message': f'{product.name} 库存不足'}), 400
        
        effective_price = effective_product_price(product, pricing_time)
        item_total = effective_price * item.quantity
        total_amount += item_total
        
        order_items_data.append({
            'product': product,
            'price': effective_price,
            'quantity': item.quantity,
            'processing_option': item.processing_option
        })

    if not order_items_data:
        return jsonify({'message': '购物车商品已下架，请重新选择商品'}), 400
    
    # 起送与免运费均按商品金额计算，后端重新核算防止绕过前端。
    minimum = getattr(zone, 'minimum_order_amount', None) or Decimal('0.00')
    if total_amount < minimum:
        return jsonify({'message': f'商品金额满¥{minimum:.2f}起送，还差¥{minimum - total_amount:.2f}'}), 400
    delivery_fee = delivery_fee_for_order(zone, total_amount, delivery_check.get('distance'))
    final_amount = total_amount + delivery_fee
    if data.get('expected_total_amount') is not None:
        try:
            expected_total = Decimal(str(data['expected_total_amount']))
        except (InvalidOperation, ValueError, TypeError):
            return jsonify({'message': '预览金额格式不正确'}), 400
        if not expected_total.is_finite() or expected_total != final_amount:
            return jsonify({'message': '商品价格已变化，请刷新结算页确认后再下单'}), 409

    schedule = DeliverySchedule.query.filter_by(id=1).with_for_update().first()
    slot_key = None
    reserved_until = None
    if schedule and schedule.is_enabled and schedule.slot_selection_enabled:
        options = delivery_options(schedule)
        selected_key = data.get('delivery_slot_key') or (options[0]['key'] if options else None)
        if not any(option['key'] == selected_key for option in options):
            return jsonify({'message': '所选配送时段已不可用，请重新选择', 'delivery_options': options}), 409
        slot_key = selected_key
        reserved_until = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=15)
    
    # 创建订单
    order_sn = generate_order_sn()
    order = OrderMaster(
        order_sn=order_sn,
        user_id=user.id,
        address_id=address.id if address else None,
        zone_id=zone.id,
        order_status=10,  # 待付款
        refund_status=0,
        total_amount=total_amount,
        delivery_fee=delivery_fee,
        final_amount=final_amount,
        delivery_slot_key=slot_key,
        delivery_slot_reserved_until=reserved_until,
        receiver_name=address.receiver_name if address else None,
        receiver_phone=address.receiver_phone if address else None,
        receiver_address=address.full_address if address else None,
        receiver_lng=address.lng if address else None,
        receiver_lat=address.lat if address else None,
        remark=data.get('remark')
    )
    db.session.add(order)
    
    # 创建订单项
    for item_data in order_items_data:
        product = item_data['product']
        quantity = item_data['quantity']
        
        order_item = OrderItem(
            order_sn=order_sn,
            product_id=product.id,
            product_name=product.name,
            product_image=product.image_url,
            price=item_data['price'],
            quantity=quantity,
            unit=product.unit,
            processing_option=item_data.get('processing_option'),
            is_preorder=bool(product.is_preorder)
        )
        db.session.add(order_item)
        
        # 锁定库存
        if product.stock:
            product.stock.lock_stock += quantity
    
    # 清空购物车
    for item in cart_items:
        db.session.delete(item)

    db.session.flush()
    try:
        split_result = split_order_to_supplier_orders(order_sn)
    except ValueError as exc:
        db.session.rollback()
        return jsonify({'message': str(exc)}), 400

    if isinstance(split_result, dict):
        supplier_order_count = split_result.get('supplier_order_count', 0)
        fulfillment_issues = split_result.get('issues', [])
    else:
        supplier_order_count = split_result or 0
        fulfillment_issues = []

    db.session.commit()

    arrangement = delivery_preview(current_schedule(), zone, exclude_order_sn=order_sn)
    if slot_key:
        selected = next((item for item in arrangement.get('options', []) if item['key'] == slot_key), None)
        if selected:
            arrangement.update(selected_slot_key=slot_key, promise=selected['label'],
                               is_scheduled_morning=selected['is_scheduled_morning'],
                               requires_cutoff_notice=selected['requires_cutoff_notice'])

    return jsonify({
        'message': '订单创建成功',
        'order_sn': order_sn,
        'final_amount': str(final_amount),
        'supplier_order_count': supplier_order_count,
        'fulfillment_issue_count': len(fulfillment_issues),
        'fulfillment_issues': fulfillment_issues,
        'delivery_schedule': arrangement,
        'delivery_slot_key': slot_key,
    }), 201

@client_bp.route('/orders', methods=['GET'])
def get_orders():
    from models import OrderCustomerHidden, OrderMaster
    from status_utils import display_order_status, get_order_status_text, manual_refund_status_text
    user = current_client_user()
    status = request.args.get('status')

    query = (OrderMaster.query.outerjoin(OrderCustomerHidden, OrderCustomerHidden.order_sn == OrderMaster.order_sn)
             .filter(OrderMaster.user_id == user.id, OrderCustomerHidden.order_sn.is_(None)))
    requested_status = int(status) if status and status.isdigit() else None

    orders = query.order_by(OrderMaster.created_at.desc()).all()
    result = []

    for order in orders:
        display_status = display_order_status(order)
        if requested_status is not None and display_status != requested_status:
            continue
        items = []
        for item in order.items:
            items.append({
                'product_name': item.product_name,
                'product_image': item.product_image,
                'price': str(item.price),
                'quantity': item.quantity,
                'unit': item.unit,
                'processing_option': item.processing_option,
                'is_preorder': bool(item.is_preorder)
            })

        status_text = get_order_status_text(display_status)
        station = order.zone.station if order.zone and order.zone.station else None
        issues = list(order.fulfillment_issues or [])

        result.append({
            'order_sn': order.order_sn,
            'order_status': display_status,
            'status_text': status_text,
            'manual_refund_status_text': manual_refund_status_text(order),
            'can_cancel': can_user_cancel_order(order),
            'can_hide': can_user_hide_order(order),
            'can_pay': order.order_status == 10,
            'total_amount': str(order.total_amount),
            'delivery_fee': str(order.delivery_fee),
            'final_amount': str(order.final_amount),
            'delivery_promise': visible_delivery_promise(order),
            'receiver_address': order.receiver_address,
            'zone_id': order.zone_id,
            'zone_name': order.zone.zone_name if order.zone else None,
            'station_id': station.id if station else None,
            'station_name': station.station_name if station else None,
            'fulfillment_issue_count': len(issues),
            'has_fulfillment_issue': any(issue.status == 10 for issue in issues),
            'items': items,
            'created_at': format_business_time(order.created_at)
        })

    return jsonify({'orders': result})


@client_bp.route('/orders/<order_sn>', methods=['GET'])
def get_order_detail(order_sn):
    from models import OrderCustomerHidden, OrderMaster
    from fulfillment import serialize_fulfillment_issue
    from status_utils import display_order_status, get_order_status_text, manual_refund_status_text

    user = current_client_user()
    order = OrderMaster.query.filter_by(order_sn=order_sn, user_id=user.id).first_or_404()
    if db.session.get(OrderCustomerHidden, order_sn) is not None:
        return jsonify({'message': '该订单已从我的订单移除'}), 404

    items = []
    for item in order.items:
        items.append({
            'product_name': item.product_name,
            'product_image': item.product_image,
            'price': str(item.price),
            'quantity': item.quantity,
            'unit': item.unit,
            'processing_option': item.processing_option,
            'is_preorder': bool(item.is_preorder)
        })

    display_status = display_order_status(order)
    status_text = get_order_status_text(display_status)
    station = order.zone.station if order.zone and order.zone.station else None
    issues = [serialize_fulfillment_issue(issue) for issue in (order.fulfillment_issues or [])]
    schedule = current_schedule() if order.order_status == 10 and order.delivery_slot_key else None
    can_change_slot = bool(schedule and schedule.is_enabled and schedule.slot_selection_enabled)

    return jsonify({
        'order_sn': order.order_sn,
        'order_status': display_status,
        'status_text': status_text,
        'manual_refund_status_text': manual_refund_status_text(order),
        'can_cancel': can_user_cancel_order(order),
        'can_hide': can_user_hide_order(order),
        'can_pay': order.order_status == 10,
        'total_amount': str(order.total_amount),
        'delivery_fee': str(order.delivery_fee),
        'final_amount': str(order.final_amount),
        'delivery_promise': visible_delivery_promise(order),
        'delivery_slot_key': order.delivery_slot_key,
        'can_change_delivery_slot': can_change_slot,
        'delivery_options': (delivery_options(schedule, exclude_order_sn=order.order_sn)
                             if can_change_slot else []),
        'receiver_name': order.receiver_name,
        'receiver_phone': order.receiver_phone,
        'receiver_address': order.receiver_address,
        'remark': order.remark,
        'zone_id': order.zone_id,
        'zone_name': order.zone.zone_name if order.zone else None,
        'station_id': station.id if station else None,
        'station_name': station.station_name if station else None,
        'station_address': station.address if station else None,
        'fulfillment_issue_count': len(issues),
        'has_fulfillment_issue': any(item['status'] == 10 for item in issues),
        'fulfillment_issues': issues,
        'items': items,
        'created_at': format_business_time(order.created_at)
    })


@client_bp.route('/orders/<order_sn>', methods=['DELETE'])
def hide_order_from_customer(order_sn):
    from models import OrderCustomerHidden, OrderMaster

    user = current_client_user()
    order = OrderMaster.query.filter_by(order_sn=order_sn, user_id=user.id).first_or_404()
    if not can_user_hide_order(order):
        return jsonify({'message': '只有已完成、已取消或已退款的订单可以移除'}), 409
    if db.session.get(OrderCustomerHidden, order_sn) is None:
        db.session.add(OrderCustomerHidden(order_sn=order_sn))
        db.session.commit()
    return jsonify({'message': '订单已从我的订单移除'}), 200


@client_bp.route('/orders/<order_sn>/delivery-slot', methods=['PUT'])
def change_order_delivery_slot(order_sn):
    from models import DeliverySchedule

    user = current_client_user()
    order = locked_order(order_sn, user.id)
    if order.order_status != 10 or not order.delivery_slot_key:
        return jsonify({'message': '该订单不能修改配送时段'}), 409
    schedule = DeliverySchedule.query.filter_by(id=1).with_for_update().first()
    data = request.get_json(silent=True)
    key = data.get('delivery_slot_key') if isinstance(data, dict) else None
    options = delivery_options(schedule, exclude_order_sn=order.order_sn)
    choice = next((item for item in options if item['key'] == key), None)
    if not choice:
        return jsonify({'message': '该配送时段已不可用，请重新选择', 'delivery_options': options}), 409
    order.delivery_slot_key = key
    order.delivery_slot_reserved_until = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=15)
    db.session.commit()
    return jsonify({'delivery_slot_key': key, 'delivery_promise': choice['label']})


def build_wechat_order_description(order):
    names = [item.product_name for item in order.items if item.product_name]
    if names:
        return ('鲜配居订单：' + ' / '.join(names[:2]))[:127]
    return f'鲜配居订单：{order.order_sn}'


def locked_order(order_sn, user_id=None):
    from models import OrderMaster

    query = OrderMaster.query.filter_by(order_sn=order_sn)
    if user_id is not None:
        query = query.filter_by(user_id=user_id)
    return query.populate_existing().with_for_update().first_or_404()


def mark_order_paid(order, transaction_id=None, success_time=None):
    from models import Product, DeliverySchedule, FulfillmentIssue

    if not transaction_id:
        raise ValueError('微信支付交易号缺失')
    if order.transaction_id and order.transaction_id != transaction_id:
        raise ValueError('微信支付交易号与订单记录不一致')
    if order.order_status not in [10, 20, 30, 40, 50]:
        raise ValueError('订单状态异常')

    if not order.transaction_id:
        order.transaction_id = transaction_id
    if order.paid_at is None:
        if success_time:
            try:
                paid_at_utc = datetime.fromisoformat(success_time.replace('Z', '+00:00'))
            except (AttributeError, TypeError, ValueError) as exc:
                raise ValueError('微信支付成功时间格式无效') from exc
            if paid_at_utc.tzinfo is None:
                raise ValueError('微信支付成功时间缺少时区')
            paid_at_utc = paid_at_utc.astimezone(timezone.utc)
        else:
            paid_at_utc = datetime.now(timezone.utc)
        order.paid_at = paid_at_utc.replace(tzinfo=None)
        schedule = DeliverySchedule.query.filter_by(id=1).with_for_update().populate_existing().first()
        if order.delivery_slot_key:
            if schedule and schedule.is_enabled and schedule.slot_selection_enabled:
                options = delivery_options(schedule, paid_at_utc, exclude_order_sn=order.order_sn)
                chosen = next((option for option in options if option['key'] == order.delivery_slot_key), None)
                if chosen is None and options:
                    chosen = options[0]
                    order.delivery_slot_key = chosen['key']
                if chosen:
                    order.delivery_promise = chosen['label']
                else:
                    order.delivery_slot_key = None
                    order.delivery_promise = '配送时段待商家确认'
                    db.session.add(FulfillmentIssue(
                        order_sn=order.order_sn, zone_id=order.zone_id,
                        issue_type='delivery_slot_unavailable',
                        message='付款成功时原配送时段已失效，且没有其他可用时段，请商家联系用户确认配送安排。',
                        status=10))
                    current_app.logger.warning('已付款订单没有可履约配送时段: %s', order.order_sn)
            else:
                order.delivery_promise = slot_label(order.delivery_slot_key)
            order.delivery_slot_reserved_until = None
        else:
            order.delivery_promise = delivery_promise(schedule, order.zone, paid_at_utc)

    if order.order_status != 10:
        return False

    order.order_status = 20

    for item in order.items:
        product = db.session.get(Product, item.product_id)
        if product and product.stock:
            product.stock.total_stock -= item.quantity
            product.stock.lock_stock -= item.quantity
            product.sales_count += item.quantity

    split_order_to_supplier_orders(order.order_sn)
    return True


def finalize_paid_order(order, transaction_id=None, success_time=None):
    try:
        changed = mark_order_paid(order, transaction_id, success_time)
    except ValueError as exc:
        db.session.rollback()
        return jsonify({'message': str(exc)}), 400

    db.session.commit()
    return jsonify({
        'message': '支付成功' if changed else '订单已支付',
        'order_sn': order.order_sn,
        'transaction_id': order.transaction_id,
        'order_status': order.order_status,
        'delivery_promise': order.delivery_promise,
    })


@client_bp.route('/wechat/login', methods=['POST'])
def wechat_login():
    from models import ClientIdentity, User
    from wechat_pay_support import exchange_code_for_openid, WeChatPayError

    data = request.get_json() or {}
    code = data.get('code')
    if not code:
        return jsonify({'message': '缺少微信登录 code'}), 400

    try:
        payload = exchange_code_for_openid(code)
    except WeChatPayError as exc:
        return jsonify({'message': str(exc)}), 400

    openid = payload.get('openid')
    if not isinstance(openid, str) or not openid:
        return jsonify({'message': '微信登录未返回有效用户标识'}), 502

    identity = db.session.get(ClientIdentity, openid)
    if identity:
        user = db.session.get(User, identity.user_id)
        if not user or user.openid != openid:
            return jsonify({'message': '账号状态异常，请联系管理员'}), 500
    else:
        legacy_user = User.query.filter_by(openid=openid).first()
        if legacy_user:
            legacy_user.openid = None
        user = User(openid=openid, nickname='微信用户')
        try:
            db.session.add(user)
            db.session.flush()
            db.session.add(ClientIdentity(openid=openid, user_id=user.id))
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            identity = db.session.get(ClientIdentity, openid)
            if not identity:
                raise
            user = db.session.get(User, identity.user_id)

    token = issue_token('client', user.id, user.openid)

    return jsonify({
        'message': '微信登录成功',
        'token': token,
        'user': {
            'id': user.id,
            'openid': user.openid,
            'nickname': user.nickname,
            'avatar': user.avatar
        }
    })


@client_bp.route('/orders/<order_sn>/wechat-pay', methods=['POST'])
def create_wechat_pay(order_sn):
    from models import DeliverySchedule
    from wechat_pay_support import create_jsapi_prepay, WeChatPayError

    user = current_client_user()
    order = locked_order(order_sn, user.id)

    if order.order_status != 10:
        return jsonify({'message': '只有待付款订单才能拉起微信支付'}), 400
    if not user.openid:
        return jsonify({'message': '请先完成微信登录'}), 400

    schedule = DeliverySchedule.query.filter_by(id=1).with_for_update().first()
    arrangement = delivery_preview(schedule, order.zone, exclude_order_sn=order.order_sn)
    if order.delivery_slot_key:
        if schedule and schedule.is_enabled and schedule.slot_selection_enabled:
            options = delivery_options(schedule, exclude_order_sn=order.order_sn)
            selected = next((item for item in options if item['key'] == order.delivery_slot_key), None)
            if selected is None:
                return jsonify({'message': '配送时段已失效，请在订单详情重新选择',
                                'delivery_options': options}), 409
            now = datetime.now(timezone.utc).astimezone(CHINA_TIMEZONE)
            arrangement.update(options=options, selected_slot_key=selected['key'],
                               promise=selected['label'],
                               is_scheduled_morning=selected['is_scheduled_morning'],
                               requires_cutoff_notice=(now.strftime('%H:%M') >= schedule.cutoff_time
                                                       and selected['key'][:10] > now.date().isoformat()))
            order.delivery_slot_reserved_until = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=30)
        else:
            # An admin may disable slots while an older order remains unpaid.
            # Keep its displayed window for this payment attempt.
            arrangement.update(selected_slot_key=order.delivery_slot_key,
                               promise=slot_label(order.delivery_slot_key))

    try:
        payment = create_jsapi_prepay(
            order_sn=order.order_sn,
            description=build_wechat_order_description(order),
            amount=order.final_amount,
            openid=user.openid
        )
    except WeChatPayError as exc:
        db.session.rollback()
        return jsonify({'message': str(exc)}), 400

    db.session.commit()
    return jsonify({
        'order_sn': order.order_sn,
        'prepay_id': payment['prepay_id'],
        'payment': payment['payment'],
        'delivery_schedule': arrangement,
    })


@client_bp.route('/orders/<order_sn>/pay', methods=['POST'])
def pay_order(order_sn):
    from models import OrderMaster
    from wechat_pay_support import query_jsapi_order_by_out_trade_no, validate_jsapi_trade, WeChatPayError
    import time

    user = current_client_user()
    order = OrderMaster.query.filter_by(order_sn=order_sn, user_id=user.id).first_or_404()

    if order.order_status == 20:
        return jsonify({
            'message': '订单已支付',
            'order_sn': order.order_sn,
            'transaction_id': order.transaction_id,
            'order_status': order.order_status,
            'delivery_promise': order.delivery_promise,
        })

    if order.order_status != 10:
        return jsonify({'message': '订单状态异常'}), 400

    trade_state_payload = None
    try:
        for attempt in range(3):
            trade_state_payload = query_jsapi_order_by_out_trade_no(order_sn)
            trade_state = trade_state_payload.get('trade_state')
            if trade_state == 'SUCCESS':
                break
            if trade_state not in ['NOTPAY', 'USERPAYING']:
                break
            if attempt < 2:
                time.sleep(1)
    except WeChatPayError as exc:
        return jsonify({'message': str(exc)}), 400

    if not trade_state_payload or trade_state_payload.get('trade_state') != 'SUCCESS':
        message = '支付结果未确认'
        if trade_state_payload:
            message = trade_state_payload.get('trade_state_desc') or trade_state_payload.get('trade_state') or message
        return jsonify({'message': message}), 400

    order = locked_order(order_sn, user.id)
    try:
        validate_jsapi_trade(
            trade_state_payload, order.order_sn, order.final_amount, user.openid, require_success=True
        )
    except WeChatPayError as exc:
        db.session.rollback()
        current_app.logger.error('微信支付查单数据与订单不一致: %s: %s', order_sn, exc)
        return jsonify({'message': '支付结果核对失败，请联系客服'}), 502

    return finalize_paid_order(order, trade_state_payload['transaction_id'], trade_state_payload.get('success_time'))


@client_bp.route('/wechat/pay/notify', methods=['POST'])
def wechat_pay_notify():
    from models import OrderMaster
    from wechat_pay_support import WeChatPayError, parse_wechatpay_notification, validate_jsapi_trade

    body_text = request.get_data(as_text=True) or ''
    try:
        notification, resource = parse_wechatpay_notification(request.headers, body_text)
    except WeChatPayError as exc:
        return jsonify({'code': 'FAIL', 'message': str(exc)}), 400

    if notification.get('event_type') != 'TRANSACTION.SUCCESS':
        return '', 204

    order_sn = resource.get('out_trade_no')

    if not order_sn:
        current_app.logger.error('微信支付成功回调缺少商户订单号')
        return jsonify({'code': 'FAIL', 'message': '缺少商户订单号'}), 400

    order = OrderMaster.query.filter_by(order_sn=order_sn).populate_existing().with_for_update().first()
    if not order:
        db.session.rollback()
        current_app.logger.error('微信支付成功回调订单不存在: %s', order_sn)
        return jsonify({'code': 'FAIL', 'message': '订单不存在'}), 500

    try:
        validate_jsapi_trade(resource, order.order_sn, order.final_amount, order.user.openid, require_success=True)
        mark_order_paid(order, resource.get('transaction_id'), resource.get('success_time'))
        db.session.commit()
    except (ValueError, WeChatPayError) as exc:
        db.session.rollback()
        current_app.logger.error('处理微信支付回调失败: %s: %s', order_sn, exc)
        return jsonify({'code': 'FAIL', 'message': '支付结果核对失败'}), 500

    return '', 204


@client_bp.route('/orders/<order_sn>/cancel', methods=['POST'])
def cancel_order(order_sn):
    from models import Product
    from wechat_pay_support import (
        WeChatPayApiError, WeChatPayError, close_jsapi_order_by_out_trade_no,
        query_jsapi_order_by_out_trade_no, validate_jsapi_trade
    )

    user = current_client_user()
    order = locked_order(order_sn, user.id)

    if order.order_status == 20:
        return jsonify({'message': '已支付订单请联系人工处理退款'}), 400
    if order.order_status != 10:
        return jsonify({'message': '当前状态无法取消订单'}), 400
    if not can_user_cancel_order(order):
        return jsonify({'message': '订单已开始备货，无法取消'}), 400

    try:
        try:
            trade = query_jsapi_order_by_out_trade_no(order_sn)
        except WeChatPayApiError as exc:
            if exc.status_code != 404 or exc.code != 'ORDER_NOT_EXIST':
                raise
            trade = None

        if trade is not None:
            validate_jsapi_trade(trade, order.order_sn, order.final_amount, user.openid)
            state = trade.get('trade_state')
            if state == 'SUCCESS':
                validate_jsapi_trade(trade, order.order_sn, order.final_amount, user.openid, require_success=True)
                mark_order_paid(order, trade['transaction_id'], trade.get('success_time'))
                db.session.commit()
                return jsonify({'message': '微信支付已成功，订单不能取消，请联系客服处理退款'}), 409
            if state == 'NOTPAY':
                close_jsapi_order_by_out_trade_no(order_sn)
            elif state != 'CLOSED':
                db.session.rollback()
                return jsonify({'message': '微信支付状态未确认，暂不能取消订单'}), 409
    except (WeChatPayError, ValueError) as exc:
        db.session.rollback()
        current_app.logger.error('取消订单前微信支付核对失败: %s: %s', order_sn, exc)
        return jsonify({'message': '微信支付状态核对失败，订单未取消，请稍后重试'}), 503

    for item in order.items:
        product = db.session.get(Product, item.product_id)
        if product and product.stock:
            product.stock.lock_stock = max(0, (product.stock.lock_stock or 0) - item.quantity)

    restore_supplier_order_ingredient_stock(order)

    for so in order.supplier_orders:
        if so.status in [10, 20]:
            so.status = 40

    order.order_status = 60
    db.session.commit()
    return jsonify({'message': '订单已取消'})


