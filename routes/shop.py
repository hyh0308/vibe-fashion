import hmac
import secrets
import sqlite3

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from supabase import create_client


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
    if request.method == "POST":
        submitted_token = request.form.get("csrf_token", "")
        saved_token = session.get("csrf_token", "")
        if not saved_token or not hmac.compare_digest(submitted_token, saved_token):
            abort(400, description="요청을 확인할 수 없습니다. 페이지를 새로고침해 주세요.")


@shop.app_context_processor
def add_template_helpers():
    """템플릿에서 공통으로 쓰는 값과 함수를 전달합니다."""
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)

    cart = session.get("cart", {})
    return {
        "csrf_token": session["csrf_token"],
        "cart_count": sum(cart.values()),
        "format_price": lambda value: f"{value:,}",
        "shipping_fee": lambda subtotal: (
            0 if subtotal >= FREE_SHIPPING_THRESHOLD else SHIPPING_FEE
        ),
    }


@shop.get("/")
def index():
    """상품을 검색하고 카테고리별로 보여 줍니다."""
    category = request.args.get("category", "")
    query = request.args.get("q", "").strip()
    products = get_featured_products()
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
    )


@shop.post("/cart/add/<int:product_id>")
def add_to_cart(product_id):
    """선택한 상품을 장바구니에 한 개 추가합니다."""
    product = product_by_id(product_id)
    cart = session.get("cart", {})
    product_key = str(product["id"])

    if int(cart.get(product_key, 0)) >= product["stock"]:
        flash("선택한 상품의 재고가 부족해요.", "error")
        return redirect(url_for("shop.index"))

    cart[product_key] = min(int(cart.get(product_key, 0)) + 1, 99)
    session["cart"] = cart
    flash(f"{product['name']}을(를) 장바구니에 담았어요.", "success")
    return redirect(url_for("shop.index"))


@shop.get("/cart")
def view_cart():
    """장바구니 상품과 금액을 보여 줍니다."""
    cart = session.get("cart", {})
    products = {str(item["id"]): item for item in get_products()}
    items = []

    for product_id, quantity in cart.items():
        product = products.get(product_id)
        if product:
            items.append(
                {
                    **product,
                    "quantity": quantity,
                    "subtotal": product["price"] * quantity,
                }
            )

    return render_template(
        "cart.html",
        items=items,
        total=sum(item["subtotal"] for item in items),
    )


@shop.post("/cart/update")
def update_cart():
    """장바구니 수량을 재고 수량 안에서 변경합니다."""
    cart = {}
    products = {str(item["id"]): item for item in get_products()}

    for product_id in request.form.getlist("product_id"):
        try:
            quantity = int(request.form.get(f"quantity_{product_id}", "0"))
        except ValueError:
            quantity = 0

        product = products.get(product_id)
        if quantity > 0 and product and product["stock"] > 0:
            cart[product_id] = min(quantity, product["stock"], 99)

    session["cart"] = cart
    flash("장바구니를 업데이트했어요.", "success")
    return redirect(url_for("shop.view_cart"))


@shop.post("/cart/remove/<int:product_id>")
def remove_from_cart(product_id):
    """장바구니에서 상품 하나를 삭제합니다."""
    cart = session.get("cart", {})
    cart.pop(str(product_id), None)
    session["cart"] = cart
    flash("상품을 장바구니에서 삭제했어요.", "success")
    return redirect(url_for("shop.view_cart"))


@shop.route("/checkout", methods=["GET", "POST"])
def checkout():
    """배송 정보를 받아 재고를 확인하고 주문을 저장합니다."""
    cart = session.get("cart", {})
    products = {str(item["id"]): item for item in get_products()}
    items = []

    for product_id, quantity in cart.items():
        product = products.get(product_id)
        if product:
            items.append(
                {
                    **product,
                    "quantity": quantity,
                    "subtotal": product["price"] * quantity,
                }
            )

    if not items:
        flash("장바구니가 비어 있어요.", "error")
        return redirect(url_for("shop.view_cart"))

    subtotal = sum(item["subtotal"] for item in items)
    total = subtotal + (0 if subtotal >= FREE_SHIPPING_THRESHOLD else SHIPPING_FEE)

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        address = request.form.get("address", "").strip()

        if not name or not phone or not address:
            flash("받으실 분, 연락처, 배송지를 모두 입력해 주세요.", "error")
            return render_template("checkout.html", items=items, total=total)

        connection = get_db()
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            product_ids = [item["id"] for item in items]
            placeholders = ",".join("?" for _ in product_ids)
            stock_rows = connection.execute(
                f"SELECT id, stock FROM inventory WHERE id IN ({placeholders})",
                product_ids,
            )
            available_stock = {row["id"]: row["stock"] for row in stock_rows}

            if any(
                available_stock.get(item["id"], 0) < item["quantity"]
                for item in items
            ):
                flash("재고가 부족한 상품이 있어요. 장바구니를 확인해 주세요.", "error")
                return redirect(url_for("shop.view_cart"))

            reference = secrets.token_urlsafe(12)
            cursor = connection.execute(
                """
                INSERT INTO orders (reference, customer_name, phone, address, total)
                VALUES (?, ?, ?, ?, ?)
                """,
                (reference, name, phone, address, total),
            )
            connection.executemany(
                """
                INSERT INTO order_items (order_id, product_name, quantity, unit_price)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (cursor.lastrowid, item["name"], item["quantity"], item["price"])
                    for item in items
                ],
            )
            connection.executemany(
                "UPDATE inventory SET stock = stock - ? WHERE id = ?",
                [(item["quantity"], item["id"]) for item in items],
            )

        session["cart"] = {}
        return redirect(url_for("shop.order_complete", reference=reference))

    return render_template("checkout.html", items=items, total=total)


@shop.get("/order/<reference>")
def order_complete(reference):
    """주문 번호로 완료 화면을 보여 줍니다."""
    order = get_db().execute(
        """
        SELECT reference, customer_name, total, created_at
        FROM orders
        WHERE reference = ?
        """,
        (reference,),
    ).fetchone()

    if order is None:
        abort(404)

    return render_template("order_complete.html", order=order)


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
            .select("name, price, sale_price, thumbnail_url, category:categories(name)")
            .eq("is_active", True)
            .eq("is_featured", True)
            .limit(4)
            .execute()
        )

        products = []
        for product in response.data or []:
            category = product.get("category") or {}
            price = product["sale_price"]
            if price is None:
                price = product["price"]
            products.append(
                {
                    **product,
                    "category": category.get("name", ""),
                    "price": f"{price:,}원",
                }
            )
        return products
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
