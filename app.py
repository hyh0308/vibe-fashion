import os
import re
import secrets
import tempfile
from decimal import Decimal, InvalidOperation
from functools import wraps
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from dotenv import load_dotenv
from flask import Flask, abort, current_app, g, jsonify, make_response, redirect, render_template, request, session, url_for
from postgrest.exceptions import APIError
from werkzeug.serving import WSGIRequestHandler

from routes.auth import auth, login_required, user_supabase_client
from routes.order_status import ORDER_STATUS_BADGES
from routes.session import SQLiteSessionInterface
from routes.shop import shop, initialize_database


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user_id = session.get("user_id")
        if not user_id:
            return redirect(url_for("auth.login"))
        try:
            profiles = user_supabase_client().table("profiles").select("role").eq(
                "id", user_id
            ).limit(1).execute().data
        except (APIError, httpx.HTTPError):
            current_app.logger.error("관리자 권한을 확인하지 못했습니다.")
            abort(503, description="관리자 권한을 확인하지 못했습니다.")
        if not profiles or profiles[0].get("role") != "admin":
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def admin_dashboard_data():
    data = user_supabase_client().rpc("admin_dashboard").execute().data
    if not isinstance(data, dict) or not isinstance(data.get("recent_orders"), list):
        raise ValueError("Invalid admin dashboard response")
    data["today_sales"] = Decimal(data["today_sales"])
    for order in data["recent_orders"]:
        order["total_amount"] = Decimal(order["total_amount"])
    for field in ("today_orders", "pending_refunds", "total_members"):
        if not isinstance(data[field], int) or isinstance(data[field], bool) or data[field] < 0:
            raise ValueError("Invalid admin dashboard count")
    return data


def admin_products_data():
    products = user_supabase_client().rpc("admin_products").execute().data
    if not isinstance(products, list):
        raise ValueError("Invalid admin products response")
    for product in products:
        if (
            not isinstance(product["name"], str)
            or (product["category"] is not None and not isinstance(product["category"], str))
            or not isinstance(product["is_active"], bool)
            or not isinstance(product["stock"], int)
            or isinstance(product["stock"], bool)
            or product["stock"] < 0
        ):
            raise ValueError("Invalid admin product")
        product["price"] = Decimal(product["price"])
        if not product["price"].is_finite() or product["price"] < 0:
            raise ValueError("Invalid admin product price")
    return products


def admin_product_categories():
    categories = []
    offset = 0
    while True:
        rows = user_supabase_client().table("categories").select("id,name").order("id").range(
            offset, offset + 499
        ).execute().data
        if not isinstance(rows, list):
            raise ValueError("Invalid categories response")
        categories.extend(rows)
        if len(rows) < 500:
            return categories
        offset += 500


def product_prices(price_text, sale_price_text):
    try:
        if len(price_text) > 100 or len(sale_price_text) > 100:
            raise ValueError("Invalid product price")
        price = Decimal(price_text)
        sale_price = Decimal(sale_price_text) if sale_price_text else None
        if (
            not price.is_finite() or price <= 0 or price.adjusted() > 131071
            or price.as_tuple().exponent < -16383
            or (sale_price is not None and (
                not sale_price.is_finite() or sale_price < 0 or sale_price > price
                or sale_price.adjusted() > 131071
                or sale_price.as_tuple().exponent < -16383
            ))
        ):
            raise ValueError("Invalid product price")
    except InvalidOperation as error:
        raise ValueError("Invalid product price") from error
    return price, sale_price


class RedactingRequestHandler(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        path = getattr(self, "path", "")
        clean_path = path.partition("?")[0]
        if clean_path not in (
            "/auth/confirm", "/auth/reset-password", "/auth/callback",
            "/payment/success", "/payment/fail", "/payment/demo/success", "/payment/demo/fail",
        ):
            return super().log_request(code, size)
        try:
            self.path = clean_path
            return super().log_request(code, size)
        finally:
            self.path = path


def create_app(test_config=None):
    """앱 설정, 데이터베이스, 화면 경로를 한곳에서 준비합니다."""
    load_dotenv()

    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        DATABASE=os.environ.get("DATABASE")
        or str(Path(app.instance_path) / "vibe-fashion.sqlite"),
        SUPABASE_URL=os.environ.get("SUPABASE_URL", ""),
        SUPABASE_PUBLISHABLE_KEY=os.environ.get("SUPABASE_PUBLISHABLE_KEY", ""),
        CHECKOUT_TEST_SUPABASE_URL=os.environ.get("CHECKOUT_TEST_SUPABASE_URL", ""),
        CHECKOUT_PRODUCTION_SUPABASE_URL=os.environ.get("CHECKOUT_PRODUCTION_SUPABASE_URL", ""),
        CHECKOUT_TEST_SECRET_KEY=os.environ.get("CHECKOUT_TEST_SECRET_KEY", ""),
        TOSS_CLIENT_KEY=os.environ.get("TOSS_CLIENT_KEY", ""),
        TOSS_SECRET_KEY=os.environ.get("TOSS_SECRET_KEY", ""),
        TOSS_DEMO_CHECKOUT_ENABLED=os.environ.get("TOSS_DEMO_CHECKOUT_ENABLED", "true"),
        CHECKOUT_UNPAID_ENABLED=os.environ.get("CHECKOUT_UNPAID_ENABLED", ""),
        CHECKOUT_UNPAID_SECRET_KEY=os.environ.get("CHECKOUT_UNPAID_SECRET_KEY", ""),
        SITE_URL=os.getenv("SITE_URL", "http://localhost:5000").rstrip("/"),
        AUTH_SESSION_DIR=os.getenv("AUTH_SESSION_DIR")
        or (
            str(Path(tempfile.gettempdir()) / "vibe-fashion-auth-sessions")
            if os.getenv("WEBSITE_SITE_NAME")
            else str(Path(app.instance_path) / "auth-sessions")
        ),
    )

    if test_config:
        app.config.update(test_config)

    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = app.config["SITE_URL"].lower().startswith("https://")
    app.session_interface = SQLiteSessionInterface()

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)

    @app.teardown_appcontext
    def close_database(_error=None):
        """요청이 끝나면 현재 요청에서 연 데이터베이스를 닫습니다."""
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()

    with app.app_context():
        initialize_database()

    app.register_blueprint(shop)
    app.register_blueprint(auth)

    @app.get("/admin")
    @login_required
    @admin_required
    def admin_dashboard():
        try:
            data = admin_dashboard_data()
        except (APIError, httpx.HTTPError, InvalidOperation, KeyError, TypeError, ValueError):
            current_app.logger.error("관리자 대시보드 데이터를 조회하지 못했습니다.")
            abort(503, description="관리자 대시보드 데이터를 조회하지 못했습니다.")
        response = make_response(render_template(
            "admin/dashboard.html", dashboard=data, status_badges=ORDER_STATUS_BADGES
        ))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/admin/products")
    @login_required
    @admin_required
    def admin_products():
        try:
            products = admin_products_data()
            categories = admin_product_categories()
        except (APIError, httpx.HTTPError, InvalidOperation, KeyError, TypeError, ValueError):
            current_app.logger.error("관리자 상품 목록을 조회하지 못했습니다.")
            abort(503, description="상품 목록을 불러오지 못했습니다.")
        response = make_response(render_template(
            "admin/products.html", products=products, categories=categories
        ))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/admin/products")
    @login_required
    @admin_required
    def create_admin_product():
        name = request.form.get("name", "").strip()
        category_id = request.form.get("category_id", "").strip()
        description = request.form.get("description", "").strip()
        image_url = request.form.get("image_url", "").strip()
        try:
            price, sale_price = product_prices(
                request.form.get("price", "").strip(),
                request.form.get("sale_price", "").strip(),
            )
        except ValueError:
            return jsonify(success=False, message="정가는 0보다 커야 하며 판매가는 0 이상 정가 이하여야 합니다."), 400
        try:
            parsed_url = urlsplit(image_url)
            parsed_url.port
            valid_url = (
                parsed_url.scheme in ("http", "https") and bool(parsed_url.hostname)
                and not parsed_url.username and not parsed_url.password
                and not any(character.isspace() for character in image_url)
            )
        except ValueError:
            valid_url = False
        if (
            not name or len(name) > 100 or not description or len(description) > 5000
            or not re.fullmatch(r"-?(0|[1-9][0-9]{0,18})", category_id)
            or not -9223372036854775808 <= int(category_id) <= 9223372036854775807
            or not valid_url or len(image_url) > 2048
        ):
            return jsonify(success=False, message="이름, 카테고리, 설명과 이미지 URL을 확인해 주세요."), 400
        try:
            result = user_supabase_client().rpc("admin_create_product", {
                "p_name": name,
                "p_category_id": int(category_id),
                "p_price": str(price),
                "p_sale_price": str(sale_price) if sale_price is not None else None,
                "p_description": description,
                "p_image_url": image_url,
            }).execute().data
            UUID(str(result))
        except APIError as error:
            if error.code in ("22023", "23503", "23514"):
                return jsonify(success=False, message="상품 입력값 또는 카테고리를 확인해 주세요."), 400
            current_app.logger.error("관리자 상품 등록 결과를 확인하지 못했습니다.")
            return jsonify(success=False, message="등록 결과를 확인하지 못했습니다. 목록을 새로고침해 확인해 주세요."), 503
        except (httpx.HTTPError, ValueError, TypeError):
            current_app.logger.error("관리자 상품 등록 결과를 확인하지 못했습니다.")
            return jsonify(success=False, message="등록 결과를 확인하지 못했습니다. 목록을 새로고침해 확인해 주세요."), 503
        return jsonify(success=True), 201

    return app


# Gunicorn은 app:app 이름으로 실행합니다.
app = create_app()


if __name__ == "__main__":
    app.run(
        debug=os.environ.get("FLASK_DEBUG") == "1",
        host="localhost",
        request_handler=RedactingRequestHandler,
    )
