import json
import re
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from flask import Blueprint, request, jsonify, current_app
from decimal import Decimal, ROUND_CEILING
from datetime import datetime, timezone, timedelta
from pathlib import Path
from uuid import uuid4
from extensions import db
from business_time import format_business_time
from product_features import normalize_text, product_feature_payload, serialize_processing_options
from promotions import apply_flash_payload, flash_payload
from delivery_pricing import delivery_rule_payload, delivery_rule_values
from status_utils import (
    display_order_status,
    get_order_status_text,
    manual_refund_status_text,
    get_supplier_order_status_text,
    has_refund_hold,
    latest_manual_refund,
    serialize_manual_refund,
    supplier_order_block_reason,
    supplier_order_matches_filter,
    sync_order_status_after_supplier_update,
)
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import or_
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash
from auth import issue_token, require_admin

from supplier_helpers import (
    serialize_supplier_service_zones,
    serialize_supplier_supply_categories,
    set_supplier_service_zones,
    set_supplier_supply_categories,
    validate_supplier_zone,
)

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


def normalize_pushplus_topic(value):
    if value is None or value == '':
        return None
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', value.strip()):
        raise ValueError('PushPlus 群组编码只能使用字母、数字、下划线或短横线，最多 80 字符')
    return value.strip()


@admin_bp.route('/pushplus/templates', methods=['GET'])
def get_pushplus_templates():
    from pushplus_templates import PLACEHOLDERS, template_rows

    return jsonify({'templates': template_rows(), 'placeholders': sorted(PLACEHOLDERS)}), 200


@admin_bp.route('/pushplus/templates/<kind>', methods=['PUT', 'DELETE'])
def update_pushplus_template(kind):
    from models import SupplierPushTemplate
    from pushplus_templates import NOTICE_KINDS, validate_template

    if kind not in NOTICE_KINDS:
        return jsonify({'message': '未知的通知类型'}), 404
    row = db.session.get(SupplierPushTemplate, kind)
    if request.method == 'DELETE':
        if row:
            db.session.delete(row)
            db.session.commit()
        return jsonify({'message': '已恢复默认内容'}), 200

    data = request.get_json(silent=True) or {}
    try:
        content = validate_template(kind, data.get('content'))
    except ValueError as exc:
        return jsonify({'message': str(exc)}), 400
    if row is None:
        db.session.add(SupplierPushTemplate(kind=kind, content=content))
    else:
        row.content = content
    db.session.commit()
    return jsonify({'message': '已保存，后续生成的通知将使用新内容'}), 200


@admin_bp.before_request
def authenticate_admin():
    if request.endpoint == 'admin.admin_login':
        return None
    admin_error = require_admin()
    if admin_error is None:
        return None
    # Previously published mini-programs still request this admin URL for public categories.
    if request.endpoint == 'admin.get_categories' and request.method == 'GET':
        from client_routes import authenticate_client, get_categories as get_public_categories

        if authenticate_client() is None:
            return get_public_categories()
    return admin_error


@admin_bp.route('/auth/login', methods=['POST'])
def admin_login():
    password_hash = current_app.config.get('ADMIN_PASSWORD_HASH')
    password = (request.get_json(silent=True) or {}).get('password')
    if not password_hash or not isinstance(password, str) or not password.strip() or not check_password_hash(password_hash, password):
        return jsonify({'message': '账号或密码错误'}), 401
    return jsonify({'token': issue_token('admin', 1, password_hash)})

ALLOWED_PRODUCT_IMAGE_EXTENSIONS = {'jpg', 'jpeg', 'png', 'webp'}
PRODUCT_IMAGE_MAX_SIDE = 1200
PRODUCT_IMAGE_THUMB_SIDE = 600
PRODUCT_IMAGE_QUALITY = 82
BUSINESS_TZ = timezone(timedelta(hours=8))


def get_public_upload_url(relative_path):
    base_url = (current_app.config.get('PUBLIC_BASE_URL') or request.host_url.rstrip('/')).rstrip('/')
    return f"{base_url}/{relative_path.lstrip('/')}"


def get_tencent_map_js_key():
    return (current_app.config.get('TENCENT_MAP_JS_KEY') or '').strip()


def get_tencent_map_server_key():
    return (current_app.config.get('TENCENT_MAP_SERVER_KEY') or '').strip()


def request_tencent_map_api(path, params, accept_statuses=(0,)):
    key = get_tencent_map_server_key()
    if not key:
        return None, ({'message': '请先在服务器环境变量 TENCENT_MAP_SERVER_KEY 配置腾讯地图 WebService Key'}, 400)

    query = dict(params)
    query['key'] = key
    url = f"https://apis.map.qq.com{path}?{urlencode(query)}"
    try:
        with urlopen(url, timeout=8) as response:
            payload = json.loads(response.read().decode('utf-8'))
    except (URLError, TimeoutError, ValueError, OSError):
        return None, ({'message': '腾讯地图服务暂时不可用，请稍后再试'}, 502)

    if accept_statuses is not None and payload.get('status') not in accept_statuses:
        return None, ({'message': payload.get('message') or '腾讯地图解析失败'}, 400)
    return payload, None


def get_tencent_payload_message(payload):
    if not payload:
        return None
    return payload.get('message') or payload.get('msg')


def format_tencent_place_result(item, keyword):
    location = item.get('location') or {}
    if location.get('lng') is None or location.get('lat') is None:
        return None
    return {
        'id': item.get('id'),
        'title': item.get('title') or keyword,
        'address': item.get('address') or item.get('title') or keyword,
        'lng': location.get('lng'),
        'lat': location.get('lat'),
        'province': item.get('province'),
        'city': item.get('city'),
        'district': item.get('district'),
        'category': item.get('category'),
        'source': 'place_suggestion'
    }


def collect_tencent_place_results(keyword, region=None, limit=10):
    attempts = []
    if region:
        attempts.append({'keyword': keyword, 'region': region})
    attempts.append({'keyword': keyword})

    results = []
    seen = set()
    last_message = None
    for params in attempts:
        payload, error = request_tencent_map_api('/ws/place/v1/suggestion', params, accept_statuses=None)
        if error:
            body, _ = error
            last_message = body.get('message')
            continue
        if payload.get('status') != 0:
            last_message = get_tencent_payload_message(payload)
            continue
        for item in payload.get('data') or []:
            result = format_tencent_place_result(item, keyword)
            if not result:
                continue
            dedupe_key = (
                result.get('title'),
                result.get('address'),
                str(result.get('lng')),
                str(result.get('lat'))
            )
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            results.append(result)
            if len(results) >= limit:
                return results, None
    return results, last_message


def map_search_response(results):
    primary = dict(results[0])
    primary['results'] = results
    primary['count'] = len(results)
    return jsonify(primary), 200

@admin_bp.route('/map/config', methods=['GET'])
def get_map_config():
    key = get_tencent_map_js_key()
    return jsonify({
        'enabled': bool(key),
        'key': key,
        'server_geocoder_enabled': bool(get_tencent_map_server_key())
    }), 200


@admin_bp.route('/map/geocode', methods=['GET'])
def geocode_map_address():
    address = (request.args.get('address') or '').strip()
    region = (request.args.get('region') or '').strip()
    if not address:
        return jsonify({'message': '请输入要搜索的地址'}), 400

    place_results, place_message = collect_tencent_place_results(address, region or None)
    if place_results:
        return map_search_response(place_results)

    params = {'address': address}
    if region:
        params['region'] = region
    payload, error = request_tencent_map_api('/ws/geocoder/v1/', params, accept_statuses=None)
    if error:
        body, status = error
        return jsonify(body), status

    if payload.get('status') != 0:
        message = get_tencent_payload_message(payload)
        if place_message and '达到上限' in place_message:
            message = place_message
        elif not message:
            message = place_message
        if message and '达到上限' in message:
            message = '腾讯地图服务端 Key 的相关接口额度不足，请在额度管理里给“关键词输入提示/地址解析”分配额度'
        else:
            message = '没有找到有效坐标，请输入“城市 + 小区/门店名”，或直接点击地图选点'
        return jsonify({'message': message}), 400

    result = payload.get('result') or {}
    location = result.get('location') or {}
    if location.get('lng') is None or location.get('lat') is None:
        return jsonify({'message': '没有解析到有效坐标，请换一个更完整的地址'}), 400

    geocode_result = {
        'title': result.get('title') or address,
        'address': result.get('address') or address,
        'lng': location.get('lng'),
        'lat': location.get('lat'),
        'province': (result.get('address_components') or {}).get('province'),
        'city': (result.get('address_components') or {}).get('city'),
        'district': (result.get('address_components') or {}).get('district'),
        'reliability': result.get('reliability'),
        'similarity': result.get('similarity'),
        'source': 'geocoder'
    }
    return map_search_response([geocode_result])

@admin_bp.route('/map/reverse-geocode', methods=['GET'])
def reverse_geocode_map_location():
    lat = request.args.get('lat')
    lng = request.args.get('lng')
    if not lat or not lng:
        return jsonify({'message': '缺少坐标参数'}), 400

    payload, error = request_tencent_map_api('/ws/geocoder/v1/', {'location': f'{lat},{lng}'})
    if error:
        body, status = error
        return jsonify(body), status

    result = payload.get('result') or {}
    component = result.get('address_component') or {}
    return jsonify({
        'address': result.get('address'),
        'formatted_address': (result.get('formatted_addresses') or {}).get('recommend') or result.get('address'),
        'province': component.get('province'),
        'city': component.get('city'),
        'district': component.get('district')
    }), 200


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


def money(value):
    return value if value is not None else Decimal('0')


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


def get_order_supplier_cost(order):
    return sum((get_supplier_order_total(supplier_order) for supplier_order in order.supplier_orders), Decimal('0'))

def get_price_request_status_text(status):
    return {
        10: '待审核',
        20: '已通过',
        30: '已驳回'
    }.get(status, '未知')


def serialize_ingredient_price_request(request_item):
    if not request_item:
        return None
    return {
        'id': request_item.id,
        'ingredient_id': request_item.ingredient_id,
        'ingredient_name': request_item.ingredient.name if request_item.ingredient else None,
        'supplier_id': request_item.supplier_id,
        'supplier_name': request_item.supplier.name if request_item.supplier else None,
        'old_price': str(request_item.old_price) if request_item.old_price is not None else None,
        'requested_price': str(request_item.requested_price) if request_item.requested_price is not None else None,
        'status': request_item.status,
        'status_text': get_price_request_status_text(request_item.status),
        'remark': request_item.remark,
        'created_at': request_item.created_at.strftime('%Y-%m-%d %H:%M:%S') if request_item.created_at else None,
        'reviewed_at': request_item.reviewed_at.strftime('%Y-%m-%d %H:%M:%S') if request_item.reviewed_at else None,
        'updated_at': request_item.updated_at.strftime('%Y-%m-%d %H:%M:%S') if request_item.updated_at else None
    }


def get_pending_ingredient_price_request(ingredient_id):
    from models import IngredientPriceChangeRequest
    return IngredientPriceChangeRequest.query.filter_by(
        ingredient_id=ingredient_id,
        status=10
    ).order_by(IngredientPriceChangeRequest.created_at.desc()).first()


def serialize_admin_ingredient(ing):
    from supply_specials import special_payload
    pending_request = get_pending_ingredient_price_request(ing.id)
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
        **special_payload(ing),
        'stock': ing.stock,
        'is_active': ing.is_active,
        'pending_price_request': serialize_ingredient_price_request(pending_request),
        'created_at': ing.created_at.strftime('%Y-%m-%d %H:%M:%S') if ing.created_at else None
    }

# ==================== 供应商管理 ====================

@admin_bp.route('/suppliers', methods=['POST'])
def create_supplier():
    from models import Supplier
    data = request.get_json()
    if not data:
        return jsonify({"message": "Invalid request body"}), 400

    name = data.get('name')
    username = data.get('username')
    password = data.get('password')

    if not all([name, username, password]):
        return jsonify({"message": "请填写供应商名称、登录账号和密码"}), 400

    if Supplier.query.filter_by(username=username).first():
        return jsonify({"message": "供应商登录账号已存在，请换一个账号"}), 409

    supplier = Supplier(
        name=name,
        contact_person=data.get('contact_person'),
        phone=data.get('phone'),
        username=username,
        password=generate_password_hash(password, method='pbkdf2:sha256:600000'),
        is_active=data.get('is_active', True)
    )
    try:
        supplier.pushplus_topic = normalize_pushplus_topic(data.get('pushplus_topic'))
    except ValueError as exc:
        return jsonify({'message': str(exc)}), 400
    if supplier.pushplus_topic and Supplier.query.filter_by(pushplus_topic=supplier.pushplus_topic).first():
        return jsonify({'message': '该 PushPlus 群组已分配给其他供应商'}), 409
    db.session.add(supplier)
    try:
        set_supplier_service_zones(supplier, data.get('service_zone_ids'))
        set_supplier_supply_categories(supplier, data.get('supply_category_ids'))
    except ValueError as exc:
        return jsonify({"message": str(exc)}), 400
    try:
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        if 'pushplus_topic' in str(exc.orig).lower():
            return jsonify({'message': '该 PushPlus 群组已分配给其他供应商'}), 409
        if 'username' not in str(exc.orig).lower():
            raise
        return jsonify({"message": "供应商登录账号已存在，请换一个账号"}), 409
    return jsonify({"message": "Supplier created successfully", "id": supplier.id}), 201

@admin_bp.route('/suppliers', methods=['GET'])
def get_suppliers():
    from models import Supplier
    suppliers = Supplier.query.filter_by(is_deleted=False).order_by(Supplier.created_at.desc()).all()
    output = []
    for supplier in suppliers:
        zone_payload = serialize_supplier_service_zones(supplier)
        category_payload = serialize_supplier_supply_categories(supplier)
        output.append({
            'id': supplier.id,
            'name': supplier.name,
            'contact_person': supplier.contact_person,
            'phone': supplier.phone,
            'username': supplier.username,
            'pushplus_topic': supplier.pushplus_topic,
            'is_active': supplier.is_active,
            'created_at': supplier.created_at.strftime('%Y-%m-%d %H:%M:%S'),
            **zone_payload,
            **category_payload
        })
    return jsonify({"suppliers": output}), 200

@admin_bp.route('/suppliers/<int:supplier_id>', methods=['GET'])
def get_supplier(supplier_id):
    from models import Supplier
    supplier = Supplier.query.filter_by(id=supplier_id, is_deleted=False).first_or_404()
    zone_payload = serialize_supplier_service_zones(supplier)
    category_payload = serialize_supplier_supply_categories(supplier)
    return jsonify({
        'id': supplier.id,
        'name': supplier.name,
        'contact_person': supplier.contact_person,
        'phone': supplier.phone,
        'username': supplier.username,
        'pushplus_topic': supplier.pushplus_topic,
        'is_active': supplier.is_active,
        'created_at': supplier.created_at.strftime('%Y-%m-%d %H:%M:%S'),
        **zone_payload,
        **category_payload
    }), 200

@admin_bp.route('/suppliers/<int:supplier_id>', methods=['PUT'])
def update_supplier(supplier_id):
    from models import Supplier
    supplier = Supplier.query.filter_by(id=supplier_id, is_deleted=False).first_or_404()
    data = request.get_json()

    supplier.name = data.get('name', supplier.name)
    supplier.contact_person = data.get('contact_person', supplier.contact_person)
    supplier.phone = data.get('phone', supplier.phone)
    supplier.is_active = data.get('is_active', supplier.is_active)
    if 'pushplus_topic' in data:
        try:
            next_pushplus_topic = normalize_pushplus_topic(data['pushplus_topic'])
        except ValueError as exc:
            return jsonify({'message': str(exc)}), 400
        if next_pushplus_topic and Supplier.query.filter(
                Supplier.pushplus_topic == next_pushplus_topic, Supplier.id != supplier_id).first():
            return jsonify({'message': '该 PushPlus 群组已分配给其他供应商'}), 409
        supplier.pushplus_topic = next_pushplus_topic
    if 'password' in data and data['password']:
        supplier.password = generate_password_hash(data['password'], method='pbkdf2:sha256:600000')
    
    if 'username' in data:
        existing = Supplier.query.filter(
            Supplier.username == data['username'],
            Supplier.id != supplier_id
        ).first()
        if existing:
            return jsonify({"message": "供应商登录账号已存在，请换一个账号"}), 409
        supplier.username = data['username']

    if 'service_zone_ids' in data:
        try:
            set_supplier_service_zones(supplier, data.get('service_zone_ids'))
        except ValueError as exc:
            return jsonify({"message": str(exc)}), 400
    if 'supply_category_ids' in data:
        try:
            set_supplier_supply_categories(supplier, data.get('supply_category_ids'))
        except ValueError as exc:
            return jsonify({"message": str(exc)}), 400
        
    try:
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        if 'pushplus_topic' in str(exc.orig).lower():
            return jsonify({'message': '该 PushPlus 群组已分配给其他供应商'}), 409
        if 'username' not in str(exc.orig).lower():
            raise
        return jsonify({"message": "供应商登录账号已存在，请换一个账号"}), 409
    return jsonify({"message": "Supplier updated successfully"}), 200

@admin_bp.route('/suppliers/<int:supplier_id>', methods=['DELETE'])
def delete_supplier(supplier_id):
    from models import Supplier, Ingredient, IngredientPriceChangeRequest, SupplierOrder
    supplier = Supplier.query.filter_by(id=supplier_id, is_deleted=False).first_or_404()

    pending_count = SupplierOrder.query.filter(
        SupplierOrder.supplier_id == supplier_id,
        SupplierOrder.status.in_([10, 20])
    ).count()
    if pending_count > 0:
        return jsonify({
            "message": f"该供应商还有 {pending_count} 个待备货/备货中的备货单，请先处理完成或取消后再删除。",
            "pending_supplier_orders": pending_count
        }), 400

    linked_counts = {
        'ingredients': Ingredient.query.filter_by(supplier_id=supplier_id).count(),
        'price_requests': IngredientPriceChangeRequest.query.filter_by(supplier_id=supplier_id).count(),
        'supplier_orders': SupplierOrder.query.filter_by(supplier_id=supplier_id).count()
    }
    has_history = any(count > 0 for count in linked_counts.values())

    if has_history:
        disabled_ingredients = Ingredient.query.filter_by(supplier_id=supplier_id, is_active=True).update(
            {'is_active': False},
            synchronize_session=False
        )
        supplier.service_zones = []
        supplier.is_active = False
        supplier.pushplus_topic = None
        supplier.is_deleted = True
        supplier.deleted_at = datetime.utcnow()
        supplier.username = f"deleted_{supplier.id}_{int(supplier.deleted_at.timestamp())}"
        db.session.commit()
        return jsonify({
            "message": "供应商已删除，历史订单和备货单会继续保留该供应商名称；名下原料已停用，后续订单不会再分配给它。",
            "action": "deleted_with_history",
            "disabled_ingredients": disabled_ingredients,
            "linked_counts": linked_counts
        }), 200

    db.session.delete(supplier)
    db.session.commit()
    return jsonify({"message": "供应商已删除", "action": "deleted"}), 200
# ==================== 原料管理 ====================

@admin_bp.route('/ingredients', methods=['POST'])
def create_ingredient():
    from models import Ingredient, Supplier
    data = request.get_json()
    if not data:
        return jsonify({"message": "Invalid request body"}), 400

    name = data.get('name')
    supplier_id = data.get('supplier_id')
    zone_id = data.get('zone_id') or None
    if not all([name, supplier_id]):
        return jsonify({"message": "Name and supplier are required"}), 400

    try:
        supplier_id = int(supplier_id)
        zone_id = int(zone_id) if zone_id is not None else None
    except (TypeError, ValueError):
        return jsonify({"message": "供应商或配送区域格式不正确"}), 400

    supplier = Supplier.query.get_or_404(supplier_id)
    zone_error = validate_supplier_zone(supplier, zone_id)
    if zone_error:
        return jsonify({"message": zone_error}), 400

    ingredient = Ingredient(
        name=name,
        unit=data.get('unit', '斤'),
        category_id=data.get('category_id'),
        supplier_id=supplier_id,
        zone_id=zone_id,
        price=Decimal(str(data.get('price'))) if data.get('price') is not None else None,
        stock=data.get('stock', 0),
        is_active=data.get('is_active', True)
    )
    db.session.add(ingredient)
    db.session.commit()
    return jsonify({"message": "Ingredient created successfully", "id": ingredient.id}), 201

@admin_bp.route('/ingredients', methods=['GET'])
def get_ingredients():
    from models import Ingredient, Supplier, Category, DeliveryZone
    supplier_id = request.args.get('supplier_id')
    zone_id_filter = request.args.get('zone_id')
    is_active = request.args.get('is_active')
    keyword = (request.args.get('q') or '').strip()
    
    query = Ingredient.query
    if supplier_id:
        query = query.filter_by(supplier_id=int(supplier_id))
    if zone_id_filter:
        if zone_id_filter == 'global':
            query = query.filter(Ingredient.zone_id.is_(None))
        elif zone_id_filter.isdigit():
            query = query.filter_by(zone_id=int(zone_id_filter))
    if is_active is not None:
        query = query.filter_by(is_active=is_active.lower() == 'true')
    if keyword:
        like = f"%{keyword}%"
        query = query.outerjoin(Supplier, Ingredient.supplier_id == Supplier.id) \
            .outerjoin(Category, Ingredient.category_id == Category.id) \
            .outerjoin(DeliveryZone, Ingredient.zone_id == DeliveryZone.id) \
            .filter(or_(
                Ingredient.name.ilike(like),
                Supplier.name.ilike(like),
                Category.name.ilike(like),
                DeliveryZone.zone_name.ilike(like)
            ))
    
    ingredients = query.order_by(Ingredient.created_at.desc()).all()
    return jsonify({"ingredients": [serialize_admin_ingredient(ing) for ing in ingredients]}), 200
@admin_bp.route('/ingredients/batch', methods=['DELETE'])
def batch_delete_ingredients():
    from models import Ingredient
    data = request.get_json()
    ids = data.get('ids') if data else None
    if not ids:
        return jsonify({"message": "请选择要删除的原料"}), 400

    try:
        ids = [int(item) for item in ids]
    except (TypeError, ValueError):
        return jsonify({"message": "原料ID格式不正确"}), 400

    ingredients = Ingredient.query.filter(Ingredient.id.in_(ids)).all()
    for ing in ingredients:
        ing.is_active = False

    db.session.commit()
    return jsonify({
        "message": "Ingredients disabled successfully",
        "count": len(ingredients)
    }), 200

@admin_bp.route('/ingredients/<int:ingredient_id>', methods=['GET'])
def get_ingredient(ingredient_id):
    from models import Ingredient
    ing = Ingredient.query.get_or_404(ingredient_id)
    return jsonify(serialize_admin_ingredient(ing)), 200
@admin_bp.route('/ingredients/<int:ingredient_id>', methods=['PUT'])
def update_ingredient(ingredient_id):
    from models import Ingredient, Supplier
    ing = Ingredient.query.get_or_404(ingredient_id)
    data = request.get_json()

    next_supplier_id = data.get('supplier_id', ing.supplier_id)
    next_zone_id = data.get('zone_id', ing.zone_id) if 'zone_id' in data else ing.zone_id
    next_zone_id = next_zone_id or None
    try:
        next_supplier_id = int(next_supplier_id)
        next_zone_id = int(next_zone_id) if next_zone_id is not None else None
    except (TypeError, ValueError):
        return jsonify({"message": "供应商或配送区域格式不正确"}), 400

    supplier = Supplier.query.get_or_404(next_supplier_id)
    zone_error = validate_supplier_zone(supplier, next_zone_id)
    if zone_error:
        return jsonify({"message": zone_error}), 400

    ing.name = data.get('name', ing.name)
    ing.unit = data.get('unit', ing.unit)
    ing.category_id = data.get('category_id', ing.category_id)
    ing.supplier_id = next_supplier_id
    ing.zone_id = next_zone_id
    if 'price' in data:
        ing.price = Decimal(str(data['price'])) if data['price'] is not None else None
    ing.stock = data.get('stock', ing.stock)
    ing.is_active = data.get('is_active', ing.is_active)
    
    db.session.commit()
    return jsonify({"message": "Ingredient updated successfully"}), 200

@admin_bp.route('/ingredients/<int:ingredient_id>', methods=['DELETE'])
def delete_ingredient(ingredient_id):
    from models import Ingredient
    ing = Ingredient.query.get_or_404(ingredient_id)
    ing.is_active = False
    db.session.commit()
    return jsonify({"message": "Ingredient disabled successfully"}), 200


@admin_bp.route('/ingredients/<int:ingredient_id>/special', methods=['PUT', 'DELETE'])
def ingredient_supply_special(ingredient_id):
    from datetime import datetime, timezone
    from decimal import InvalidOperation
    from models import Ingredient
    from supply_specials import special_payload, utc_now

    ingredient = Ingredient.query.filter_by(id=ingredient_id).with_for_update().first_or_404()
    if request.method == 'DELETE':
        ingredient.special_price = None
        ingredient.special_supplier_id = None
        ingredient.special_start_at = None
        ingredient.special_end_at = None
        ingredient.special_quantity_limit = None
        ingredient.special_used_quantity = Decimal('0')
        db.session.commit()
        return jsonify({'message': '特价供货已取消'}), 200

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'message': '请求内容无效'}), 400
    try:
        price = Decimal(str(data.get('price')))
        limit = (Decimal(str(data['quantity_limit']))
                 if data.get('quantity_limit') not in (None, '') else None)
        def parse_time(value):
            if value in (None, ''):
                return None
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                raise ValueError('时间必须包含时区')
            return parsed.astimezone(timezone.utc).replace(tzinfo=None)
        start = parse_time(data.get('start_at')) or utc_now()
        end = parse_time(data.get('end_at'))
    except (InvalidOperation, ValueError, TypeError, AttributeError):
        return jsonify({'message': '特价、数量或时间格式不正确'}), 400
    if not ingredient.is_active or ingredient.price is None:
        return jsonify({'message': '请先启用原料并设置常规供货价'}), 400
    if not price.is_finite() or price <= 0 or price > Decimal('99999999.99') or price >= ingredient.price or price.as_tuple().exponent < -2:
        return jsonify({'message': '特价须低于常规价，且最多两位小数'}), 400
    if limit is not None and (not limit.is_finite() or limit <= 0 or limit > Decimal('99999999.99') or limit.as_tuple().exponent < -2):
        return jsonify({'message': '限量须大于 0，且最多两位小数'}), 400
    if end is None and limit is None:
        return jsonify({'message': '请设置结束时间或特价供货数量'}), 400
    if end is not None and (end <= start or end <= utc_now()):
        return jsonify({'message': '结束时间必须晚于开始时间和当前时间'}), 400

    ingredient.special_price = price
    ingredient.special_supplier_id = ingredient.supplier_id
    ingredient.special_start_at = start
    ingredient.special_end_at = end
    ingredient.special_quantity_limit = limit
    ingredient.special_used_quantity = Decimal('0')
    db.session.commit()
    return jsonify({'message': '特价供货已保存', 'special': special_payload(ingredient)}), 200

# ==================== 原料价格审核 ====================

@admin_bp.route('/ingredient-price-requests', methods=['GET'])
def get_ingredient_price_requests():
    from models import IngredientPriceChangeRequest, Ingredient, Supplier
    status_filter = (request.args.get('status') or 'pending').strip().lower()
    keyword = (request.args.get('q') or '').strip()

    query = IngredientPriceChangeRequest.query
    if status_filter != 'all':
        status_map = {
            'pending': 10,
            'approved': 20,
            'rejected': 30,
            '10': 10,
            '20': 20,
            '30': 30
        }
        status_value = status_map.get(status_filter)
        if status_value is None:
            return jsonify({"message": "审核状态不正确"}), 400
        query = query.filter_by(status=status_value)

    if keyword:
        like = f"%{keyword}%"
        query = query.join(Ingredient, IngredientPriceChangeRequest.ingredient_id == Ingredient.id) \
            .join(Supplier, IngredientPriceChangeRequest.supplier_id == Supplier.id) \
            .filter(or_(
                Ingredient.name.ilike(like),
                Supplier.name.ilike(like)
            ))

    requests = query.order_by(IngredientPriceChangeRequest.created_at.desc()).all()
    summary = {
        'pending_count': IngredientPriceChangeRequest.query.filter_by(status=10).count(),
        'approved_count': IngredientPriceChangeRequest.query.filter_by(status=20).count(),
        'rejected_count': IngredientPriceChangeRequest.query.filter_by(status=30).count()
    }
    return jsonify({
        "requests": [serialize_ingredient_price_request(item) for item in requests],
        "summary": summary
    }), 200


@admin_bp.route('/ingredient-price-requests/<int:request_id>/review', methods=['PUT'])
def review_ingredient_price_request(request_id):
    from models import IngredientPriceChangeRequest
    request_item = IngredientPriceChangeRequest.query.get_or_404(request_id)
    data = request.get_json() or {}
    action = (data.get('action') or '').strip().lower()

    if request_item.status != 10:
        return jsonify({"message": "该价格申请已经审核过，不能重复处理"}), 400

    if action in ['approve', 'approved']:
        request_item.status = 20
        if request_item.ingredient:
            request_item.ingredient.price = request_item.requested_price
        message = '价格申请已通过，新价格已生效'
    elif action in ['reject', 'rejected']:
        request_item.status = 30
        message = '价格申请已驳回，原价格保持不变'
    else:
        return jsonify({"message": "请传入 approve 或 reject"}), 400

    request_item.remark = data.get('remark') or None
    request_item.reviewed_at = datetime.utcnow()
    db.session.commit()

    return jsonify({
        "message": message,
        "request": serialize_ingredient_price_request(request_item)
    }), 200
# ==================== 成品-原料关联管理 ====================

@admin_bp.route('/products/<int:product_id>/ingredients', methods=['POST'])
def add_product_ingredient(product_id):
    from models import ProductIngredient, Product, Ingredient, Supplier
    data = request.get_json()
    if not data:
        return jsonify({"message": "Invalid request body"}), 400
    
    product = Product.query.get_or_404(product_id)
    ingredient_id = data.get('ingredient_id')
    ingredient_name = (data.get('ingredient_name') or '').strip()
    supplier_id = data.get('supplier_id')
    zone_id = data.get('zone_id')
    supplier_name = (data.get('supplier_name') or '').strip()
    quantity_needed = data.get('quantity_needed')
    
    if not quantity_needed:
        return jsonify({"message": "请填写所需数量"}), 400
    
    if ingredient_id:
        ingredient = Ingredient.query.get_or_404(ingredient_id)
        if not ingredient.is_active:
            return jsonify({"message": "原料已停用"}), 400
        zone_error = validate_supplier_zone(ingredient.supplier, ingredient.zone_id)
        if zone_error:
            return jsonify({"message": zone_error}), 400
        if zone_id == 'global' and ingredient.zone_id is not None:
            return jsonify({"message": "请选择通用区域原料"}), 400
        if zone_id and str(zone_id).isdigit() and ingredient.zone_id != int(zone_id):
            return jsonify({"message": "请选择当前配送区域下的原料"}), 400
        ingredient_id = ingredient.id
    else:
        if not ingredient_name:
            return jsonify({"message": "请输入原料名称"}), 400

        if supplier_id:
            supplier = Supplier.query.get_or_404(int(supplier_id))
            requested_zone_id = int(zone_id) if zone_id and str(zone_id).isdigit() else None
            zone_error = validate_supplier_zone(supplier, requested_zone_id)
            if zone_error:
                return jsonify({"message": zone_error}), 400
        elif not supplier_name:
            return jsonify({"message": "请选择供应商"}), 400

        query = Ingredient.query.filter(
            Ingredient.name == ingredient_name,
            Ingredient.is_active == True
        )
        if supplier_id:
            query = query.filter(Ingredient.supplier_id == int(supplier_id))
        if zone_id == 'global':
            query = query.filter(Ingredient.zone_id.is_(None))
        elif zone_id and str(zone_id).isdigit():
            query = query.filter(Ingredient.zone_id == int(zone_id))
        if supplier_name:
            query = query.join(Supplier).filter(Supplier.name == supplier_name)

        matches = query.order_by(Ingredient.id.asc()).limit(2).all()
        if not matches:
            return jsonify({"message": "未找到该供应商下的原料，请先在原料管理中添加并设置价格"}), 404
        if len(matches) > 1:
            return jsonify({"message": "该供应商下存在多个同名原料，请先整理原料数据"}), 409

        ingredient = matches[0]
        zone_error = validate_supplier_zone(ingredient.supplier, ingredient.zone_id)
        if zone_error:
            return jsonify({"message": zone_error}), 400
        ingredient_id = ingredient.id
    
    existing = ProductIngredient.query.filter_by(
        product_id=product_id,
        ingredient_id=ingredient_id
    ).first()
    if existing:
        existing.quantity_needed = Decimal(str(quantity_needed))
    else:
        new_relation = ProductIngredient(
            product_id=product_id,
            ingredient_id=ingredient_id,
            quantity_needed=Decimal(str(quantity_needed))
        )
        db.session.add(new_relation)
    
    db.session.commit()
    return jsonify({"message": "Ingredient added to product successfully"}), 201

@admin_bp.route('/products/<int:product_id>/ingredients', methods=['GET'])
def get_product_ingredients(product_id):
    from models import ProductIngredient, Product
    product = Product.query.get_or_404(product_id)
    output = []
    for rel in product.ingredients:
        output.append({
            'id': rel.id,
            'product_id': rel.product_id,
            'ingredient_id': rel.ingredient_id,
            'ingredient_name': rel.ingredient.name if rel.ingredient else None,
            'ingredient_unit': rel.ingredient.unit if rel.ingredient else '斤',
            'supplier_id': rel.ingredient.supplier_id if rel.ingredient else None,
            'supplier_name': rel.ingredient.supplier.name if (rel.ingredient and rel.ingredient.supplier) else None,
            'ingredient_zone_id': rel.ingredient.zone_id if rel.ingredient else None,
            'ingredient_zone_name': rel.ingredient.zone.zone_name if (rel.ingredient and rel.ingredient.zone) else None,
            'ingredient_price': str(rel.ingredient.price) if (rel.ingredient and rel.ingredient.price is not None) else None,
            'quantity_needed': str(rel.quantity_needed)
        })
    return jsonify({"ingredients": output}), 200

@admin_bp.route('/products/<int:product_id>/ingredients/<int:relation_id>', methods=['DELETE'])
def delete_product_ingredient(product_id, relation_id):
    from models import ProductIngredient
    rel = ProductIngredient.query.filter_by(id=relation_id, product_id=product_id).first_or_404()
    db.session.delete(rel)
    db.session.commit()
    return jsonify({"message": "Ingredient removed from product successfully"}), 200

# ==================== 供应商备货单管理 ====================

@admin_bp.route('/supplier-orders', methods=['GET'])
def get_all_supplier_orders():
    from models import SupplierOrder, OrderMaster
    supplier_id = request.args.get('supplier_id')
    status_filter = request.args.get('status')
    zone_id_filter = request.args.get('zone_id')

    def apply_filters(query, include_status=True):
        if supplier_id:
            query = query.filter(SupplierOrder.supplier_id == int(supplier_id))
        if zone_id_filter:
            query = query.join(OrderMaster, SupplierOrder.order_sn == OrderMaster.order_sn)
            if zone_id_filter == 'unassigned':
                query = query.filter(OrderMaster.zone_id.is_(None))
            elif zone_id_filter.isdigit():
                query = query.filter(OrderMaster.zone_id == int(zone_id_filter))
        return query

    query = apply_filters(SupplierOrder.query)
    orders = [so for so in query.order_by(SupplierOrder.created_at.desc()).all()
              if supplier_order_matches_filter(so, status_filter)]
    summary_query = apply_filters(SupplierOrder.query, include_status=False)
    summary_orders = summary_query.all()
    today_orders = [so for so in summary_orders if so.status != 40 and not supplier_order_block_reason(so.order) and is_today(so.created_at)]
    supplier_totals = {}
    for so in today_orders:
        sid = so.supplier_id
        if sid not in supplier_totals:
            supplier_totals[sid] = {
                'supplier_id': sid,
                'supplier_name': get_supplier_order_supplier_name(so),
                'today_total_cost': Decimal('0')
            }
        supplier_totals[sid]['today_total_cost'] += get_supplier_order_total(so)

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
            'station_address': so.order.zone.station.address if (so.order and so.order.zone and so.order.zone.station) else None,
            'status': so.status,
            'status_text': status_text,
            'fulfillment_notice': block_reason,
            'can_prepare': not block_reason and so.status in (10, 20),
            'notes': so.notes,
            'items': items_output,
            'total_cost': str(get_supplier_order_total(so)),
            'created_at': format_business_time(so.created_at),
            'updated_at': so.updated_at.strftime('%Y-%m-%d %H:%M:%S')
        })

    summary = {
        'today_total_cost': str(sum((get_supplier_order_total(so) for so in today_orders), Decimal('0'))),
        'filtered_total_cost': str(sum((get_supplier_order_total(so) for so in orders), Decimal('0'))),
        'today_order_count': len(today_orders),
        'supplier_totals': [
            {
                'supplier_id': item['supplier_id'],
                'supplier_name': item['supplier_name'],
                'today_total_cost': str(item['today_total_cost'])
            }
            for item in supplier_totals.values()
        ]
    }
    return jsonify({"supplier_orders": output, "summary": summary}), 200

@admin_bp.route('/supplier-orders/<int:order_id>/status', methods=['PUT'])
def update_supplier_order_status(order_id):
    from models import OrderMaster, SupplierOrder
    so = SupplierOrder.query.get_or_404(order_id)
    order = OrderMaster.query.filter_by(order_sn=so.order_sn).populate_existing().with_for_update().first_or_404()
    data = request.get_json()
    
    try:
        new_status = int(data.get('status'))
    except (TypeError, ValueError):
        new_status = None
    if new_status not in [10, 20, 30, 40]:
        return jsonify({"message": "无效的备货单状态"}), 400
    if new_status != 40 and supplier_order_block_reason(order):
        return jsonify({'message': '订单未付款或正在售后处理，不能推进备货'}), 409
    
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

# ==================== 配送区域管理 ====================

@admin_bp.route('/delivery-rules-content', methods=['GET', 'PUT'])
def delivery_rules_content_settings():
    from delivery_rules_content import get_delivery_rules_intro
    from models import DeliveryRulesContent

    if request.method == 'GET':
        return jsonify({'intro': get_delivery_rules_intro()}), 200

    data = request.get_json(silent=True)
    intro = data.get('intro') if isinstance(data, dict) else None
    if not isinstance(intro, str) or len(intro) > 1000:
        return jsonify({'message': '页面说明最多 1000 字'}), 400
    row = db.session.get(DeliveryRulesContent, 1)
    if row is None:
        row = DeliveryRulesContent(id=1, intro=intro.strip())
        db.session.add(row)
    else:
        row.intro = intro.strip()
    db.session.commit()
    return jsonify({'intro': row.intro}), 200

@admin_bp.route('/delivery-schedule', methods=['GET', 'PUT'])
def delivery_schedule_settings():
    from models import DeliverySchedule
    from delivery_schedule import (current_schedule, daytime_slots, schedule_payload,
                                   validate_schedule, validate_slot_settings)

    schedule = current_schedule()
    if request.method == 'GET':
        return jsonify(schedule_payload(schedule)), 200

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get('enabled'), bool):
        return jsonify({'message': '请明确设置是否启用截单规则'}), 400
    if data['enabled']:
        try:
            values = validate_schedule(data)
            if 'slot_selection_enabled' in data:
                values.update(validate_slot_settings(data, values))
            elif schedule and schedule.slot_selection_enabled:
                validate_slot_settings({
                    'slot_selection_enabled': True,
                    'lead_minutes': schedule.lead_minutes,
                    'morning_capacity': schedule.morning_capacity,
                    'daytime_slots': daytime_slots(schedule),
                }, values)
        except ValueError as exc:
            return jsonify({'message': str(exc)}), 400
    else:
        values = None

    if not schedule:
        if not values:
            return jsonify({'enabled': False}), 200
        schedule = DeliverySchedule(id=1, **values)
        db.session.add(schedule)
    elif values:
        for key, value in values.items():
            setattr(schedule, key, value)
    schedule.is_enabled = data['enabled']
    db.session.commit()
    return jsonify(schedule_payload(schedule)), 200

@admin_bp.route('/delivery-zones', methods=['POST'])
def create_delivery_zone():
    from models import DeliveryZone
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data:
        return jsonify({"message": "Invalid request body"}), 400

    zone_name = data.get('zone_name')
    center_lng = data.get('center_lng')
    center_lat = data.get('center_lat')
    radius = data.get('radius', 3000)
    delivery_time = data.get('delivery_time', '30分钟')
    merchant_username = data.get('merchant_username')
    merchant_password = data.get('merchant_password')

    if not all([zone_name, center_lng, center_lat]):
        return jsonify({"message": "Missing required fields"}), 400

    try:
        minimum, delivery_fee, free_above, nearby_radius, radius = delivery_rule_values(data)
    except ValueError as exc:
        return jsonify({'message': str(exc)}), 400

    if merchant_username and DeliveryZone.query.filter_by(merchant_username=merchant_username).first():
        return jsonify({"message": "Merchant username already exists"}), 409

    new_zone = DeliveryZone(
        zone_name=zone_name,
        center_lng=center_lng,
        center_lat=center_lat,
        radius=radius,
        delivery_fee=delivery_fee,
        minimum_order_amount=minimum,
        free_delivery_threshold=free_above,
        nearby_free_radius=nearby_radius,
        delivery_time=delivery_time,
        merchant_username=merchant_username,
        merchant_password=merchant_password
    )
    db.session.add(new_zone)
    db.session.commit()
    return jsonify({"message": "Delivery zone created successfully", "id": new_zone.id}), 201

@admin_bp.route('/delivery-zones', methods=['GET'])
def get_delivery_zones():
    from models import DeliveryZone
    zones = DeliveryZone.query.all()
    output = []
    for zone in zones:
        output.append({
            'id': zone.id,
            'zone_name': zone.zone_name,
            'center_lng': str(zone.center_lng),
            'center_lat': str(zone.center_lat),
            'radius': zone.radius,
            **delivery_rule_payload(zone),
            'delivery_time': zone.delivery_time,
            'merchant_username': zone.merchant_username,
            'is_active': zone.is_active,
            'station_id': zone.station.id if zone.station else None,
            'station_name': zone.station.station_name if zone.station else None,
            'station_address': zone.station.address if zone.station else None
        })
    return jsonify({"zones": output}), 200

@admin_bp.route('/delivery-zones/<int:zone_id>', methods=['GET'])
def get_delivery_zone(zone_id):
    from models import DeliveryZone
    zone = DeliveryZone.query.get_or_404(zone_id)
    return jsonify({
        'id': zone.id,
        'zone_name': zone.zone_name,
        'center_lng': str(zone.center_lng),
        'center_lat': str(zone.center_lat),
        'radius': zone.radius,
        **delivery_rule_payload(zone),
        'delivery_time': zone.delivery_time,
        'merchant_username': zone.merchant_username,
        'is_active': zone.is_active,
        'station_id': zone.station.id if zone.station else None,
        'station_name': zone.station.station_name if zone.station else None,
        'station_address': zone.station.address if zone.station else None
    }), 200

@admin_bp.route('/delivery-zones/<int:zone_id>', methods=['PUT'])
def update_delivery_zone(zone_id):
    from models import DeliveryZone
    zone = DeliveryZone.query.get_or_404(zone_id)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'message': '无效请求'}), 400

    try:
        minimum, delivery_fee, free_above, nearby_radius, radius = delivery_rule_values(data, zone)
    except ValueError as exc:
        return jsonify({'message': str(exc)}), 400

    zone.zone_name = data.get('zone_name', zone.zone_name)
    if 'center_lng' in data:
        zone.center_lng = data['center_lng']
    if 'center_lat' in data:
        zone.center_lat = data['center_lat']
    zone.radius = radius
    zone.minimum_order_amount = minimum
    zone.delivery_fee = delivery_fee
    zone.free_delivery_threshold = free_above
    zone.nearby_free_radius = nearby_radius
    if 'delivery_time' in data:
        zone.delivery_time = data['delivery_time']
    if 'is_active' in data:
        zone.is_active = data['is_active']
    
    # 如果传了新密码，更新密码
    if 'merchant_password' in data and data['merchant_password']:
        zone.merchant_password = data['merchant_password']
    
    # 如果传了新的用户名，检查是否已被使用
    if 'merchant_username' in data:
        existing = DeliveryZone.query.filter(
            DeliveryZone.merchant_username == data['merchant_username'],
            DeliveryZone.id != zone_id
        ).first()
        if existing:
            return jsonify({"message": "Merchant username already exists"}), 409
        zone.merchant_username = data['merchant_username']
        
    db.session.commit()
    return jsonify({"message": "Delivery zone updated successfully"}), 200

@admin_bp.route('/delivery-zones/<int:zone_id>', methods=['DELETE'])
def delete_delivery_zone(zone_id):
    from models import DeliveryZone
    zone = DeliveryZone.query.get_or_404(zone_id)
    db.session.delete(zone)
    db.session.commit()
    return jsonify({"message": "Delivery zone deleted successfully"}), 200

# ==================== 配送区域统计 ====================

@admin_bp.route('/zone-statistics', methods=['GET'])
def get_zone_statistics():
    from models import DeliveryZone, OrderMaster

    month_range = get_month_range(request.args.get('month'))
    if month_range is None:
        return jsonify({'message': '月份格式错误，请使用 YYYY-MM'}), 400

    zone_id_filter = request.args.get('zone_id')
    start_local, end_local, normalized_month = month_range
    start_utc = start_local.astimezone(timezone.utc).replace(tzinfo=None)
    end_utc = end_local.astimezone(timezone.utc).replace(tzinfo=None)

    zones_query = DeliveryZone.query.order_by(DeliveryZone.id.asc())
    orders_query = OrderMaster.query.filter(
        OrderMaster.created_at >= start_utc,
        OrderMaster.created_at < end_utc
    )
    if zone_id_filter and zone_id_filter.isdigit():
        zone_id = int(zone_id_filter)
        zones_query = zones_query.filter_by(id=zone_id)
        orders_query = orders_query.filter_by(zone_id=zone_id)

    zone_rows = {}
    for zone in zones_query.all():
        zone_rows[zone.id] = {
            'zone_id': zone.id,
            'zone_name': zone.zone_name,
            'merchant_username': zone.merchant_username,
            'order_count': 0,
            'active_order_count': 0,
            'completed_count': 0,
            'pending_count': 0,
            'canceled_count': 0,
            'total_sales': Decimal('0'),
            'settled_sales': Decimal('0'),
            'delivery_fee_total': Decimal('0'),
            'supplier_cost_total': Decimal('0'),
            'settled_supplier_cost': Decimal('0'),
            'estimated_gross_profit': Decimal('0')
        }

    totals = {
        'month': normalized_month,
        'order_count': 0,
        'active_order_count': 0,
        'completed_count': 0,
        'pending_count': 0,
        'canceled_count': 0,
        'total_sales': Decimal('0'),
        'settled_sales': Decimal('0'),
        'delivery_fee_total': Decimal('0'),
        'supplier_cost_total': Decimal('0'),
        'settled_supplier_cost': Decimal('0'),
        'estimated_gross_profit': Decimal('0')
    }

    completed_statuses = [40, 50]
    pending_statuses = [10, 20, 30]
    for order in orders_query.all():
        zone_id = order.zone_id or 0
        if zone_id not in zone_rows:
            zone_rows[zone_id] = {
                'zone_id': zone_id,
                'zone_name': order.zone.zone_name if order.zone else '未分配区域',
                'merchant_username': order.zone.merchant_username if order.zone else None,
                'order_count': 0,
                'active_order_count': 0,
                'completed_count': 0,
                'pending_count': 0,
                'canceled_count': 0,
                'total_sales': Decimal('0'),
                'settled_sales': Decimal('0'),
                'delivery_fee_total': Decimal('0'),
                'supplier_cost_total': Decimal('0'),
                'settled_supplier_cost': Decimal('0'),
                'estimated_gross_profit': Decimal('0')
            }

        row = zone_rows[zone_id]
        order_total = money(order.total_amount)
        delivery_fee = money(order.delivery_fee)
        supplier_cost = get_order_supplier_cost(order)

        row['order_count'] += 1
        totals['order_count'] += 1
        if order.order_status == 60:
            row['canceled_count'] += 1
            totals['canceled_count'] += 1
            continue

        row['active_order_count'] += 1
        row['total_sales'] += order_total
        row['supplier_cost_total'] += supplier_cost
        totals['active_order_count'] += 1
        totals['total_sales'] += order_total
        totals['supplier_cost_total'] += supplier_cost

        if order.order_status in completed_statuses:
            row['completed_count'] += 1
            row['settled_sales'] += order_total
            row['delivery_fee_total'] += delivery_fee
            row['settled_supplier_cost'] += supplier_cost
            totals['completed_count'] += 1
            totals['settled_sales'] += order_total
            totals['delivery_fee_total'] += delivery_fee
            totals['settled_supplier_cost'] += supplier_cost
        elif order.order_status in pending_statuses:
            row['pending_count'] += 1
            totals['pending_count'] += 1

    for row in zone_rows.values():
        row['estimated_gross_profit'] = row['settled_sales'] - row['settled_supplier_cost']
    totals['estimated_gross_profit'] = totals['settled_sales'] - totals['settled_supplier_cost']

    zones_output = [
        {key: (str(value) if isinstance(value, Decimal) else value) for key, value in row.items()}
        for row in sorted(zone_rows.values(), key=lambda item: item['zone_id'] or 0)
    ]
    totals_output = {key: (str(value) if isinstance(value, Decimal) else value) for key, value in totals.items()}

    return jsonify({
        'month': normalized_month,
        'summary': totals_output,
        'zones': zones_output
    }), 200
# ==================== 订单状态管理（总后台） ====================

def get_order_delete_stock_units(quantity):
    quantity = Decimal(str(quantity or 0))
    if quantity <= 0:
        return 0
    return int(quantity.to_integral_value(rounding=ROUND_CEILING))


def restore_inventory_for_deleted_order(order):
    restored_product_units = 0
    restored_ingredient_units = 0

    for item in list(order.items):
        product = item.product
        if not product or not product.stock:
            continue

        quantity = item.quantity or 0
        if quantity <= 0:
            continue

        if order.order_status == 10:
            released = min(product.stock.lock_stock or 0, quantity)
            product.stock.lock_stock = max(0, (product.stock.lock_stock or 0) - released)
            restored_product_units += released
        elif order.order_status in [20, 30]:
            product.stock.total_stock = (product.stock.total_stock or 0) + quantity
            product.sales_count = max(0, (product.sales_count or 0) - quantity)
            restored_product_units += quantity

    for supplier_order in list(order.supplier_orders):
        if supplier_order.status != 10:
            continue
        for item in list(supplier_order.items):
            if item.ingredient:
                units = get_order_delete_stock_units(item.quantity)
                item.ingredient.stock = (item.ingredient.stock or 0) + units
                restored_ingredient_units += units

    return {
        'restored_product_units': restored_product_units,
        'restored_ingredient_units': restored_ingredient_units
    }

@admin_bp.route('/orders', methods=['GET'])
def get_all_orders():
    from models import DeliveryZone, OrderMaster
    """获取所有订单（总后台）"""
    status_filter = request.args.get('status')
    query = OrderMaster.query
    
    requested_status = int(status_filter) if status_filter and status_filter.isdigit() else None
        
    orders = query.options(
        joinedload(OrderMaster.zone).joinedload(DeliveryZone.station),
        selectinload(OrderMaster.items),
        selectinload(OrderMaster.manual_refunds),
        selectinload(OrderMaster.fulfillment_issues),
        selectinload(OrderMaster.print_job),
        selectinload(OrderMaster.wechat_shipping_job),
    ).order_by(OrderMaster.created_at.desc()).all()
    output = []
    for order in orders:
        display_status = display_order_status(order)
        refund_stopped = display_status != 70 and has_refund_hold(order)
        if status_filter == 'after_sale':
            if display_status != 70 and not refund_stopped:
                continue
        elif requested_status is not None and (display_status != requested_status or refund_stopped):
            continue
        status_text = ('售后停止' if refund_stopped else get_order_status_text(display_status))
        refund = latest_manual_refund(order)

        
        items_output = []
        if order.items:
            for item in order.items:
                items_output.append({
                    'product_name': item.product_name,
                    'product_image': item.product_image,
                    'price': str(item.price),
                    'quantity': item.quantity,
                    'unit': item.unit
                })
        
        output.append({
            'order_sn': order.order_sn,
            'zone_id': order.zone_id,
            'zone_name': order.zone.zone_name if order.zone else None,
            'station_id': order.zone.station.id if (order.zone and order.zone.station) else None,
            'station_name': order.zone.station.station_name if (order.zone and order.zone.station) else None,
            'fulfillment_issue_count': len(order.fulfillment_issues or []),
            'has_fulfillment_issue': any(issue.status == 10 for issue in (order.fulfillment_issues or [])),
            'order_status': order.order_status,
            'display_status': display_status,
            'fulfillment_notice': (manual_refund_status_text(order) or '退款处理中，已停止配货') if refund_stopped else None,
            'refund_summary': serialize_manual_refund(refund) if refund else None,
            'print_status': order.print_job.status if order.print_job else None,
            'print_error': order.print_job.last_error if order.print_job else None,
            'print_receipt_id': order.print_job.feie_order_id if order.print_job else None,
            'wechat_shipping_status': order.wechat_shipping_job.status if order.wechat_shipping_job else None,
            'wechat_shipping_error': order.wechat_shipping_job.last_error if order.wechat_shipping_job else None,
            'can_request_refund': order.order_status in (20, 30, 40, 50) and bool(order.transaction_id)
                                  and not order.refund_status and not has_refund_hold(order),
            'can_retry_wechat_refund': refund is not None and refund.status == 'APPLYING'
                                       and bool(refund.out_refund_no) and refund.out_refund_no.startswith('AR'),
            'can_verify_refund': order.order_status in (20, 30, 40, 50) and bool(order.transaction_id)
                                 and not order.refund_status and refund is not None and refund.status != 'CLOSED',
            'can_delete': order.order_status == 60 and not order.transaction_id and not order.paid_at
                          and not order.refund_status and not order.manual_refunds,
            'status_text': status_text,
            'total_amount': str(order.total_amount),
            'delivery_fee': str(order.delivery_fee),
            'final_amount': str(order.final_amount),
            'receiver_name': order.receiver_name,
            'receiver_phone': order.receiver_phone,
            'receiver_address': order.receiver_address,
            'delivery_promise': order.delivery_promise,
            'items': items_output,
            'created_at': format_business_time(order.created_at)
        })
    return jsonify({"orders": output}), 200


@admin_bp.route('/orders/<order_sn>/print/retry', methods=['POST'])
def retry_order_print(order_sn):
    from models import OrderPrintJob
    from feie_print_worker import printable
    from print_settings import print_state

    if not print_state()[0]:
        return jsonify({'message': '自动打印已关闭，请先开启后再重试打印'}), 409

    job = (OrderPrintJob.query.filter_by(order_sn=order_sn)
           .with_for_update().first_or_404())
    if job.status not in ('failed', 'uncertain'):
        return jsonify({'message': '当前打印状态不能重试'}), 409
    if not printable(job.order):
        return jsonify({'message': '订单已停止履约，不能重发小票'}), 409
    if job.status == 'uncertain' and (request.get_json(silent=True) or {}).get('confirm_not_printed') is not True:
        return jsonify({'message': '请先核对机器和飞鹅打印记录，确认小票未打印'}), 409
    job.status = 'queued'
    job.last_error = None
    job.feie_order_id = None
    job.next_check_at = None
    db.session.commit()
    return jsonify({'message': '已加入打印队列'}), 200


@admin_bp.route('/print-settings', methods=['GET', 'PUT'])
def automatic_print_settings():
    from business_time import format_business_time
    from print_settings import print_state, set_print_enabled

    if request.method == 'PUT':
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get('enabled'), bool):
            return jsonify({'message': '请明确设置是否启用自动打印'}), 400
        try:
            set_print_enabled(data['enabled'])
        except ValueError as exc:
            return jsonify({'message': str(exc)}), 409

    enabled, cutoff, configured = print_state()
    return jsonify({'enabled': enabled, 'configured': configured,
                    'enabled_at': format_business_time(cutoff) if enabled else None}), 200


@admin_bp.route('/orders/<order_sn>/wechat-shipping/retry', methods=['POST'])
def retry_wechat_shipping(order_sn):
    from models import WeChatShippingJob
    from wechat_shipping_worker import eligible

    job = (WeChatShippingJob.query.filter_by(order_sn=order_sn)
           .with_for_update().first_or_404())
    if job.status != 'failed':
        return jsonify({'message': '当前微信发货状态无需人工重试'}), 409
    if not eligible(job.order):
        return jsonify({'message': '订单未实际开始配送或已停止履约，不能上报微信发货'}), 409
    job.status = 'retry'
    job.next_attempt_at = None
    job.last_error = None
    db.session.commit()
    return jsonify({'message': '已加入微信发货同步队列，系统会先查询微信状态'}), 200


@admin_bp.route('/orders/<order_sn>/manual-refunds', methods=['GET'])
def list_manual_refunds(order_sn):
    from models import ManualRefund, OrderMaster

    OrderMaster.query.filter_by(order_sn=order_sn).first_or_404()
    refunds = ManualRefund.query.filter_by(order_sn=order_sn).order_by(ManualRefund.id.desc()).all()
    return jsonify({'refunds': [serialize_manual_refund(refund) for refund in refunds]})


@admin_bp.route('/orders/<order_sn>/manual-refund-requests', methods=['POST'])
def request_manual_refund(order_sn):
    from models import ManualRefund, OrderMaster

    data = request.get_json(silent=True) or {}
    note = data.get('operator_note')
    if not isinstance(note, str) or not note.strip() or len(note.strip()) > 255:
        return jsonify({'message': '请填写不超过 255 字的退款原因和操作人员'}), 400

    order = OrderMaster.query.filter_by(order_sn=order_sn).populate_existing().with_for_update().first_or_404()
    if order.order_status not in (20, 30, 40, 50) or not order.transaction_id or order.refund_status:
        return jsonify({'message': '只有无历史售后记录且有微信交易号的已付款订单可创建待办'}), 409
    refunds = ManualRefund.query.filter_by(order_sn=order_sn).with_for_update().all()
    if any(refund.status != 'CLOSED' for refund in refunds):
        return jsonify({'message': '已有未关闭的人工退款待办或退款单，请先核验'}), 409

    amount_fen = int(Decimal(str(order.final_amount)) * 100)
    if amount_fen <= 0:
        return jsonify({'message': '订单实付金额无效，请先人工核对'}), 409
    refund = ManualRefund(
        order_sn=order_sn,
        transaction_id=order.transaction_id,
        order_total_fen=amount_fen,
        refund_fen=amount_fen,
        status='REQUESTED',
        operator_note=note.strip(),
    )
    db.session.add(refund)
    db.session.commit()
    return jsonify({
        'message': '已创建人工退款待办并停止履约；尚未向微信发起退款，请到商户平台人工操作',
        'refund': serialize_manual_refund(refund),
    }), 201


@admin_bp.route('/orders/<order_sn>/wechat-refunds', methods=['POST'])
def request_wechat_refund(order_sn):
    from models import ManualRefund, OrderMaster
    from wechat_pay_support import (
        WeChatPayError, create_wechat_refund, query_jsapi_order_by_out_trade_no,
        validate_jsapi_trade, validate_manual_refund,
    )

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'message': '请求内容无效'}), 400
    reason = data.get('reason')
    confirmed_fen = data.get('confirm_amount_fen')
    # Older admin pages may still send an order number; reject a mismatch without
    # requiring staff to retype it in the current confirmation dialog.
    if data.get('confirm_order_sn') not in (None, order_sn) or type(confirmed_fen) is not int:
        return jsonify({'message': '订单号或实付金额不一致，请刷新订单后重试'}), 400

    order = OrderMaster.query.filter_by(order_sn=order_sn).first_or_404()
    amount_fen = int(Decimal(str(order.final_amount)) * 100)
    transaction_id = order.transaction_id
    payer_openid = order.user.openid
    if (order.order_status not in (20, 30, 40, 50) or not order.transaction_id
            or order.refund_status or amount_fen <= 0 or confirmed_fen != amount_fen):
        return jsonify({'message': '订单不符合整单退款条件，或确认金额与当前实付金额不一致'}), 409

    pending = next((item for item in order.manual_refunds if item.status != 'CLOSED'), None)
    retry = pending is not None and pending.status == 'APPLYING' and bool(pending.out_refund_no)
    if pending and not retry:
        return jsonify({'message': '已有未关闭的退款记录，请先查询或处理原退款单'}), 409
    if retry:
        if reason is not None and reason != pending.operator_note:
            return jsonify({'message': '重试必须沿用原退款原因和商户退款单号'}), 409
        reason = pending.operator_note
    if not isinstance(reason, str) or not reason.strip() or len(reason.encode('utf-8')) > 80:
        return jsonify({'message': '请填写不超过 80 字节的退款原因'}), 400
    reason = reason.strip()

    if not retry:
        try:
            trade = query_jsapi_order_by_out_trade_no(order_sn)
            validate_jsapi_trade(trade, order_sn, order.final_amount, payer_openid, require_success=True)
            if trade['transaction_id'] != transaction_id:
                raise WeChatPayError('微信交易号与本地订单不一致')
        except WeChatPayError as exc:
            current_app.logger.error('退款前支付复核失败: %s: %s', order_sn, exc)
            return jsonify({'message': '微信付款记录复核失败，未发起退款；请核对交易号、金额和用户身份'}), 502

    order = OrderMaster.query.filter_by(order_sn=order_sn).populate_existing().with_for_update().first_or_404()
    if (order.order_status not in (20, 30, 40, 50) or order.transaction_id != transaction_id
            or order.user.openid != payer_openid or order.refund_status
            or int(Decimal(str(order.final_amount)) * 100) != amount_fen):
        db.session.rollback()
        return jsonify({'message': '订单在操作期间发生变化，未发起退款'}), 409
    refunds = ManualRefund.query.filter_by(order_sn=order_sn).with_for_update().all()
    active = [item for item in refunds if item.status != 'CLOSED']
    if retry:
        if (len(active) != 1 or active[0].id != pending.id or active[0].status != 'APPLYING'
                or active[0].transaction_id != transaction_id or active[0].order_total_fen != amount_fen
                or active[0].refund_fen != amount_fen
                or active[0].operator_note != reason or not active[0].out_refund_no.startswith('AR')):
            db.session.rollback()
            return jsonify({'message': '原退款申请状态已变化，请先查询原退款单'}), 409
        refund = active[0]
    else:
        if active:
            db.session.rollback()
            return jsonify({'message': '已有未关闭的退款记录，请先处理原退款单'}), 409
        refund = ManualRefund(
            order_sn=order_sn,
            out_refund_no='AR' + uuid4().hex,
            transaction_id=order.transaction_id,
            order_total_fen=amount_fen,
            refund_fen=amount_fen,
            status='APPLYING',
            operator_note=reason.strip(),
        )
        db.session.add(refund)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return jsonify({'message': '退款单号冲突，未向微信发起退款'}), 409

    refund_id = refund.id
    refund_no = refund.out_refund_no
    try:
        payload = create_wechat_refund(transaction_id, refund_no, amount_fen, reason)
        status, verified_fen = validate_manual_refund(
            payload, refund_no, order_sn, order.transaction_id, order.final_amount
        )
    except WeChatPayError as exc:
        current_app.logger.error('微信退款申请未能确认: %s / %s: %s', order_sn, refund_no, exc)
        return jsonify({
            'message': '微信退款申请结果未确认，订单已停止履约。请查询原退款单；若需重试，系统会沿用相同商户退款单号，切勿另开退款单',
            'refund': serialize_manual_refund(refund),
        }), 502

    order = OrderMaster.query.filter_by(order_sn=order_sn).populate_existing().with_for_update().first_or_404()
    refund = ManualRefund.query.filter_by(id=refund_id).with_for_update().first()
    if (refund is None or refund.status not in ('APPLYING', status) or refund.out_refund_no != refund_no
            or refund.transaction_id != payload['transaction_id'] or refund.refund_fen != verified_fen
            or order.transaction_id != payload['transaction_id'] or order.refund_status):
        db.session.rollback()
        return jsonify({'message': '微信已受理但本地记录发生变化，请停止操作并人工核查原退款单'}), 409
    if refund.refund_id and refund.refund_id != payload['refund_id']:
        db.session.rollback()
        return jsonify({'message': '微信退款单号与本地记录冲突，请人工核查'}), 409

    refund.refund_id = payload['refund_id']
    refund.status = status
    refund.refund_channel = payload.get('channel') or refund.refund_channel
    refund.success_time = payload.get('success_time') if status == 'SUCCESS' else None
    refund.checked_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.session.commit()
    result_message = {
        'PROCESSING': '微信已受理，退款仍在处理中；请稍后查询结果',
        'SUCCESS': '微信返回退款成功；请在商户平台核对到账渠道',
        'CLOSED': '微信返回退款单已关闭，本次未退款；请核查原因',
        'ABNORMAL': '微信返回退款异常；请到商户平台人工处理，勿重复发起',
    }[status]
    return jsonify({
        'message': result_message,
        'refund': serialize_manual_refund(refund),
    }), 200 if retry else 201


@admin_bp.route('/orders/<order_sn>/manual-refunds', methods=['POST'])
def verify_manual_refund(order_sn):
    from models import ManualRefund, OrderMaster
    from wechat_pay_support import WeChatPayError, query_manual_refund, validate_manual_refund

    data = request.get_json(silent=True) or {}
    out_refund_no = data.get('out_refund_no')
    note = data.get('operator_note')
    if not isinstance(out_refund_no, str) or not re.fullmatch(r'[0-9A-Za-z_\-|*@]{1,64}', out_refund_no):
        return jsonify({'message': '请输入微信商户平台上的有效商户退款单号'}), 400
    if note is not None and (not isinstance(note, str) or len(note.strip()) > 255):
        return jsonify({'message': '操作备注不能超过 255 字'}), 400

    order = OrderMaster.query.filter_by(order_sn=order_sn).first_or_404()
    if order.order_status not in (20, 30, 40, 50) or not order.transaction_id:
        return jsonify({'message': '只有记录了微信交易号的已付款订单才能核验人工退款'}), 409
    if order.refund_status:
        return jsonify({'message': '订单已有历史售后状态，请先人工核实，不能重复登记退款'}), 409

    try:
        payload = query_manual_refund(out_refund_no)
        status, amount_fen = validate_manual_refund(
            payload, out_refund_no, order.order_sn, order.transaction_id, order.final_amount
        )
    except WeChatPayError as exc:
        current_app.logger.error('人工退款查询或核验失败: %s: %s', order_sn, exc)
        return jsonify({'message': '微信退款查询未通过核验，未修改本地记录'}), 502

    order = OrderMaster.query.filter_by(order_sn=order_sn).populate_existing().with_for_update().first_or_404()
    if order.order_status not in (20, 30, 40, 50) or order.transaction_id != payload['transaction_id'] or order.refund_status:
        db.session.rollback()
        return jsonify({'message': '订单在核验期间发生变化，请重新操作'}), 409

    refunds = ManualRefund.query.filter_by(order_sn=order_sn).with_for_update().all()
    existing = next((item for item in refunds if item.out_refund_no == out_refund_no), None)
    requested = next((item for item in refunds if item.status == 'REQUESTED' and not item.out_refund_no), None)
    if existing:
        if (existing.refund_id is not None and existing.refund_id != payload['refund_id']) or existing.refund_fen != amount_fen:
            db.session.rollback()
            return jsonify({'message': '退款单与既有记录不一致，未修改本地记录'}), 409
        if existing.transaction_id != order.transaction_id or existing.order_total_fen != amount_fen:
            db.session.rollback()
            return jsonify({'message': '退款记录的交易号或金额与订单不一致，请人工核查'}), 409
        if existing.status == 'SUCCESS' and status != 'SUCCESS':
            db.session.rollback()
            return jsonify({'message': '微信退款状态与已确认的成功记录冲突，请人工核查'}), 409
        refund = existing
    elif requested:
        if requested.transaction_id != order.transaction_id or requested.refund_fen != amount_fen:
            db.session.rollback()
            return jsonify({'message': '待办中的交易号或金额与当前订单不一致，请人工核查'}), 409
        refund = requested
        refund.out_refund_no = out_refund_no
    else:
        if any(item.status != 'CLOSED' for item in refunds):
            db.session.rollback()
            return jsonify({'message': '已有未关闭的退款单，请先核验原退款单'}), 409
        if not isinstance(note, str) or not note.strip():
            db.session.rollback()
            return jsonify({'message': '首次登记退款请填写操作备注'}), 400
        refund = ManualRefund(
            order_sn=order_sn,
            out_refund_no=out_refund_no,
            transaction_id=order.transaction_id,
            order_total_fen=amount_fen,
            refund_fen=amount_fen,
            operator_note=note.strip(),
        )
        db.session.add(refund)

    refund.refund_id = payload['refund_id']
    refund.status = status
    refund.refund_channel = payload.get('channel') or refund.refund_channel
    refund.success_time = payload.get('success_time') if status == 'SUCCESS' else None
    refund.checked_at = datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({'message': '该退款单已被登记，请刷新订单后核对'}), 409

    return jsonify({'message': '仅已核验微信退款状态，未发起退款', 'refund': serialize_manual_refund(refund)}), 200 if existing or requested else 201

@admin_bp.route('/orders/<order_sn>/status', methods=['PUT'])
def update_order_status(order_sn):
    from models import OrderMaster
    """更新订单状态（总后台）"""
    order = OrderMaster.query.filter_by(order_sn=order_sn).populate_existing().with_for_update().first_or_404()
    data = request.get_json()
    
    try:
        new_status = int(data.get('status'))
    except (TypeError, ValueError):
        new_status = None
    if new_status not in [10, 20, 30, 40, 50, 60]:
        return jsonify({"message": "无效的订单状态"}), 400
    allowed_transitions = {20: 30, 30: 40, 40: 50}
    if allowed_transitions.get(order.order_status) != new_status:
        return jsonify({"message": "只能按已支付、配送中、已送达、已完成顺序更新；取消和退款不能直接修改订单状态"}), 400
    if has_refund_hold(order):
        return jsonify({'message': '订单正在退款核验中，不能推进配送'}), 409
    if new_status == 30 and any(supplier_order.status != 30 for supplier_order in order.supplier_orders):
        return jsonify({'message': '供应商备货未全部完成，不能开始配送'}), 409
    
    order.order_status = new_status
    db.session.commit()
    
    status_text = get_order_status_text(new_status)

    
    return jsonify({
        "message": f"订单状态已更新为{status_text}",
        "order_sn": order_sn,
        "new_status": new_status,
        "status_text": status_text
    }), 200

@admin_bp.route('/orders/<order_sn>', methods=['DELETE'])
def delete_order(order_sn):
    from models import OrderCustomerHidden, OrderMaster
    """删除订单，并同步清理供应商备货单和区域配送订单数据"""
    order = OrderMaster.query.get_or_404(order_sn)
    if order.order_status != 60 or order.transaction_id or order.paid_at or order.refund_status or order.manual_refunds:
        return jsonify({"message": "订单必须先确认微信关单并取消，已付款订单不能删除"}), 400

    supplier_order_count = len(order.supplier_orders or [])
    order_item_count = len(order.items or [])

    try:
        restore_info = restore_inventory_for_deleted_order(order)

        for supplier_order in list(order.supplier_orders):
            for item in list(supplier_order.items):
                db.session.delete(item)
            db.session.delete(supplier_order)

        for item in list(order.items):
            db.session.delete(item)

        hidden = db.session.get(OrderCustomerHidden, order_sn)
        if hidden is not None:
            db.session.delete(hidden)

        db.session.delete(order)
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Failed to delete order %s', order_sn)
        return jsonify({"message": "订单删除失败，请稍后重试"}), 500

    return jsonify({
        "message": "订单已删除，并已同步移除供应商备货单和区域配送订单",
        "order_sn": order_sn,
        "deleted_supplier_orders": supplier_order_count,
        "deleted_order_items": order_item_count,
        "inventory_note": "待付款/待配货/配送中的库存已按安全规则回补，已送达/已完成订单不会自动回补库存",
        **restore_info
    }), 200
# ==================== 商品分类管理 ====================

@admin_bp.route('/home-content', methods=['GET', 'PUT'])
def home_content_settings():
    from models import HomeContent
    from home_content import get_home_content, home_content_payload

    row = get_home_content()
    if request.method == 'GET':
        return jsonify({**home_content_payload(row),
                        'announcement_text': (row.announcement or '') if row else ''}), 200

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'message': '请求内容无效'}), 400
    banner_url = data.get('banner_url')
    announcement = data.get('announcement')
    enabled = data.get('announcement_enabled')
    if not isinstance(banner_url, str) or len(banner_url) > 500:
        return jsonify({'message': '横幅图片地址无效'}), 400
    banner_url = banner_url.strip()
    if banner_url and not banner_url.startswith('https://'):
        return jsonify({'message': '横幅图片须使用 HTTPS 地址'}), 400
    if not isinstance(announcement, str) or len(announcement) > 200:
        return jsonify({'message': '公告最多 200 字'}), 400
    if not isinstance(enabled, bool):
        return jsonify({'message': '请设置是否显示公告'}), 400
    if not row:
        row = HomeContent(id=1)
        db.session.add(row)
    row.banner_url = banner_url or None
    row.announcement = announcement.strip() or None
    row.announcement_enabled = enabled
    db.session.commit()
    return jsonify({**home_content_payload(row), 'announcement_text': row.announcement or ''}), 200


@admin_bp.route('/customer-service', methods=['GET', 'PUT'])
def customer_service_settings():
    from customer_service import get_settings, settings_payload, validate_settings
    from models import CustomerServiceSettings

    row = get_settings()
    if request.method == 'GET':
        return jsonify(settings_payload(row)), 200

    try:
        phone, service_hours, wechat_enabled = validate_settings(request.get_json(silent=True))
    except ValueError as exc:
        return jsonify({'message': str(exc)}), 400

    if row is None:
        row = CustomerServiceSettings(id=1)
        db.session.add(row)
    row.phone = phone
    row.service_hours = service_hours
    row.wechat_enabled = wechat_enabled
    db.session.commit()
    return jsonify(settings_payload(row)), 200


@admin_bp.route('/categories', methods=['POST'])
def create_category():
    from models import Category
    data = request.get_json()
    if not data:
        return jsonify({"message": "Invalid request body"}), 400

    name = data.get('name')
    if not name:
        return jsonify({"message": "Category name is required"}), 400

    if Category.query.filter_by(name=name).first():
        return jsonify({"message": "Category name already exists"}), 409

    category = Category(
        name=name,
        icon=data.get('icon'),
        sort_order=data.get('sort_order', 0),
        is_active=data.get('is_active', True)
    )
    db.session.add(category)
    db.session.commit()
    return jsonify({"message": "Category created successfully", "id": category.id}), 201

@admin_bp.route('/categories', methods=['GET'])
def get_categories():
    from models import Category
    categories = Category.query.order_by(Category.sort_order).all()
    output = []
    for cat in categories:
        output.append({
            'id': cat.id,
            'name': cat.name,
            'icon': cat.icon,
            'sort_order': cat.sort_order,
            'is_active': cat.is_active
        })
    return jsonify({"categories": output}), 200

@admin_bp.route('/categories/<int:category_id>', methods=['PUT'])
def update_category(category_id):
    from models import Category
    category = Category.query.get_or_404(category_id)
    data = request.get_json()

    category.name = data.get('name', category.name)
    category.icon = data.get('icon', category.icon)
    category.sort_order = data.get('sort_order', category.sort_order)
    category.is_active = data.get('is_active', category.is_active)

    db.session.commit()
    return jsonify({"message": "Category updated successfully"}), 200

@admin_bp.route('/categories/<int:category_id>', methods=['GET'])
def get_category(category_id):
    from models import Category
    category = Category.query.get_or_404(category_id)
    return jsonify({
        'id': category.id,
        'name': category.name,
        'icon': category.icon,
        'sort_order': category.sort_order,
        'is_active': category.is_active
    }), 200

@admin_bp.route('/categories/<int:category_id>', methods=['DELETE'])
def delete_category(category_id):
    from models import Category
    category = Category.query.get_or_404(category_id)
    db.session.delete(category)
    db.session.commit()
    return jsonify({"message": "Category deleted successfully"}), 200

# ==================== 商品管理 ====================

@admin_bp.route('/uploads/product-image', methods=['POST'])
def upload_product_image():
    upload = request.files.get('image')
    if not upload or not upload.filename:
        return jsonify({"message": "请选择要上传的图片"}), 400

    # 上传文件会以随机 ID 重命名；先从原文件名读取后缀，避免中文名称被
    # secure_filename 清空后变成单独的 "jpg"，导致有效图片被误判。
    extension = upload.filename.rsplit('.', 1)[-1].lower() if '.' in upload.filename else ''
    if extension not in ALLOWED_PRODUCT_IMAGE_EXTENSIONS:
        return jsonify({"message": "仅支持 JPG、PNG、WebP 图片"}), 400

    upload_dir = Path(current_app.config['UPLOAD_FOLDER']) / 'products'
    upload_dir.mkdir(parents=True, exist_ok=True)
    image_id = uuid4().hex
    filename = f"{image_id}-detail.jpg"
    thumb_filename = f"{image_id}-thumb.jpg"
    target_path = upload_dir / filename
    thumb_path = upload_dir / thumb_filename

    try:
        image = Image.open(upload.stream)
        if image.width * image.height > 25_000_000:
            return jsonify({"message": "图片尺寸过大，请选择较小的图片"}), 400
        image = ImageOps.exif_transpose(image)
        image.thumbnail((PRODUCT_IMAGE_MAX_SIDE, PRODUCT_IMAGE_MAX_SIDE), Image.Resampling.LANCZOS)

        if image.mode in ('RGBA', 'LA') or (image.mode == 'P' and 'transparency' in image.info):
            background = Image.new('RGB', image.size, (255, 255, 255))
            background.paste(image.convert('RGBA'), mask=image.convert('RGBA').split()[-1])
            image = background
        else:
            image = image.convert('RGB')

        image.save(target_path, 'JPEG', quality=PRODUCT_IMAGE_QUALITY, optimize=True, progressive=True)
        image.thumbnail((PRODUCT_IMAGE_THUMB_SIDE, PRODUCT_IMAGE_THUMB_SIDE), Image.Resampling.LANCZOS)
        image.save(thumb_path, 'JPEG', quality=PRODUCT_IMAGE_QUALITY, optimize=True, progressive=True)
    except (UnidentifiedImageError, OSError, ValueError):
        target_path.unlink(missing_ok=True)
        thumb_path.unlink(missing_ok=True)
        return jsonify({"message": "图片文件无法识别，请重新选择"}), 400

    relative_url = f"uploads/products/{filename}"
    return jsonify({
        "message": "Image uploaded successfully",
        "image_url": get_public_upload_url(relative_url),
        "thumbnail_url": get_public_upload_url(f"uploads/products/{thumb_filename}"),
        "path": f"/{relative_url}"
    }), 201

@admin_bp.route('/products', methods=['POST'])
def create_product():
    from models import Product, ProductStock
    data = request.get_json()
    if not data:
        return jsonify({"message": "Invalid request body"}), 400

    name = data.get('name')
    price = data.get('price')

    if not all([name, price]):
        return jsonify({"message": "Product name and price are required"}), 400

    product = Product(
        name=name,
        description=data.get('description'),
        category_id=data.get('category_id'),
        price=Decimal(str(price)) if price is not None else None,
        original_price=Decimal(str(data.get('original_price'))) if data.get('original_price') is not None else None,
        image_url=data.get('image_url'),
        images=data.get('images'),
        unit=data.get('unit', '份'),
        specs=data.get('specs'),
        is_preorder=bool(data.get('is_preorder', False)),
        preorder_note=normalize_text(data.get('preorder_note')),
        processing_options=serialize_processing_options(data.get('processing_options')),
        is_active=data.get('is_active', True),
        is_recommend=data.get('is_recommend', False),
        sort_order=data.get('sort_order', 0)
    )
    try:
        apply_flash_payload(product, data)
    except ValueError as exc:
        return jsonify({'message': str(exc)}), 400
    db.session.add(product)
    db.session.flush()

    stock = ProductStock(
        product_id=product.id,
        total_stock=data.get('total_stock', 0),
        warning_stock=data.get('warning_stock', 10)
    )
    db.session.add(stock)
    db.session.commit()

    return jsonify({
        "message": "Product created successfully",
        "id": product.id,
        "stock_id": stock.id
    }), 201

@admin_bp.route('/products', methods=['GET'])
def get_products():
    from models import Product
    category_id = request.args.get('category_id')
    is_active = request.args.get('is_active')

    query = Product.query

    if category_id:
        query = query.filter_by(category_id=int(category_id))
    if is_active is not None:
        query = query.filter_by(is_active=is_active.lower() == 'true')

    products = query.order_by(Product.sort_order.desc(), Product.sales_count.desc(), Product.id.desc()).all()
    output = []
    for product in products:
        output.append({
            'id': product.id,
            'name': product.name,
            'description': product.description,
            'category_id': product.category_id,
            'category_name': product.category.name if product.category else None,
            'price': str(product.price),
            'original_price': str(product.original_price) if product.original_price else None,
            **flash_payload(product),
            'image_url': product.image_url,
            'unit': product.unit,
            'is_active': product.is_active,
            'is_recommend': product.is_recommend,
            'sort_order': product.sort_order,
            'sales_count': product.sales_count,
            **product_feature_payload(product),
            'total_stock': product.stock.total_stock if product.stock else 0,
            'warning_stock': product.stock.warning_stock if product.stock else 10,
            'available_stock': (product.stock.total_stock - product.stock.lock_stock) if product.stock else 0
        })
    return jsonify({"products": output}), 200

@admin_bp.route('/products/reorder', methods=['POST'])
def reorder_products():
    from models import Product

    data = request.get_json(silent=True)
    ids = data.get('ids') if isinstance(data, dict) else None
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 2000
            or any(type(item) is not int or item <= 0 for item in ids)
            or len(set(ids)) != len(ids)):
        return jsonify({'message': '商品排序数据无效'}), 400

    active_products = Product.query.filter_by(is_active=True).with_for_update().all()
    if {product.id for product in active_products} != set(ids):
        db.session.rollback()
        return jsonify({'message': '商品列表已变化，请刷新后重试'}), 409

    by_id = {product.id: product for product in active_products}
    for position, product_id in enumerate(ids):
        by_id[product_id].sort_order = len(ids) - position
    db.session.commit()
    return jsonify({'message': '商品排序已保存'}), 200

@admin_bp.route('/products/<int:product_id>', methods=['GET'])
def get_product(product_id):
    from models import Product
    product = Product.query.get_or_404(product_id)
    return jsonify({
        'id': product.id,
        'name': product.name,
        'description': product.description,
        'category_id': product.category_id,
        'price': str(product.price),
        'original_price': str(product.original_price) if product.original_price else None,
        **flash_payload(product),
        'image_url': product.image_url,
        'images': product.images,
        'unit': product.unit,
        'specs': product.specs,
        **product_feature_payload(product),
        'is_active': product.is_active,
        'is_recommend': product.is_recommend,
        'sort_order': product.sort_order,
        'sales_count': product.sales_count,
        'total_stock': product.stock.total_stock if product.stock else 0,
        'warning_stock': product.stock.warning_stock if product.stock else 10,
        'lock_stock': product.stock.lock_stock if product.stock else 0,
        'available_stock': (product.stock.total_stock - product.stock.lock_stock) if product.stock else 0
    }), 200

@admin_bp.route('/products/<int:product_id>', methods=['PUT'])
def update_product(product_id):
    from models import Product, ProductStock
    product = Product.query.get_or_404(product_id)
    data = request.get_json()

    product.name = data.get('name', product.name)
    product.description = data.get('description', product.description)
    product.category_id = data.get('category_id', product.category_id)
    if 'price' in data:
        product.price = Decimal(str(data['price'])) if data['price'] is not None else None
    if 'original_price' in data:
        product.original_price = Decimal(str(data['original_price'])) if data['original_price'] is not None else None
    try:
        apply_flash_payload(product, data)
    except ValueError as exc:
        return jsonify({'message': str(exc)}), 400
    product.image_url = data.get('image_url', product.image_url)
    product.images = data.get('images', product.images)
    product.unit = data.get('unit', product.unit)
    product.specs = data.get('specs', product.specs)
    product.is_preorder = data.get('is_preorder', product.is_preorder)
    if 'preorder_note' in data:
        product.preorder_note = normalize_text(data.get('preorder_note'))
    if 'processing_options' in data:
        product.processing_options = serialize_processing_options(data.get('processing_options'))
    product.is_active = data.get('is_active', product.is_active)
    product.is_recommend = data.get('is_recommend', product.is_recommend)
    product.sort_order = data.get('sort_order', product.sort_order)
    
    if 'total_stock' in data or 'warning_stock' in data:
        stock = product.stock
        if not stock:
            stock = ProductStock(product_id=product.id)
            db.session.add(stock)
        if 'total_stock' in data:
            stock.total_stock = data['total_stock']
        if 'warning_stock' in data:
            stock.warning_stock = data['warning_stock']

    db.session.commit()
    return jsonify({"message": "Product updated successfully"}), 200

@admin_bp.route('/products/<int:product_id>', methods=['DELETE'])
def delete_product(product_id):
    from models import Product
    product = Product.query.get_or_404(product_id)
    product.is_active = False
    db.session.commit()
    return jsonify({"message": "Product disabled successfully"}), 200


@admin_bp.route('/products/batch', methods=['DELETE'])
def batch_delete_products():
    from models import Product

    data = request.get_json(silent=True)
    ids = data.get('ids') if isinstance(data, dict) else None
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 200
            or any(type(item) is not int or item <= 0 for item in ids)
            or len(set(ids)) != len(ids)):
        return jsonify({'message': '请选择 1 至 200 个不重复的有效商品'}), 400

    products = Product.query.filter(Product.id.in_(ids)).with_for_update().all()
    if len(products) != len(ids) or any(not product.is_active for product in products):
        db.session.rollback()
        return jsonify({'message': '所选商品已变化，请刷新列表后重新选择'}), 409

    for product in products:
        product.is_active = False
    db.session.commit()
    return jsonify({'message': '所选商品已下架', 'count': len(products)}), 200


@admin_bp.route('/products/batch/category', methods=['PUT'])
def batch_update_product_category():
    from models import Category, Product

    data = request.get_json(silent=True)
    ids = data.get('ids') if isinstance(data, dict) else None
    category_id = data.get('category_id') if isinstance(data, dict) else None
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 2000
            or any(type(item) is not int or item <= 0 for item in ids)
            or len(set(ids)) != len(ids)
            or type(category_id) is not int or category_id <= 0):
        return jsonify({'message': '请选择有效商品和目标分类'}), 400

    category = db.session.get(Category, category_id)
    if not category or not category.is_active:
        return jsonify({'message': '目标分类不存在或已停用，请重新选择'}), 409

    products = Product.query.filter(Product.id.in_(ids)).with_for_update().all()
    if len(products) != len(ids):
        db.session.rollback()
        return jsonify({'message': '所选商品已变化，请刷新列表后重新选择'}), 409

    for product in products:
        product.category_id = category_id
    db.session.commit()
    return jsonify({'message': '商品分类已更新', 'count': len(products),
                    'category_id': category_id, 'category_name': category.name}), 200

# ==================== 库存管理 ====================

@admin_bp.route('/products/<int:product_id>/stock', methods=['PUT'])
def update_stock(product_id):
    from models import Product, ProductStock
    product = Product.query.get_or_404(product_id)
    data = request.get_json()

    stock = product.stock
    if not stock:
        stock = ProductStock(product_id=product.id)
        db.session.add(stock)

    stock.total_stock = data.get('total_stock', stock.total_stock)
    stock.warning_stock = data.get('warning_stock', stock.warning_stock)

    db.session.commit()
    return jsonify({
        "message": "Stock updated successfully",
        "product_id": product_id,
        "total_stock": stock.total_stock
    }), 200

@admin_bp.route('/products/<int:product_id>/stock/increase', methods=['POST'])
def increase_stock(product_id):
    from models import Product, ProductStock
    product = Product.query.get_or_404(product_id)
    data = request.get_json()

    quantity = data.get('quantity', 0)
    if quantity <= 0:
        return jsonify({"message": "Quantity must be greater than 0"}), 400

    stock = product.stock
    if not stock:
        stock = ProductStock(product_id=product.id, total_stock=0)
        db.session.add(stock)

    stock.total_stock += quantity
    db.session.commit()

    return jsonify({
        "message": "Stock increased successfully",
        "product_id": product_id,
        "added_quantity": quantity,
        "new_total_stock": stock.total_stock
    }), 200

@admin_bp.route('/stock/overview', methods=['GET'])
def get_stock_overview():
    from models import ProductStock
    stocks = ProductStock.query.all()
    warning_products = []
    normal_products = []

    for stock in stocks:
        available_stock = stock.total_stock - stock.lock_stock
        product_info = {
            'product_id': stock.product_id,
            'product_name': stock.product.name if stock.product else None,
            'total_stock': stock.total_stock,
            'lock_stock': stock.lock_stock,
            'available_stock': available_stock,
            'warning_stock': stock.warning_stock
        }
        if available_stock <= stock.warning_stock:
            warning_products.append(product_info)
        else:
            normal_products.append(product_info)

    return jsonify({
        "total_products": len(stocks),
        "warning_products_count": len(warning_products),
        "warning_products": warning_products,
        "normal_products": normal_products
    }), 200
