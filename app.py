import os
import secrets
import tempfile
from decimal import Decimal, InvalidOperation
from functools import wraps
from pathlib import Path

import httpx
from dotenv import load_dotenv
from flask import Flask, abort, current_app, g, make_response, redirect, render_template, session, url_for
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
        except (APIError, httpx.HTTPError, InvalidOperation, KeyError, TypeError, ValueError):
            current_app.logger.error("관리자 상품 목록을 조회하지 못했습니다.")
            abort(503, description="상품 목록을 불러오지 못했습니다.")
        response = make_response(render_template("admin/products.html", products=products))
        response.headers["Cache-Control"] = "no-store"
        return response

    return app


# Gunicorn은 app:app 이름으로 실행합니다.
app = create_app()


if __name__ == "__main__":
    app.run(
        debug=os.environ.get("FLASK_DEBUG") == "1",
        host="localhost",
        request_handler=RedactingRequestHandler,
    )
