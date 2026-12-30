import os
import secrets
import tempfile
from functools import wraps
from pathlib import Path

import httpx
from dotenv import load_dotenv
from flask import Flask, abort, current_app, g, redirect, session, url_for
from postgrest.exceptions import APIError
from werkzeug.serving import WSGIRequestHandler

from routes.auth import auth, login_required, user_supabase_client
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
        return "관리자 대시보드 (준비 중)"

    return app


# Gunicorn은 app:app 이름으로 실행합니다.
app = create_app()


if __name__ == "__main__":
    app.run(
        debug=os.environ.get("FLASK_DEBUG") == "1",
        host="localhost",
        request_handler=RedactingRequestHandler,
    )
