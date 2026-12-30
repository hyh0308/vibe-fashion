import hmac
import re
import secrets
import sqlite3
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4

import httpx
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from postgrest.exceptions import APIError
from supabase import ClientOptions, SupabaseException, create_client

from routes.auth import login_required, user_supabase_client
from routes.order_status import ORDER_STATUS_BADGES
from routes.payment import (
    PaymentProblem,
    TossPaymentProblem,
    cancel_toss_payment,
    confirm_toss_payment,
    finalize_toss_payment,
)

shop = Blueprint("shop", __name__)

FREE_SHIPPING_THRESHOLD = 50000
SHIPPING_FEE = 3000
# 처음 실행할 때 보여 줄 예시 상품 네 개입니다.
PRODUCTS = [
    {
        "id": 1,
        "name": "모던 오버핏 블레이저",
        "category": "아우터",
        "price": 89000,
        "stock": 12,
        "tag": "BEST",
        "image": "https://picsum.photos/seed/vibe-jacket/700/900",
    },
    {
        "id": 2,
        "name": "데일리 코튼 셔츠",
        "category": "상의",
        "price": 49000,
        "stock": 12,
        "tag": "NEW",
        "image": "https://picsum.photos/seed/vibe-shirt/700/900",
    },
    {
        "id": 3,
        "name": "클래식 스트레이트 데님",
        "category": "하의",
        "price": 59000,
        "stock": 12,
        "tag": "BEST",
        "image": "https://picsum.photos/seed/vibe-denim/700/900",
    },
    {
        "id": 4,
        "name": "소프트 니트 가디건",
        "category": "아우터",
        "price": 29000,
        "stock": 12,
        "tag": "NEW",
        "image": "https://picsum.photos/seed/vibe-knit/700/900",
    },
]


@shop.before_app_request
def protect_forms():
    """POST 요청에 세션별 CSRF 토큰이 있는지 확인합니다."""
    if request.method == "POST" and request.endpoint not in ("shop.add_to_cart_api", "shop.create_order_api"):
        if not valid_csrf_token():
            abort(400, description="요청을 확인할 수 없습니다. 페이지를 새로고침해 주세요.")


def valid_csrf_token():
    submitted_token = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
    saved_token = session.get("csrf_token", "")
    return bool(saved_token and submitted_token.isascii() and hmac.compare_digest(submitted_token, saved_token))


@shop.after_request
def protect_private_response(response):
    if session.get("user_id"):
        response.headers["Cache-Control"] = "no-store"
    return response


@shop.app_context_processor
def add_template_helpers():
    """템플릿에서 공통으로 쓰는 값과 함수를 전달합니다."""
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)

    cart_count = getattr(g, "cart_count", None)
    if session.get("user_id") and request.blueprint == "shop":
        try:
            response = user_supabase_client().table("carts").select("quantity").execute()
            cart_count = sum(item["quantity"] for item in response.data)
        except (APIError, httpx.HTTPError):
            current_app.logger.error("장바구니 수량을 조회하지 못했습니다.")
    return {
        "csrf_token": session["csrf_token"],
        "cart_count": cart_count,
        "format_price": lambda value: f"{value:,}",
        "free_shipping_threshold": FREE_SHIPPING_THRESHOLD,
        "shipping_fee": lambda subtotal: (
            0 if subtotal >= FREE_SHIPPING_THRESHOLD else SHIPPING_FEE
        ),
    }


@shop.get("/")
def index():
    """상품을 검색하고 카테고리별로 보여 줍니다."""
    return render_catalog(get_featured_products())


@shop.get("/products")
def product_list():
    """활성 상품 전체를 검색하고 카테고리별로 보여 줍니다."""
    return render_catalog(get_catalog_products(), all_products=True)


def render_catalog(products, all_products=False):
    category = request.args.get("category", "")
    query = request.args.get("q", "").strip()
    categories = sorted(
        {item["category"] for item in products if item["category"]}
    )

    if category:
        products = [item for item in products if item["category"] == category]
    if query:
        products = [
            item
            for item in products
            if query.casefold() in item["name"].casefold()
            or query.casefold() in item["category"].casefold()
        ]

    return render_template(
        "index.html",
        products=products,
        categories=categories,
        active_category=category,
        query=query,
        all_products=all_products,
    )


def public_supabase_client():
    url = current_app.config["SUPABASE_URL"]
    key = current_app.config["SUPABASE_PUBLISHABLE_KEY"]
    if not url or not key:
        raise RuntimeError("Supabase URL 또는 publishable key가 설정되지 않았습니다.")
    return create_client(url, key)


def active_product(client, product_id):
    rows = client.table("products").select(
        "id,name,price,sale_price,thumbnail_url"
    ).eq("id", str(product_id)).eq("is_active", True).limit(1).execute().data
    if not rows:
        abort(404)
    return rows[0]


@shop.get("/products/<uuid:product_id>")
def product_detail(product_id):
    try:
        client = public_supabase_client()
        product = active_product(client, product_id)
        colors = client.table("product_colors").select("color").eq(
            "product_id", str(product_id)
        ).order("color").execute().data
    except (APIError, httpx.HTTPError, RuntimeError):
        current_app.logger.error("상품 정보를 조회하지 못했습니다.")
        abort(503, description="상품 정보를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")
    return render_template("product_detail.html", product=product, colors=colors)


@shop.get("/products/<uuid:product_id>/options")
@shop.get("/api/products/<uuid:product_id>/sizes")
def product_options(product_id):
    color = request.args.get("color", "")
    if not color.strip():
        abort(400, description="색상을 선택해 주세요.")
    try:
        client = public_supabase_client()
        product = active_product(client, product_id)
        options = client.table("product_options").select(
            "id,size,stock,additional_price"
        ).eq("product_id", str(product_id)).eq("color", color).order("size").execute().data
    except (APIError, httpx.HTTPError, RuntimeError):
        current_app.logger.error("상품 옵션을 조회하지 못했습니다.")
        abort(503, description="상품 옵션을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")
    base_price = product["sale_price"] if product["sale_price"] is not None else product["price"]
    return jsonify([
        {
            **option,
            "unit_price": format(
                Decimal(str(base_price)) + Decimal(str(option["additional_price"])), "f"
            ),
        }
        for option in options
    ])


def add_cart_option(client, user_id, option_id, requested_quantity, product_id=None):
    # 동시 요청으로 장바구니가 바뀌면 재고와 수량을 다시 확인합니다.
    for _ in range(3):
        query = client.table("product_options").select("id,product_id,stock").eq("id", option_id)
        if product_id is not None:
            query = query.eq("product_id", str(product_id))
        options = query.execute().data
        if not options:
            return "missing", None
        option = options[0]
        stock = option["stock"]
        if requested_quantity > stock:
            return "stock", stock
        rows = client.table("carts").select("id,quantity").eq(
            "profile_id", user_id
        ).eq("option_id", option_id).execute().data
        quantity = (rows[0]["quantity"] if rows else 0) + requested_quantity
        if quantity > stock:
            return "stock", stock
        if quantity > 99:
            return "limit", None
        if rows:
            changed = client.table("carts").update({"quantity": quantity}).eq(
                "id", rows[0]["id"]
            ).eq("profile_id", user_id).eq("quantity", rows[0]["quantity"]).execute().data
        else:
            changed = client.table("carts").upsert({
                "profile_id": user_id, "product_id": option["product_id"],
                "option_id": option_id, "quantity": requested_quantity,
            }, on_conflict="profile_id,option_id", ignore_duplicates=True).execute().data
        if changed:
            return "ok", None
    return "conflict", None


def parse_cart_quantity(quantity):
    if isinstance(quantity, bool) or not isinstance(quantity, (str, int)):
        raise ValueError
    quantity_text = str(quantity).strip()
    if not quantity_text.isascii() or not quantity_text.isdecimal():
        raise ValueError
    quantity = int(quantity_text)
    if quantity < 1:
        raise ValueError
    return quantity


@shop.post("/cart/add")
@login_required
def add_to_cart_api():
    if not valid_csrf_token():
        return jsonify(success=False, message="요청을 확인할 수 없습니다. 페이지를 새로고침해 주세요."), 400
    data = request.get_json(silent=True) if request.is_json else request.form
    if not isinstance(data, Mapping):
        return jsonify(success=False, message="요청 내용을 확인해 주세요."), 400
    option_id = data.get("option_id")
    quantity = data.get("quantity")
    try:
        if not isinstance(option_id, str):
            raise ValueError
        option_id = str(UUID(option_id))
        quantity = parse_cart_quantity(quantity)
    except ValueError:
        return jsonify(success=False, message="상품 옵션과 수량을 확인해 주세요."), 400

    try:
        result, stock = add_cart_option(
            user_supabase_client(), session["user_id"], option_id, quantity
        )
    except (APIError, httpx.HTTPError):
        current_app.logger.error("장바구니에 상품을 추가하지 못했습니다.")
        return jsonify(success=False, message="장바구니 처리 결과를 확인하지 못했습니다. 장바구니를 확인해 주세요."), 503
    if result == "stock":
        return jsonify(success=False, message=f"재고가 부족합니다(현재 {stock}개)"), 409
    if result == "missing":
        return jsonify(success=False, message="상품 옵션을 찾을 수 없습니다."), 404
    if result == "limit":
        return jsonify(success=False, message="한 옵션은 장바구니에 최대 99개까지 담을 수 있습니다."), 400
    if result == "conflict":
        current_app.logger.warning("장바구니 동시 변경으로 추가하지 못했습니다.")
        return jsonify(success=False, message="장바구니가 변경되었습니다. 다시 시도해 주세요."), 409
    if result == "ok":
        return jsonify(success=True, message="장바구니에 담겼습니다")
    current_app.logger.error("장바구니 처리 결과가 유효하지 않습니다.")
    return jsonify(success=False, message="장바구니를 변경하지 못했습니다. 다시 시도해 주세요."), 503


@shop.post("/cart/add/<uuid:product_id>")
@login_required
def add_to_cart(product_id):
    destination = (
        url_for("shop.product_detail", product_id=product_id)
        if request.form.get("source") == "detail" else url_for("shop.index")
    )
    try:
        option_id = str(UUID(request.form.get("option_id", "")))
    except (ValueError, TypeError):
        abort(400, description="상품 옵션을 선택해 주세요.")
    try:
        requested_quantity = int(request.form.get("quantity", "1"))
    except (ValueError, TypeError):
        abort(400, description="수량을 확인해 주세요.")
    if not 1 <= requested_quantity <= 10:
        abort(400, description="수량은 1개부터 10개까지 선택해 주세요.")
    try:
        result, _ = add_cart_option(
            user_supabase_client(), session["user_id"], option_id, requested_quantity, product_id
        )
    except (APIError, httpx.HTTPError):
        current_app.logger.error("장바구니에 상품을 추가하지 못했습니다.")
        flash("장바구니 처리 결과를 확인하지 못했습니다. 장바구니를 확인해 주세요.", "error")
        return redirect(destination)
    if result in ("missing", "stock", "limit"):
        flash("선택한 상품의 재고가 부족해요.", "error")
        return redirect(destination)
    if result == "conflict":
        current_app.logger.warning("장바구니 동시 변경으로 추가하지 못했습니다.")
        flash("장바구니가 변경되었습니다. 다시 시도해 주세요.", "error")
        return redirect(destination)
    if result == "ok":
        flash("상품을 장바구니에 담았어요.", "success")
    else:
        current_app.logger.error("장바구니 처리 결과가 유효하지 않습니다.")
        flash("장바구니를 변경하지 못했습니다. 다시 시도해 주세요.", "error")
    return redirect(destination)


@shop.get("/cart")
@login_required
def view_cart():
    """장바구니 상품과 금액을 보여 줍니다."""
    items = get_cart_items()
    return render_template(
        "cart.html",
        items=items,
        total=sum(item["subtotal"] for item in items),
    )


@shop.patch("/cart/<uuid:cart_id>")
@login_required
def update_cart_item_api(cart_id):
    if not valid_csrf_token():
        return jsonify(success=False, message="요청을 확인할 수 없습니다. 페이지를 새로고침해 주세요."), 400
    data = request.get_json(silent=True) if request.is_json else request.form
    try:
        if not isinstance(data, Mapping):
            raise ValueError
        quantity = parse_cart_quantity(data.get("quantity"))
    except ValueError:
        return jsonify(success=False, message="수량을 확인해 주세요."), 400

    try:
        client = user_supabase_client()
        rows = client.table("carts").select(
            "id,quantity,product:products!carts_product_id_fkey(price,sale_price),"
            "option:product_options!cart_option_product_fk(stock,additional_price)"
        ).eq("id", str(cart_id)).eq("profile_id", session["user_id"]).execute().data
        if not rows:
            return jsonify(success=False, message="장바구니 상품을 찾을 수 없습니다."), 404
        item = rows[0]
        product, option = item["product"], item["option"]
        if not product or not option:
            return jsonify(success=False, message="판매 중지 상품은 수량을 변경할 수 없습니다."), 409
        stock = option["stock"]
        if quantity > stock:
            return jsonify(success=False, message=f"재고가 부족합니다(현재 {stock}개)", stock=stock), 409
        if quantity > 99:
            return jsonify(success=False, message="한 옵션은 장바구니에 최대 99개까지 담을 수 있습니다."), 400
        price = product["sale_price"] if product["sale_price"] is not None else product["price"]
        subtotal = (price + option["additional_price"]) * quantity
        changed = client.table("carts").update({"quantity": quantity}).eq(
            "id", str(cart_id)
        ).eq("profile_id", session["user_id"]).eq("quantity", item["quantity"]).execute().data
    except (APIError, httpx.HTTPError):
        current_app.logger.error("장바구니 수량을 변경하지 못했습니다.")
        return jsonify(success=False, message="장바구니 처리 결과를 확인하지 못했습니다. 장바구니를 확인해 주세요."), 503
    if not changed:
        return jsonify(success=False, message="장바구니가 변경되었습니다. 다시 시도해 주세요."), 409
    return jsonify(success=True, subtotal=subtotal)


@shop.post("/cart/update")
@login_required
def update_cart():
    """장바구니 수량을 재고 수량 안에서 변경합니다."""
    items = get_cart_items()
    quantities = {}
    for item in items:
        try:
            quantity = int(request.form.get(f"quantity_{item['id']}", ""))
        except ValueError:
            abort(400, description="수량을 확인해 주세요.")
        if quantity < 0 or quantity > min(item["stock"], 99):
            flash("상품 수량과 재고를 확인해 주세요.", "error")
            return redirect(url_for("shop.view_cart"))
        quantities[item["id"]] = (quantity, item["quantity"])
    try:
        client = user_supabase_client()
        for item_id, (quantity, previous) in quantities.items():
            query = client.table("carts")
            if quantity:
                query = query.update({"quantity": quantity})
            else:
                query = query.delete()
            changed = query.eq("id", item_id).eq("profile_id", session["user_id"]).eq(
                "quantity", previous
            ).execute().data
            if not changed:
                raise RuntimeError("장바구니가 변경되었습니다.")
    except (APIError, httpx.HTTPError, RuntimeError):
        current_app.logger.error("장바구니 수량을 변경하지 못했습니다.")
        flash("일부 장바구니 수량을 변경하지 못했습니다. 다시 확인해 주세요.", "error")
        return redirect(url_for("shop.view_cart"))
    flash("장바구니를 업데이트했어요.", "success")
    return redirect(url_for("shop.view_cart"))


@shop.post("/cart/remove/<uuid:cart_id>")
@login_required
def remove_from_cart(cart_id):
    """장바구니에서 상품 하나를 삭제합니다."""
    try:
        rows = delete_cart_item(cart_id)
        if not rows:
            raise RuntimeError("장바구니 상품을 찾을 수 없습니다.")
    except (APIError, httpx.HTTPError, RuntimeError):
        current_app.logger.error("장바구니 상품을 삭제하지 못했습니다.")
        flash("장바구니를 변경하지 못했습니다. 다시 시도해 주세요.", "error")
        return redirect(url_for("shop.view_cart"))
    flash("상품을 장바구니에서 삭제했어요.", "success")
    return redirect(url_for("shop.view_cart"))


def delete_cart_item(cart_id):
    return user_supabase_client().table("carts").delete().eq(
        "id", str(cart_id)
    ).eq("profile_id", session["user_id"]).execute().data


@shop.delete("/cart/<uuid:cart_id>")
@login_required
def delete_cart_item_api(cart_id):
    if not valid_csrf_token():
        return jsonify(success=False, message="요청을 확인할 수 없습니다. 페이지를 새로고침해 주세요."), 400
    try:
        rows = delete_cart_item(cart_id)
    except (APIError, httpx.HTTPError):
        current_app.logger.error("장바구니 상품을 삭제하지 못했습니다.")
        return jsonify(success=False, message="삭제 결과를 확인하지 못했습니다. 장바구니를 새로고침해 확인해 주세요."), 503
    if not rows:
        return jsonify(success=False, message="장바구니 상품을 찾을 수 없습니다."), 404
    return jsonify(success=True)


def test_checkout_enabled():
    test_url = current_app.config["CHECKOUT_TEST_SUPABASE_URL"].strip().rstrip("/")
    production_url = current_app.config["CHECKOUT_PRODUCTION_SUPABASE_URL"].strip().rstrip("/")
    current_url = current_app.config["SUPABASE_URL"].strip().rstrip("/")
    return bool(test_url and production_url and test_url != production_url and current_url == test_url)


def test_payment_ready():
    return not test_payment_issues()


def test_payment_issues():
    test_url = current_app.config["CHECKOUT_TEST_SUPABASE_URL"].strip().rstrip("/")
    production_url = current_app.config["CHECKOUT_PRODUCTION_SUPABASE_URL"].strip().rstrip("/")
    current_url = current_app.config["SUPABASE_URL"].strip().rstrip("/")
    issues = []
    if not test_url:
        issues.append("테스트 주문 DB 주소가 설정되지 않았습니다.")
    if not production_url:
        issues.append("운영 주문 DB 주소가 설정되지 않았습니다.")
    elif test_url and test_url == production_url:
        issues.append("테스트 DB와 운영 DB 주소가 같습니다.")
    if test_url and current_url != test_url:
        issues.append("앱의 DB 주소가 테스트 주문 DB와 다릅니다.")
    if not current_app.config["CHECKOUT_TEST_SECRET_KEY"].strip():
        issues.append("테스트 주문 서버 키가 설정되지 않았습니다.")
    client_key = current_app.config["TOSS_CLIENT_KEY"].strip()
    secret_key = current_app.config["TOSS_SECRET_KEY"].strip()
    if not client_key.startswith("test_"):
        issues.append("토스페이먼츠 테스트 클라이언트 키가 설정되지 않았습니다.")
    if not secret_key.startswith("test_"):
        issues.append("토스페이먼츠 테스트 시크릿 키가 설정되지 않았습니다.")
    return issues


def demo_payment_ready():
    test_url = current_app.config["CHECKOUT_TEST_SUPABASE_URL"].strip().rstrip("/")
    production_url = current_app.config["CHECKOUT_PRODUCTION_SUPABASE_URL"].strip().rstrip("/")
    current_url = current_app.config["SUPABASE_URL"].strip().rstrip("/")
    return bool(
        current_app.config["TOSS_DEMO_CHECKOUT_ENABLED"].strip().lower() == "true"
        and test_url and production_url and test_url != production_url
        and current_url == production_url
        and current_app.config["TOSS_CLIENT_KEY"].strip().startswith("test_gck_")
        and current_app.config["TOSS_SECRET_KEY"].strip().startswith("test_gsk_")
    )


def unpaid_checkout_issues():
    test_url = current_app.config["CHECKOUT_TEST_SUPABASE_URL"].strip().rstrip("/")
    production_url = current_app.config["CHECKOUT_PRODUCTION_SUPABASE_URL"].strip().rstrip("/")
    current_url = current_app.config["SUPABASE_URL"].strip().rstrip("/")
    issues = []
    if not production_url:
        issues.append("운영 주문 DB 주소가 설정되지 않았습니다.")
    elif current_url != production_url:
        issues.append("앱의 DB 주소와 운영 주문 DB 주소가 다릅니다.")
    elif test_url == production_url:
        issues.append("테스트 DB와 운영 DB 주소가 같습니다.")
    if current_app.config["CHECKOUT_UNPAID_ENABLED"].strip().lower() != "true":
        issues.append("미결제 주문 기능이 활성화되지 않았습니다.")
    if not current_app.config["CHECKOUT_UNPAID_SECRET_KEY"].strip():
        issues.append("운영 주문 서버 키가 설정되지 않았습니다.")
    return issues


def unpaid_checkout_ready():
    return not unpaid_checkout_issues()


class OrderCreateProblem(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.message = message
        self.status = status


def create_pending_order(client, name, phone, address):
    try:
        rows = client.rpc("create_pending_order", {
            "recipient": name, "phone": phone, "address": address,
        }).execute().data
    except APIError as error:
        messages = {
            "ORDER_EMPTY_CART": ("장바구니가 비어 있습니다.", 400),
            "ORDER_INVALID_DELIVERY": ("배송 정보를 확인해 주세요.", 400),
            "ORDER_INVALID_CART": ("상품 수량과 재고를 확인해 주세요.", 409),
        }
        if error.code == "P0001" and error.message in messages:
            message, status = messages[error.message]
            raise OrderCreateProblem(message, status)
        if error.code == "23505" and (
            "test_one_pending_order_per_user" in error.message
            or "unpaid_one_pending_order_per_user" in error.message
        ):
            raise OrderCreateProblem("처리되지 않은 주문이 있습니다. 관리자에게 문의해 주세요.", 409)
        current_app.logger.error("주문 생성 요청이 거부되었습니다.")
        raise OrderCreateProblem("주문 생성 결과를 확인하지 못했습니다. 중복 생성 방지를 위해 관리자에게 문의해 주세요.", 503)
    except httpx.HTTPError:
        current_app.logger.error("주문 생성 결과를 확인하지 못했습니다.")
        raise OrderCreateProblem("주문 생성 결과를 확인하지 못했습니다. 중복 생성 방지를 위해 관리자에게 문의해 주세요.", 503)
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
        current_app.logger.error("주문 생성 결과가 유효하지 않습니다.")
        raise OrderCreateProblem("주문 생성 결과를 확인하지 못했습니다. 중복 생성 방지를 위해 관리자에게 문의해 주세요.", 503)
    order_id, order_number = rows[0].get("order_id"), rows[0].get("order_number")
    if not isinstance(order_id, str) or not order_id or not isinstance(order_number, str) or not order_number:
        current_app.logger.error("주문 생성 결과가 유효하지 않습니다.")
        raise OrderCreateProblem("주문 생성 결과를 확인하지 못했습니다. 중복 생성 방지를 위해 관리자에게 문의해 주세요.", 503)
    return order_id, order_number


def toss_order_details(client, order_id, order_number, user_id):
    try:
        orders = client.table("orders").select(
            "id,order_number,status,payment_attempt_id"
        ).eq("id", order_id).eq("order_number", order_number).eq(
            "profile_id", user_id
        ).execute().data
        if (
            not orders or orders[0].get("status") != "pending"
            or orders[0].get("payment_attempt_id") is not None
        ):
            raise PaymentProblem("결제 대기 주문을 확인할 수 없습니다.")
        items = client.table("order_items").select(
            "product_name,quantity,price"
        ).eq("order_id", order_id).order("id").execute().data
    except PaymentProblem:
        raise
    except (APIError, httpx.HTTPError, KeyError, TypeError, IndexError):
        current_app.logger.error("토스페이먼츠 주문 정보를 확인하지 못했습니다.")
        raise PaymentProblem("주문 정보를 확인하지 못했습니다. 다시 시도해 주세요.", 503)

    if not isinstance(items, list) or not items or len(items) > 100:
        raise PaymentProblem("주문 상품을 확인할 수 없습니다.")
    subtotal = Decimal(0)
    total_quantity = 0
    for item in items:
        name, quantity = item.get("product_name"), item.get("quantity")
        try:
            price = Decimal(str(item.get("price")))
        except (InvalidOperation, ValueError):
            raise PaymentProblem("주문 금액을 확인할 수 없습니다.")
        if (
            not isinstance(name, str) or not name.strip()
            or not isinstance(quantity, int) or isinstance(quantity, bool) or not 1 <= quantity <= 99
            or not price.is_finite() or price < 0
        ):
            raise PaymentProblem("주문 상품 또는 금액을 확인할 수 없습니다.")
        subtotal += price * quantity
        total_quantity += quantity
    amount = subtotal + (0 if subtotal >= FREE_SHIPPING_THRESHOLD else SHIPPING_FEE)
    if amount <= 0 or amount > 9007199254740991 or amount != amount.to_integral_value():
        raise PaymentProblem("결제 금액을 확인할 수 없습니다.")
    order_name = items[0]["product_name"].strip()
    if len(items) > 1:
        order_name = f"{order_name} 외 {total_quantity - items[0]['quantity']}개"
    return order_name[:100], int(amount)


def render_toss_checkout(client, order_id, order_number, user_id):
    order_name, amount = toss_order_details(client, order_id, order_number, user_id)
    memos = session.setdefault("toss_payment_memos", {})
    if request.method == "POST":
        memos[order_number] = request.form.get("memo", "").strip()[:500]
    return render_template(
        "toss_payment.html",
        client_key=current_app.config["TOSS_CLIENT_KEY"].strip(),
        customer_key=f"customer_{secrets.token_hex(16)}",
        order_id=order_number,
        order_name=order_name,
        amount=amount,
        success_url=f'{current_app.config["SITE_URL"]}{url_for("shop.toss_payment_success")}',
        fail_url=f'{current_app.config["SITE_URL"]}{url_for("shop.toss_payment_fail")}',
    )


def render_demo_checkout(items, total):
    try:
        amount = Decimal(str(total))
    except (InvalidOperation, ValueError):
        raise PaymentProblem("테스트 결제 금액을 확인할 수 없습니다.")
    if not amount.is_finite() or amount <= 0 or amount > 9007199254740991 or amount != amount.to_integral_value():
        raise PaymentProblem("테스트 결제 금액을 확인할 수 없습니다.")
    order_name = items[0]["name"].strip()
    if len(items) > 1:
        order_name = f"{order_name} 외 {sum(item['quantity'] for item in items[1:])}개"
    order_number = str(uuid4())
    session["toss_demo_order"] = {
        "order_id": order_number,
        "user_id": session["user_id"],
        "amount": int(amount),
        "status": "ready",
    }
    return render_template(
        "toss_payment.html",
        client_key=current_app.config["TOSS_CLIENT_KEY"].strip(),
        customer_key=f"customer_{secrets.token_hex(16)}",
        order_id=order_number,
        order_name=order_name[:100],
        amount=int(amount),
        success_url=f'{current_app.config["SITE_URL"]}{url_for("shop.demo_payment_success")}',
        fail_url=f'{current_app.config["SITE_URL"]}{url_for("shop.demo_payment_fail")}',
        demo_checkout=True,
    )


@shop.get("/payment/demo/success")
@login_required
def demo_payment_success():
    if not demo_payment_ready():
        abort(403, description="테스트 결제 환경이 설정되지 않았습니다.")
    order = session.get("toss_demo_order")
    payment_key = request.args.get("paymentKey", "")
    order_id = request.args.get("orderId", "")
    amount = request.args.get("amount", "")
    if (
        not isinstance(order, dict) or order.get("user_id") != session["user_id"]
        or not payment_key or len(payment_key) > 200
        or order.get("order_id") != order_id
        or not re.fullmatch(r"[0-9]+", amount)
        or str(order.get("amount")) != amount
    ):
        abort(400, description="테스트 결제 정보를 확인할 수 없습니다.")
    if order.get("status") == "paid" and order.get("payment_key") == payment_key:
        return render_template("toss_demo_complete.html", amount=order["amount"])
    if order.get("status") != "ready":
        abort(409, description="테스트 결제 상태를 확인해 주세요.")
    try:
        payment = confirm_toss_payment(
            current_app.config["TOSS_SECRET_KEY"].strip(), payment_key, order_id, order["amount"]
        )
    except TossPaymentProblem as error:
        session["toss_demo_order"] = {**order, "status": "uncertain" if error.uncertain else "failed"}
        flash(error.message, "error")
        return redirect(url_for("shop.view_cart"))
    if (
        payment.get("paymentKey") != payment_key
        or payment.get("orderId") != order_id
        or payment.get("totalAmount") != order["amount"]
        or payment.get("status") != "DONE"
    ):
        current_app.logger.error("테스트 결제 승인 결과가 일치하지 않습니다.")
        session["toss_demo_order"] = {**order, "status": "uncertain"}
        abort(502, description="테스트 결제 결과를 확인하지 못했습니다.")
    session["toss_demo_order"] = {**order, "status": "paid", "payment_key": payment_key}
    return render_template("toss_demo_complete.html", amount=order["amount"])


@shop.get("/payment/demo/fail")
@login_required
def demo_payment_fail():
    flash("테스트 결제가 완료되지 않았습니다. 실제 주문과 청구는 없습니다.", "error")
    return redirect(url_for("shop.view_cart"))


def checkout_service_client():
    if unpaid_checkout_ready():
        key = current_app.config["CHECKOUT_UNPAID_SECRET_KEY"].strip()
    elif test_payment_ready():
        key = current_app.config["CHECKOUT_TEST_SECRET_KEY"]
    else:
        raise PaymentProblem("주문 환경이 설정되지 않았습니다.", 503)
    try:
        return create_client(
            current_app.config["SUPABASE_URL"], key,
            options=ClientOptions(persist_session=False, auto_refresh_token=False),
        )
    except (SupabaseException, httpx.HTTPError, ValueError):
        current_app.logger.error("주문 서버에 연결하지 못했습니다.")
        raise PaymentProblem("주문 환경을 확인해 주세요.", 503)


def lock_toss_order(order_id, user_id, payment_key):
    try:
        service = checkout_service_client()
        rows = service.table("orders").update({
            "payment_attempt_id": str(uuid4()), "toss_payment_key": payment_key,
        }).eq("id", order_id).eq("profile_id", user_id).eq(
            "status", "pending"
        ).is_("payment_attempt_id", "null").execute().data
        if len(rows) != 1:
            locked = service.table("orders").select("id").eq(
                "id", order_id
            ).eq("profile_id", user_id).eq("status", "pending").eq(
                "toss_payment_key", payment_key
            ).execute().data
            if not locked:
                current_app.logger.error("승인 결과가 불확실한 주문을 잠그지 못했습니다.")
    except (APIError, SupabaseException, httpx.HTTPError, PaymentProblem, TypeError):
        current_app.logger.error("승인 결과가 불확실한 주문을 잠그지 못했습니다.")


@shop.post("/order/create")
@login_required
def create_order_api():
    if not valid_csrf_token():
        return jsonify(success=False, message="요청을 확인할 수 없습니다. 페이지를 새로고침해 주세요."), 400
    if not (test_checkout_enabled() or unpaid_checkout_ready()):
        return jsonify(success=False, message="주문 생성 환경이 설정되지 않았습니다."), 403
    data = request.get_json(silent=True) if request.is_json else request.form
    if not isinstance(data, Mapping):
        return jsonify(success=False, message="배송 정보를 확인해 주세요."), 400
    name, phone, address = data.get("name"), data.get("phone"), data.get("address")
    if not all(isinstance(value, str) for value in (name, phone, address)):
        return jsonify(success=False, message="배송 정보를 확인해 주세요."), 400
    try:
        order_id, order_number = create_pending_order(user_supabase_client(), name, phone, address)
    except OrderCreateProblem as error:
        return jsonify(success=False, message=error.message), error.status
    return jsonify(success=True, order_id=order_id, order_number=order_number), 201


@shop.post("/order/<uuid:order_id>/pay")
@login_required
def pay_pending_order(order_id):
    if not test_payment_ready():
        abort(403, description="주문 환경이 설정되지 않았습니다.")
    memo = request.form.get("memo", "").strip()
    if len(memo) > 500:
        abort(400, description="배송 메모는 500자 이내로 입력해 주세요.")
    try:
        client = user_supabase_client()
        rows = client.table("orders").select(
            "id,order_number,status,payment_attempt_id"
        ).eq("id", str(order_id)).eq(
            "profile_id", session["user_id"]
        ).limit(1).execute().data
    except (APIError, httpx.HTTPError):
        current_app.logger.error("결제 대기 주문을 조회하지 못했습니다.")
        abort(503, description="주문을 조회하지 못했습니다. 잠시 후 다시 시도해 주세요.")
    if (
        not rows or rows[0].get("status") != "pending"
        or rows[0].get("payment_attempt_id") is not None
    ):
        abort(404)
    return render_toss_checkout(
        client, str(order_id), rows[0]["order_number"], session["user_id"]
    )


@shop.get("/payment/retry/<order_number>")
@login_required
def retry_toss_payment(order_number):
    if not test_payment_ready():
        abort(403, description="토스페이먼츠 테스트 결제 환경이 설정되지 않았습니다.")
    try:
        client = user_supabase_client()
        rows = client.table("orders").select(
            "id,order_number,status,payment_attempt_id"
        ).eq("order_number", order_number).eq(
            "profile_id", session["user_id"]
        ).limit(1).execute().data
    except (APIError, httpx.HTTPError):
        current_app.logger.error("결제 대기 주문을 조회하지 못했습니다.")
        abort(503, description="주문을 조회하지 못했습니다. 잠시 후 다시 시도해 주세요.")
    if not rows or rows[0].get("status") != "pending" or rows[0].get("payment_attempt_id") is not None:
        abort(404)
    return render_toss_checkout(
        client, rows[0]["id"], order_number, session["user_id"]
    )


@shop.get("/payment/success")
@login_required
def toss_payment_success():
    if not test_payment_ready():
        abort(403, description="토스페이먼츠 테스트 결제 환경이 설정되지 않았습니다.")
    payment_key = request.args.get("paymentKey", "")
    order_number = request.args.get("orderId", "")
    amount_text = request.args.get("amount", "")
    if (
        not payment_key or len(payment_key) > 200
        or not order_number or len(order_number) > 64
        or not re.fullmatch(r"[0-9]+", amount_text)
    ):
        abort(400, description="결제 정보를 확인할 수 없습니다.")
    try:
        client = user_supabase_client()
        rows = client.table("orders").select(
            "id,order_number,status,payment_attempt_id,toss_payment_key"
        ).eq("order_number", order_number).eq(
            "profile_id", session["user_id"]
        ).limit(1).execute().data
    except (APIError, httpx.HTTPError):
        current_app.logger.error("결제 주문을 조회하지 못했습니다.")
        abort(503, description="주문을 조회하지 못했습니다. 다시 시도하지 말고 관리자에게 문의해 주세요.")
    if not rows:
        abort(404)
    order = rows[0]
    if order.get("status") == "paid" and order.get("toss_payment_key") == payment_key:
        return redirect(url_for("shop.order_complete_by_id", order_id=order["id"]))
    if order.get("status") != "pending" or order.get("payment_attempt_id") is not None:
        abort(409, description="주문 처리 상태를 확인해 주세요.")

    try:
        _, expected_amount = toss_order_details(
            client, order["id"], order_number, session["user_id"]
        )
    except PaymentProblem as error:
        flash(error.message, "error")
        return redirect(url_for("shop.retry_toss_payment", order_number=order_number))
    try:
        amount = int(amount_text)
    except ValueError:
        abort(400, description="결제 금액을 확인할 수 없습니다.")
    if amount != expected_amount:
        flash("결제 금액이 주문과 일치하지 않습니다. 다시 시도해 주세요.", "error")
        return redirect(url_for("shop.retry_toss_payment", order_number=order_number))

    try:
        payment = confirm_toss_payment(
            current_app.config["TOSS_SECRET_KEY"].strip(), payment_key, order_number, amount
        )
    except TossPaymentProblem as error:
        flash(error.message, "error")
        if error.uncertain:
            lock_toss_order(order["id"], session["user_id"], payment_key)
            return redirect(url_for("shop.order_complete_by_id", order_id=order["id"]))
        return redirect(url_for("shop.retry_toss_payment", order_number=order_number))

    if (
        payment.get("paymentKey") != payment_key
        or payment.get("orderId") != order_number
        or payment.get("totalAmount") != expected_amount
        or payment.get("status") != "DONE"
    ):
        current_app.logger.error("토스페이먼츠 승인 결과가 주문 정보와 일치하지 않습니다.")
        try:
            cancel_toss_payment(
                current_app.config["TOSS_SECRET_KEY"].strip(), payment_key,
                "주문 승인 정보 불일치",
            )
        except PaymentProblem:
            current_app.logger.error("승인 정보 불일치 결제를 자동 취소하지 못했습니다.")
            lock_toss_order(order["id"], session["user_id"], payment_key)
            flash("결제 결과를 확인하지 못했습니다. 다시 결제하지 말고 관리자에게 문의해 주세요.", "error")
            return redirect(url_for("shop.order_complete_by_id", order_id=order["id"]))
        flash("주문 정보가 일치하지 않아 결제를 취소했습니다. 다시 시도해 주세요.", "error")
        return redirect(url_for("shop.retry_toss_payment", order_number=order_number))

    memo = session.get("toss_payment_memos", {}).get(order_number, "")
    try:
        finalize_toss_payment(
            checkout_service_client(), order["id"], session["user_id"],
            payment_key, amount, memo,
        )
    except PaymentProblem:
        try:
            state = client.table("orders").select(
                "status,toss_payment_key"
            ).eq("id", order["id"]).eq("profile_id", session["user_id"]).limit(1).execute().data
        except (APIError, httpx.HTTPError):
            state = None
        if state and state[0].get("status") == "paid" and state[0].get("toss_payment_key") == payment_key:
            return redirect(url_for("shop.order_complete_by_id", order_id=order["id"]))
        if state is None:
            current_app.logger.error("결제 승인 후 주문 상태를 확인하지 못했습니다.")
            lock_toss_order(order["id"], session["user_id"], payment_key)
            flash("결제 승인 후 주문 처리를 확인하지 못했습니다. 다시 결제하지 말고 관리자에게 문의해 주세요.", "error")
            return redirect(url_for("shop.order_complete_by_id", order_id=order["id"]))
        try:
            cancel_toss_payment(
                current_app.config["TOSS_SECRET_KEY"].strip(), payment_key,
                "주문 처리 실패",
            )
        except PaymentProblem:
            current_app.logger.error("주문 처리 실패 결제를 자동 취소하지 못했습니다.")
            lock_toss_order(order["id"], session["user_id"], payment_key)
            flash("결제 승인 후 주문 처리를 확인하지 못했습니다. 다시 결제하지 말고 관리자에게 문의해 주세요.", "error")
        else:
            flash("주문 처리에 실패해 결제를 취소했습니다. 주문 상태를 확인한 뒤 관리자에게 문의해 주세요.", "error")
        return redirect(url_for("shop.order_complete_by_id", order_id=order["id"]))
    session.get("toss_payment_memos", {}).pop(order_number, None)
    return redirect(url_for("shop.order_complete_by_id", order_id=order["id"]))


@shop.get("/payment/fail")
@login_required
def toss_payment_fail():
    order_number = request.args.get("orderId", "")
    code = request.args.get("code", "")
    if code == "PAY_PROCESS_CANCELED":
        flash("결제를 취소했습니다. 원하면 다시 진행할 수 있습니다.", "error")
    else:
        flash("결제가 완료되지 않았습니다. 결제 정보를 확인해 주세요.", "error")
    if order_number and len(order_number) <= 64 and test_payment_ready():
        return redirect(url_for("shop.retry_toss_payment", order_number=order_number))
    return redirect(url_for("shop.view_cart"))


@shop.route("/checkout", methods=["GET", "POST"])
@shop.route("/order/checkout", methods=["GET", "POST"])
@login_required
def checkout():
    """배송 정보를 받아 재고를 확인하고 주문을 저장합니다."""
    items = get_cart_items()
    if not items:
        flash("장바구니가 비어 있어요.", "error")
        return redirect(url_for("shop.view_cart"))
    if any(item.get("unavailable") for item in items):
        flash("판매가 중지된 상품을 장바구니에서 삭제해 주세요.", "error")
        return redirect(url_for("shop.view_cart"))
    if any(item["stock"] == 0 for item in items):
        flash("품절된 상품이 있어 주문할 수 없습니다", "error")
        return redirect(url_for("shop.view_cart"))

    subtotal = sum(item["subtotal"] for item in items)
    total = subtotal + (0 if subtotal >= FREE_SHIPPING_THRESHOLD else SHIPPING_FEE)
    unpaid_order = False
    demo_checkout = demo_payment_ready()
    payment_enabled = test_payment_ready() or demo_checkout
    if payment_enabled:
        configuration_issues = []
    else:
        configuration_issues = test_payment_issues()

    if request.method == "POST":
        if not payment_enabled:
            flash("주문 환경이 설정되지 않았습니다.", "error")
            return render_template(
                "checkout.html", items=items, subtotal=subtotal, total=total,
                payment_enabled=payment_enabled, unpaid_order=unpaid_order,
                configuration_issues=configuration_issues, demo_checkout=demo_checkout,
            ), 403
        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        address = request.form.get("address", "").strip()
        memo = request.form.get("memo", "").strip()

        if not name or len(name) > 200:
            flash("수령인 이름을 확인해 주세요.", "error")
        elif not re.fullmatch(r"010-[0-9]{4}-[0-9]{4}", phone):
            flash("휴대폰 번호는 010-0000-0000 형식으로 입력해 주세요.", "error")
        elif not 5 <= len(address) <= 2000:
            flash("배송 주소는 5자 이상 입력해 주세요.", "error")
        elif len(memo) > 500:
            flash("배송 메모는 500자 이내로 입력해 주세요.", "error")
        else:
            try:
                if demo_checkout:
                    return render_demo_checkout(items, total)
                client = user_supabase_client()
                order_id, order_number = create_pending_order(client, name, phone, address)
                return render_toss_checkout(
                    client, order_id, order_number, session["user_id"]
                )
            except (OrderCreateProblem, PaymentProblem) as error:
                flash(error.message, "error")
                return redirect(url_for("shop.view_cart"))
            return redirect(url_for("shop.order_complete_by_id", order_id=order_id))

        return render_template(
            "checkout.html", items=items, subtotal=subtotal, total=total,
            payment_enabled=payment_enabled, unpaid_order=unpaid_order,
            configuration_issues=configuration_issues, demo_checkout=demo_checkout,
        ), 400

    return render_template(
        "checkout.html", items=items, subtotal=subtotal, total=total,
        payment_enabled=payment_enabled, unpaid_order=unpaid_order,
        configuration_issues=configuration_issues, demo_checkout=demo_checkout,
    )


@shop.get("/order/<reference>")
@login_required
def order_complete(reference):
    """주문 번호로 완료 화면을 보여 줍니다."""
    return render_completed_order("order_number", reference)


@shop.get("/order/complete/<uuid:order_id>")
@login_required
def order_complete_by_id(order_id):
    return render_completed_order("id", str(order_id))


def render_completed_order(field, value):
    try:
        rows = user_supabase_client().table("orders").select(
            "order_number,recipient_name,recipient_phone,shipping_address,status,payment_attempt_id,"
            "total_amount,shipping_fee,created_at,"
            "items:order_items(product_name,color,size,quantity,price)"
        ).eq(field, value).eq("profile_id", session["user_id"]).limit(1).execute().data
    except (APIError, httpx.HTTPError):
        current_app.logger.error("주문을 조회하지 못했습니다.")
        abort(503, description="주문을 조회하지 못했습니다. 잠시 후 다시 시도해 주세요.")
    if not rows:
        abort(404)
    if not rows[0].get("items"):
        current_app.logger.error("주문의 상품 정보를 조회하지 못했습니다.")
        abort(503, description="주문 상품을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")
    status_badge = ORDER_STATUS_BADGES.get(rows[0].get("status"))
    if not status_badge:
        current_app.logger.error("주문 상태를 확인하지 못했습니다.")
        abort(503, description="주문 상태를 확인하지 못했습니다. 잠시 후 다시 시도해 주세요.")
    return render_template(
        "order_complete.html", order=rows[0], status_badge=status_badge,
        test_order=test_checkout_enabled(), toss_payment_ready=test_payment_ready(),
    )


def get_cart_items():
    try:
        rows = user_supabase_client().table("carts").select(
            "id,quantity,product:products!carts_product_id_fkey"
            "(id,name,price,sale_price,thumbnail_url,category:categories(name)),"
            "option:product_options!cart_option_product_fk(id,color,size,additional_price,stock)"
        ).eq("profile_id", session["user_id"]).execute().data
    except (APIError, httpx.HTTPError):
        current_app.logger.error("장바구니를 조회하지 못했습니다.")
        abort(503, description="장바구니를 조회하지 못했습니다. 잠시 후 다시 시도해 주세요.")
    items = []
    for row in rows:
        product, option = row["product"], row["option"]
        if not product or not option:
            items.append({
                "id": row["id"], "name": "판매 중지 상품", "image": None,
                "category": "", "color": "", "size": "", "stock": 0,
                "price": 0, "quantity": row["quantity"], "subtotal": 0,
                "unavailable": True,
            })
            continue
        price = product["sale_price"] if product["sale_price"] is not None else product["price"]
        price += option["additional_price"]
        items.append({
            "id": row["id"], "name": product["name"], "image": product["thumbnail_url"],
            "category": (product["category"] or {}).get("name", ""),
            "color": option["color"], "size": option["size"], "stock": option["stock"],
            "price": price, "quantity": row["quantity"], "subtotal": price * row["quantity"],
        })
    return items


def get_db():
    """현재 요청에서 재사용할 SQLite 연결을 가져옵니다."""
    if "db" not in g:
        connection = sqlite3.connect(current_app.config["DATABASE"])
        connection.row_factory = sqlite3.Row
        g.db = connection

    return g.db


def initialize_database():
    """주문, 주문 상품, 재고 테이블을 만들고 초기 재고를 채웁니다."""
    connection = get_db()
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reference TEXT NOT NULL UNIQUE,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            address TEXT NOT NULL,
            total INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL REFERENCES orders(id),
            product_name TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            unit_price INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS inventory (
            id INTEGER PRIMARY KEY,
            stock INTEGER NOT NULL CHECK (stock >= 0)
        );
        """
    )

    # 기존 데이터베이스에도 주문 번호를 추가하고 기존 주문을 유지합니다.
    order_columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(orders)")
    }
    if "reference" not in order_columns:
        connection.execute("ALTER TABLE orders ADD COLUMN reference TEXT")
        old_orders = connection.execute(
            "SELECT id FROM orders WHERE reference IS NULL"
        ).fetchall()
        connection.executemany(
            "UPDATE orders SET reference = ? WHERE id = ?",
            [(secrets.token_urlsafe(12), row["id"]) for row in old_orders],
        )

    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_reference ON orders(reference)"
    )
    connection.executemany(
        "INSERT OR IGNORE INTO inventory (id, stock) VALUES (?, ?)",
        [(product["id"], product["stock"]) for product in PRODUCTS],
    )
    connection.commit()


def get_products():
    """데이터베이스의 현재 재고를 상품 정보와 함께 반환합니다."""
    stocks = {
        row["id"]: row["stock"]
        for row in get_db().execute("SELECT id, stock FROM inventory")
    }
    return [{**product, "stock": stocks[product["id"]]} for product in PRODUCTS]


def catalog_items(rows):
    return [
        {
            **product,
            "category": (product.get("category") or {}).get("name", ""),
            "options": [option for option in product["options"] if option["stock"] > 0],
        }
        for product in rows
    ]


def get_catalog_products():
    """활성 상품을 페이지 단위로 모두 읽어 옵니다."""
    try:
        client = public_supabase_client()
        products = []
        page_size = 500
        offset = 0
        while True:
            rows = client.table("products").select(
                "id,name,price,sale_price,thumbnail_url,category:categories(name),"
                "options:product_options(id,color,size,additional_price,stock)"
            ).eq("is_active", True).order("id").range(
                offset, offset + page_size - 1
            ).execute().data
            products.extend(rows)
            if len(rows) < page_size:
                break
            offset += page_size
        return catalog_items(products)
    except (APIError, httpx.HTTPError, RuntimeError):
        current_app.logger.error("전체 상품을 조회하지 못했습니다.")
        abort(503, description="상품 목록을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")


def get_featured_products():
    """활성화된 추천 상품을 Supabase에서 읽어 홈 카드용으로 반환합니다."""
    try:
        supabase_url = current_app.config["SUPABASE_URL"]
        publishable_key = current_app.config["SUPABASE_PUBLISHABLE_KEY"]
        if not supabase_url or not publishable_key:
            raise RuntimeError("Supabase URL 또는 publishable key가 설정되지 않았습니다.")

        response = (
            create_client(supabase_url, publishable_key)
            .table("products")
            .select(
                "id,name,price,sale_price,thumbnail_url,category:categories(name),"
                "options:product_options(id,color,size,additional_price,stock)"
            )
            .eq("is_active", True)
            .eq("is_featured", True)
            .limit(4)
            .execute()
        )

        return catalog_items(response.data or [])
    except Exception:
        current_app.logger.exception("Supabase 추천 상품 조회에 실패했습니다.")
        return []


def product_by_id(product_id):
    """상품 번호로 상품을 찾고, 없으면 404 응답을 반환합니다."""
    product = next(
        (item for item in get_products() if item["id"] == product_id),
        None,
    )
    if product is None:
        abort(404)

    return product
