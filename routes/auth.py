import base64
import json
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import wraps
from pathlib import Path

import httpx
from postgrest.exceptions import APIError
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, session, url_for
from supabase import ClientOptions, create_client
from supabase_auth import SyncSupportedStorage
from supabase_auth.errors import AuthError

from routes.order_status import ORDER_STATUS_BADGES


auth = Blueprint("auth", __name__)

MESSAGES = {
    "email_not_confirmed": "이메일 인증을 완료해 주세요.",
    "invalid_credentials": "이메일 또는 비밀번호를 확인해 주세요.",
    "invalid_input": "입력한 내용을 확인해 주세요. 비밀번호는 6자 이상이어야 합니다.",
    "password_mismatch": "비밀번호가 서로 일치하지 않습니다.",
    "invalid_link": "인증 링크가 유효하지 않거나 만료되었습니다. 요청한 브라우저에서 새 메일을 요청해 주세요.",
    "auth_error": "요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요.",
    "login_required": "로그인이 필요합니다.",
    "reset_sent": "계정이 존재하면 비밀번호 재설정 메일을 보내드립니다. 요청한 브라우저에서 링크를 열어 주세요.",
    "password_reset": "비밀번호가 변경되었습니다. 새 비밀번호로 로그인해 주세요.",
    "callback_failed": "소셜 로그인에 실패했습니다. 다시 시도해 주세요.",
    "logout_failed": "앱에서는 로그아웃했지만 인증 서버의 세션을 종료하지 못했습니다.",
    "logged_out": "로그아웃되었습니다. 다시 이용하려면 로그인해 주세요.",
}

AUTH_SESSION_TTL = 30 * 24 * 60 * 60
SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
REFUND_STATUS_BADGES = {
    "requested": ("환불 진행중", "refund-status-requested"),
    "approved": ("환불 완료", "text-bg-success"),
    "rejected": ("환불 반려", "text-bg-secondary"),
}
REFUND_CATEGORIES = ("단순변심", "상품불량", "배송오류", "사이즈불일치", "기타")
REFUND_ELIGIBLE_ORDER_STATUSES = frozenset({"paid", "preparing", "shipped", "delivered"})
DEMO_ORDER_TRANSITIONS = {
    "unpaid": ("paid", "모의 결제 완료"),
    "paid": ("preparing", "상품 준비중"),
    "preparing": ("shipped", "배송중"),
    "shipped": ("delivered", "배송완료"),
}


class FileSessionStore:
    def __init__(self):
        self.directory = Path(current_app.config["AUTH_SESSION_DIR"])
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        secret = current_app.config["SECRET_KEY"]
        if isinstance(secret, str):
            secret = secret.encode("utf-8")
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"vibe-fashion-auth-session",
        ).derive(secret)
        self.cipher = Fernet(base64.urlsafe_b64encode(key))

    def path(self, key):
        if not isinstance(key, str) or not SESSION_ID_PATTERN.fullmatch(key):
            raise ValueError("유효하지 않은 인증 세션입니다.")
        return self.directory / f"{key}.session"

    def set(self, key, value, ex):
        path = self.path(key)
        self.cleanup()
        payload = json.dumps({
            "id": key,
            "expires_at": time.time() + ex,
            "tokens": value,
        }).encode("utf-8")
        encrypted = self.cipher.encrypt(payload)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(encrypted)
        except OSError:
            path.unlink(missing_ok=True)
            raise
        return True

    def get(self, key):
        path = self.path(key)
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as file:
                encrypted = file.read(65537)
        except FileNotFoundError:
            return None
        if len(encrypted) > 65536:
            raise ValueError("인증 세션 데이터가 너무 큽니다.")
        try:
            payload = json.loads(self.cipher.decrypt(encrypted))
        except InvalidToken as error:
            raise ValueError("인증 세션을 검증하지 못했습니다.") from error
        if not isinstance(payload, dict) or payload.get("id") != key:
            raise ValueError("인증 세션이 일치하지 않습니다.")
        expires_at = payload.get("expires_at")
        if not isinstance(expires_at, (int, float)):
            raise ValueError("인증 세션 만료 시간이 유효하지 않습니다.")
        if expires_at <= time.time():
            path.unlink(missing_ok=True)
            return None
        tokens = payload.get("tokens")
        if not isinstance(tokens, str):
            raise ValueError("인증 세션 데이터가 유효하지 않습니다.")
        return tokens

    def exists(self, key):
        return self.get(key) is not None

    def delete(self, key):
        self.path(key).unlink(missing_ok=True)

    def update(self, key, value, ex):
        path = self.path(key)
        payload = json.dumps({
            "id": key,
            "expires_at": time.time() + ex,
            "tokens": value,
        }).encode("utf-8")
        temp_path = self.directory / f"{secrets.token_urlsafe(32)}.tmp"
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(self.cipher.encrypt(payload))
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)

    @contextmanager
    def locked(self):
        path = self.directory / "auth-lock.sqlite"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
        os.close(fd)
        connection = sqlite3.connect(path, timeout=30)
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield
            connection.commit()
        finally:
            connection.close()

    def cleanup(self):
        cutoff = time.time() - AUTH_SESSION_TTL
        with os.scandir(self.directory) as entries:
            for entry in entries:
                if not entry.name.endswith(".session"):
                    continue
                if not SESSION_ID_PATTERN.fullmatch(entry.name[:-8]):
                    continue
                try:
                    if entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                        os.unlink(entry.path)
                except FileNotFoundError:
                    continue


def session_store():
    return FileSessionStore()


def auth_key(session_id):
    return session_id


def token_payload(result):
    if not result.user or not result.session:
        raise RuntimeError("인증 응답에 사용자 또는 세션이 없습니다.")
    expires_at = getattr(result.session, "expires_at", None)
    if not isinstance(expires_at, (int, float)):
        raise RuntimeError("인증 응답에 만료 시간이 없습니다.")
    if not result.session.access_token or not result.session.refresh_token:
        raise RuntimeError("인증 응답에 토큰이 없습니다.")
    return {
        "user_id": str(result.user.id),
        "access_token": result.session.access_token,
        "refresh_token": result.session.refresh_token,
        "expires_at": expires_at,
    }


def save_auth_session(result):
    store = session_store()
    session_id = secrets.token_urlsafe(32)
    tokens = json.dumps(token_payload(result))
    with store.locked():
        if not store.set(auth_key(session_id), tokens, ex=AUTH_SESSION_TTL):
            raise RuntimeError("인증 세션을 저장하지 못했습니다.")
        old_session_id = session.get("auth_session_id")
        if old_session_id:
            store.delete(auth_key(old_session_id))
    current_app.session_interface.regenerate(current_app, session)
    session["auth_session_id"] = session_id
    session["user_id"] = str(result.user.id)
    if result.user.email:
        session["email"] = result.user.email
    else:
        session.pop("email", None)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("auth.login", error="login_required"))
        session_id = session.get("auth_session_id")
        if not session_id:
            session.clear()
            return redirect(url_for("auth.login", error="login_required"))
        try:
            user_supabase_client()
        except (AuthError, httpx.HTTPError, OSError, RuntimeError, ValueError,
                KeyError, TypeError, sqlite3.Error):
            current_app.logger.error("인증 세션 저장소에 연결하지 못했습니다.")
            session.clear()
            return redirect(url_for("auth.login", error="login_required"))
        return view(*args, **kwargs)

    return wrapped


class PKCEStorage(SyncSupportedStorage):
    def __init__(self, purpose):
        self.session_key = f"pkce_{purpose}"

    def get_item(self, key):
        entry = session.get(self.session_key)
        if entry and entry.get("key") == key:
            return entry.get("value")
        return None

    def set_item(self, key, value):
        if not key.endswith("-code-verifier"):
            raise ValueError("PKCE verifier만 저장할 수 있습니다.")
        session[self.session_key] = {"key": key, "value": value}

    def remove_item(self, key):
        entry = session.get(self.session_key)
        if entry and entry.get("key") == key:
            session.pop(self.session_key, None)

    def has_verifier(self):
        entry = session.get(self.session_key)
        return bool(entry and entry.get("key", "").endswith("-code-verifier") and entry.get("value"))

    def clear(self):
        session.pop(self.session_key, None)


def supabase_client(purpose="signup"):
    url = current_app.config["SUPABASE_URL"]
    key = current_app.config["SUPABASE_PUBLISHABLE_KEY"]
    if not url or not key:
        raise RuntimeError("Supabase URL 또는 publishable key가 설정되지 않았습니다.")
    return create_client(url, key, options=ClientOptions(
        flow_type="pkce",
        storage=PKCEStorage(purpose),
        persist_session=False,
        auto_refresh_token=False,
    ))


def user_supabase_client():
    if "user_supabase_client" in g:
        return g.user_supabase_client
    session_id = session.get("auth_session_id")
    user_id = session.get("user_id")
    if not session_id or not user_id:
        raise RuntimeError("로그인이 필요합니다.")
    store = session_store()
    with store.locked():
        try:
            raw_tokens = store.get(auth_key(session_id))
            if not raw_tokens:
                raise RuntimeError("인증 세션을 찾을 수 없습니다.")
            tokens = json.loads(raw_tokens)
            if tokens["user_id"] != user_id:
                raise ValueError("인증 세션의 사용자가 일치하지 않습니다.")
            if tokens["expires_at"] <= time.time() + 60:
                result = supabase_client().auth.refresh_session(tokens["refresh_token"])
                refreshed = token_payload(result)
                if refreshed["user_id"] != user_id:
                    raise ValueError("갱신된 인증 세션의 사용자가 일치하지 않습니다.")
                if refreshed["expires_at"] <= time.time():
                    raise ValueError("갱신된 인증 세션이 만료되었습니다.")
                store.update(auth_key(session_id), json.dumps(refreshed), ex=AUTH_SESSION_TTL)
                tokens = refreshed
        except (AuthError, httpx.HTTPError, OSError, RuntimeError, ValueError,
                KeyError, TypeError):
            store.delete(auth_key(session_id))
            raise
    url = current_app.config["SUPABASE_URL"]
    key = current_app.config["SUPABASE_PUBLISHABLE_KEY"]
    if not url or not key:
        raise RuntimeError("Supabase URL 또는 publishable key가 설정되지 않았습니다.")
    g.user_access_token = tokens["access_token"]
    g.user_supabase_client = create_client(
        url, key, options=ClientOptions(
            headers={"Authorization": f'Bearer {tokens["access_token"]}'},
            auto_refresh_token=False,
            persist_session=False,
        ),
    )
    return g.user_supabase_client


@auth.before_app_request
def refresh_shop_session():
    if request.blueprint != "shop" or not session.get("user_id"):
        return None
    try:
        user_supabase_client()
    except (AuthError, httpx.HTTPError, OSError, RuntimeError, ValueError,
            KeyError, TypeError, sqlite3.Error):
        current_app.logger.error("인증 세션을 확인하지 못했습니다.")
        session.clear()
        return redirect(url_for("auth.login", error="login_required"))
    return None


def auth_page(template, **context):
    return render_template(
        template,
        error_message=MESSAGES.get(request.args.get("error")),
        success_message=MESSAGES.get(request.args.get("success")),
        **context,
    )


def auth_failure(endpoint, error="auth_error"):
    current_app.logger.error("Supabase 인증 요청에 실패했습니다.")
    return redirect(url_for(endpoint, error=error))


@auth.after_request
def protect_auth_response(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@auth.route("/auth/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")
        if not email or not password:
            return redirect(url_for("auth.login", error="invalid_credentials"))
        try:
            result = supabase_client().auth.sign_in_with_password(
                {"email": email, "password": password}
            )
            if not result.user or not result.session:
                current_app.logger.error("로그인 응답에 사용자 또는 세션이 없습니다.")
                return redirect(url_for("auth.login", error="auth_error"))
            save_auth_session(result)
            return redirect("/mypage")
        except AuthError as error:
            code = getattr(error, "code", None)
            message = code if code in ("email_not_confirmed", "invalid_credentials") else "auth_error"
            return auth_failure("auth.login", message)
        except (httpx.HTTPError, OSError, RuntimeError, ValueError, sqlite3.Error):
            return auth_failure("auth.login")
    return auth_page("auth/login.html")


@auth.route("/auth/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")
        if not email or len(password) < 6:
            return redirect(url_for("auth.signup", error="invalid_input"))
        if password != request.form.get("password_confirm", ""):
            return redirect(url_for("auth.signup", error="password_mismatch"))
        PKCEStorage("signup").clear()
        try:
            supabase_client().auth.sign_up({
                "email": email,
                "password": password,
                "options": {
                    "email_redirect_to": f'{current_app.config["SITE_URL"]}/auth/confirm'
                },
            })
        except (AuthError, httpx.HTTPError, RuntimeError):
            PKCEStorage("signup").clear()
            return auth_failure("auth.signup")
        return redirect(url_for("auth.signup_complete"))
    return auth_page("auth/signup.html")


@auth.get("/auth/signup-complete")
def signup_complete():
    return auth_page("auth/signup_complete.html")


@auth.get("/auth/confirm")
def confirm():
    code = request.args.get("code", "")
    token_hash = request.args.get("token_hash", "")
    if bool(code) == bool(token_hash):
        return redirect(url_for("auth.login", error="invalid_link"))
    if code and not PKCEStorage("signup").has_verifier():
        return redirect(url_for("auth.login", error="invalid_link"))
    if token_hash and request.args.get("type") not in ("signup", "email"):
        return redirect(url_for("auth.login", error="invalid_link"))
    try:
        client = supabase_client()
        if code:
            try:
                result = client.auth.exchange_code_for_session({"auth_code": code})
            finally:
                PKCEStorage("signup").clear()
        else:
            result = client.auth.verify_otp({"token_hash": token_hash, "type": "email"})
        if not result.user or not result.session:
            current_app.logger.error("이메일 인증 응답에 사용자 또는 세션이 없습니다.")
            return redirect(url_for("auth.login", error="invalid_link"))
        save_auth_session(result)
        return redirect("/mypage")
    except AuthError:
        return auth_failure("auth.login", "invalid_link")
    except (httpx.HTTPError, OSError, RuntimeError, ValueError, sqlite3.Error):
        return auth_failure("auth.login")


@auth.get("/auth/microsoft")
def microsoft():
    PKCEStorage("social").clear()
    try:
        result = supabase_client("social").auth.sign_in_with_oauth({
            "provider": "azure",
            "options": {
                "redirect_to": f'{current_app.config["SITE_URL"]}/auth/callback',
                "scopes": "email",
            },
        })
        if not result.url:
            raise RuntimeError("소셜 로그인 URL이 없습니다.")
        return redirect(result.url)
    except (AuthError, httpx.HTTPError, RuntimeError, ValueError):
        PKCEStorage("social").clear()
        return auth_failure("auth.login", "callback_failed")


@auth.get("/auth/kakao")
def kakao():
    PKCEStorage("social").clear()
    try:
        result = supabase_client("social").auth.sign_in_with_oauth({
            "provider": "kakao",
            "options": {
                "redirect_to": f'{current_app.config["SITE_URL"]}/auth/callback',
            },
        })
        if not result.url:
            raise RuntimeError("소셜 로그인 URL이 없습니다.")
        return redirect(result.url)
    except (AuthError, httpx.HTTPError, RuntimeError, ValueError):
        PKCEStorage("social").clear()
        return auth_failure("auth.login", "callback_failed")


@auth.get("/auth/callback")
def callback():
    code = request.args.get("code", "")
    if not code or not PKCEStorage("social").has_verifier():
        PKCEStorage("social").clear()
        return redirect(url_for("auth.login", error="callback_failed"))
    try:
        try:
            result = supabase_client("social").auth.exchange_code_for_session(
                {"auth_code": code}
            )
        finally:
            PKCEStorage("social").clear()
        if not result.user or not result.session or not result.user.email:
            raise RuntimeError("소셜 로그인 응답에 사용자 또는 이메일이 없습니다.")
        save_auth_session(result)
        return redirect("/mypage")
    except (AuthError, httpx.HTTPError, OSError, RuntimeError, ValueError, sqlite3.Error):
        return auth_failure("auth.login", "callback_failed")


@auth.route("/auth/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        if not email:
            return redirect(url_for("auth.forgot_password", error="invalid_input"))
        PKCEStorage("recovery").clear()
        session.pop("password_reset", None)
        try:
            supabase_client("recovery").auth.reset_password_email(
                email,
                {"redirect_to": f'{current_app.config["SITE_URL"]}/auth/reset-password'},
            )
        except (AuthError, httpx.HTTPError, RuntimeError):
            PKCEStorage("recovery").clear()
            return auth_failure("auth.forgot_password")
        return redirect(url_for("auth.forgot_password", success="reset_sent"))
    return auth_page("auth/forgot_password.html")


@auth.route("/auth/reset-password", methods=["GET", "POST"])
def reset_password():
    if request.method == "GET":
        code = request.args.get("code", "")
        token_hash = request.args.get("token_hash", "")
        if code or token_hash:
            session.pop("password_reset", None)
            if bool(code) == bool(token_hash):
                return redirect(url_for("auth.forgot_password", error="invalid_link"))
            if code and not PKCEStorage("recovery").has_verifier():
                return redirect(url_for("auth.forgot_password", error="invalid_link"))
            if token_hash and request.args.get("type") != "recovery":
                return redirect(url_for("auth.forgot_password", error="invalid_link"))
            session["password_reset"] = {"code": code} if code else {"token_hash": token_hash}
            return redirect(url_for("auth.reset_password"))

    pending = session.get("password_reset")
    if not pending:
        return redirect(url_for("auth.forgot_password", error="invalid_link"))

    if request.method == "POST":
        password = request.form.get("password", "")
        if len(password) < 6:
            return redirect(url_for("auth.reset_password", error="invalid_input"))
        if password != request.form.get("password_confirm", ""):
            return redirect(url_for("auth.reset_password", error="password_mismatch"))
        session.pop("password_reset", None)
        code = pending.get("code")
        if code and not PKCEStorage("recovery").has_verifier():
            return redirect(url_for("auth.forgot_password", error="invalid_link"))
        try:
            client = supabase_client("recovery")
            if code:
                try:
                    result = client.auth.exchange_code_for_session({"auth_code": code})
                finally:
                    PKCEStorage("recovery").clear()
            else:
                result = client.auth.verify_otp({"token_hash": pending["token_hash"], "type": "recovery"})
            if not result.user or not result.session:
                current_app.logger.error("비밀번호 재설정 인증 응답에 사용자 또는 세션이 없습니다.")
                return redirect(url_for("auth.forgot_password", error="invalid_link"))
        except AuthError:
            return auth_failure("auth.forgot_password", "invalid_link")
        except (httpx.HTTPError, RuntimeError):
            return auth_failure("auth.forgot_password")
        try:
            client.auth.update_user({"password": password})
        except (AuthError, httpx.HTTPError):
            return auth_failure("auth.forgot_password")
        session_id = session.get("auth_session_id")
        if session_id:
            try:
                store = session_store()
                with store.locked():
                    store.delete(auth_key(session_id))
            except (OSError, ValueError, sqlite3.Error):
                current_app.logger.error("비밀번호 변경 후 인증 세션을 삭제하지 못했습니다.")
                session.clear()
                return redirect(url_for("auth.login", error="auth_error"))
        session.clear()
        return redirect(url_for("auth.login", success="password_reset"))
    return auth_page("auth/reset_password.html")


@auth.route("/auth/logout", methods=["GET", "POST"])
def logout():
    session_id = session.get("auth_session_id")
    user_id = session.get("user_id")
    failed = False
    if session_id and user_id:
        store = None
        try:
            store = session_store()
            with store.locked():
                try:
                    raw_tokens = store.get(auth_key(session_id))
                    if not raw_tokens:
                        raise RuntimeError("인증 세션을 찾을 수 없습니다.")
                    tokens = json.loads(raw_tokens)
                    client = supabase_client()
                    result = client.auth.set_session(tokens["access_token"], tokens["refresh_token"])
                    if not result.user or str(result.user.id) != user_id:
                        raise RuntimeError("인증 세션의 사용자가 일치하지 않습니다.")
                    client.auth.sign_out()
                finally:
                    store.delete(auth_key(session_id))
        except (AuthError, httpx.HTTPError, OSError, RuntimeError, ValueError,
                KeyError, TypeError, sqlite3.Error):
            current_app.logger.error("Supabase 로그아웃을 완료하지 못했습니다.")
            failed = True
            if store is not None:
                try:
                    store.delete(auth_key(session_id))
                except (OSError, ValueError):
                    current_app.logger.error("인증 세션을 삭제하지 못했습니다.")
    elif user_id:
        current_app.logger.error("Supabase 로그아웃을 위한 세션이 없습니다.")
        failed = True
    session.clear()
    if failed:
        return redirect(url_for("auth.login", error="logout_failed"))
    return redirect(url_for("auth.login", success="logged_out"))


@auth.get("/mypage")
@login_required
def mypage():
    try:
        profile = get_profile()
    except (APIError, httpx.HTTPError):
        current_app.logger.error("회원 정보를 조회하지 못했습니다.")
        return render_template("auth/mypage.html", account_error=True), 503
    if not profile:
        current_app.logger.error("프로필 정보를 찾지 못했습니다.")
    try:
        user = authenticated_user()
    except (AuthError, httpx.HTTPError, RuntimeError):
        current_app.logger.error("계정의 인증 방식을 확인하지 못했습니다.")
        return render_template("auth/mypage.html", profile=profile, password_error=True), 503
    orders_error = False
    refunds_error = False
    orders = refunds = None
    try:
        orders = get_orders()
        if any(order["status"] not in ORDER_STATUS_BADGES for order in orders):
            raise ValueError("알 수 없는 주문 상태")
    except (APIError, httpx.HTTPError, ValueError):
        current_app.logger.error("주문 내역을 조회하지 못했습니다.")
        orders_error = True
    try:
        refunds = get_refunds()
        if any(refund.get("status") not in REFUND_STATUS_BADGES or
               not refund.get("order") or not refund["order"].get("order_number")
               for refund in refunds):
            raise ValueError("환불 상태 또는 주문 정보가 유효하지 않습니다.")
    except (APIError, httpx.HTTPError, ValueError):
        current_app.logger.error("환불 내역을 조회하지 못했습니다.")
        refunds_error = True
    pending_refunds = {refund["order_id"]: refund for refund in (refunds or [])
                       if refund.get("status") == "requested" and refund.get("order_id")}
    refund_previews = {}
    from routes.shop import test_payment_ready
    demo_orders_enabled = test_payment_ready()
    if not orders_error and not refunds_error:
        for order in orders:
            if (order["status"] in REFUND_ELIGIBLE_ORDER_STATUSES
                    and order["id"] not in pending_refunds):
                refund_previews[order["id"]] = refund_preview(order)
    response = render_template(
        "auth/mypage.html", profile=profile, can_change_password=has_email_identity(user),
        orders=orders, status_badges=ORDER_STATUS_BADGES, orders_error=orders_error,
        refunds=refunds, refund_status_badges=REFUND_STATUS_BADGES, refunds_error=refunds_error,
        refund_categories=REFUND_CATEGORIES, refund_eligible_statuses=REFUND_ELIGIBLE_ORDER_STATUSES,
        pending_refunds=pending_refunds, refund_previews=refund_previews,
        demo_orders_enabled=demo_orders_enabled, demo_order_transitions=DEMO_ORDER_TRANSITIONS,
    )
    return response, 503 if orders_error or refunds_error else 200


def authenticated_user():
    result = supabase_client().auth.get_user(g.user_access_token)
    if not result or not result.user or str(result.user.id) != session["user_id"]:
        raise RuntimeError("인증된 사용자를 확인하지 못했습니다.")
    if result.user.identities is None:
        raise RuntimeError("인증 방식 정보를 확인하지 못했습니다.")
    return result.user


def has_email_identity(user):
    return bool(user.email and any(identity.provider == "email" for identity in user.identities))


def get_profile():
    client = user_supabase_client()
    profiles = client.table("profiles").select("full_name,email,phone,role").eq(
        "id", session["user_id"]
    ).limit(1).execute().data
    return profiles[0] if profiles else None


def get_orders():
    return get_user_history(
        "orders", "id,order_number,created_at,total_amount,shipping_fee_text:shipping_fee::text,status,"
        "items:order_items(product_name,color,size,quantity,price,price_text:price::text)"
    )


def refund_preview(order):
    try:
        items = order["items"]
        shipping_text = order["shipping_fee_text"]
        if not isinstance(shipping_text, str):
            raise ValueError("유효하지 않은 배송비")
        shipping = Decimal(shipping_text)
        if not isinstance(items, list) or not items or not shipping.is_finite() or shipping < 0:
            raise ValueError("유효하지 않은 주문 정보")
        lines = []
        for item in items:
            price_text = item["price_text"]
            if not isinstance(price_text, str):
                raise ValueError("유효하지 않은 상품 가격")
            price = Decimal(price_text)
            quantity = item["quantity"]
            if (not price.is_finite() or price < 0 or not isinstance(quantity, int)
                    or isinstance(quantity, bool) or quantity <= 0):
                raise ValueError("유효하지 않은 주문 상품")
            lines.append({"price": format(price, "f"), "quantity": quantity})
        return {"lines": lines, "shipping": format(shipping, "f")}
    except (KeyError, TypeError, ValueError, InvalidOperation):
        current_app.logger.error("환불 예상 금액을 계산할 주문 정보를 확인하지 못했습니다.")
        return None


def get_refunds():
    return get_user_history(
        "refunds", "id,order_id,category,reason,created_at,amount,status,"
        "order:orders!refunds_order_id_fkey(order_number,status)"
    )


def get_user_history(table, columns):
    client = user_supabase_client()
    records = []
    page_size = 500
    while True:
        page = client.table(table).select(
            columns
        ).eq("profile_id", session["user_id"]).order("created_at", desc=True).order(
            "id", desc=True
        ).range(len(records), len(records) + page_size - 1).execute().data
        records.extend(page)
        if len(page) < page_size:
            return records


@auth.post("/mypage/orders/<uuid:order_id>/refund")
@auth.post("/order/<uuid:order_id>/refund")
@login_required
def request_refund(order_id):
    order_id = str(order_id)
    user_id = session["user_id"]
    retry = request.form.get("retry") == "1"
    try:
        client = user_supabase_client()
        orders = client.table("orders").select("id,status").eq("id", order_id).eq(
            "profile_id", user_id
        ).limit(1).execute().data
        if not orders or orders[0]["status"] not in REFUND_ELIGIBLE_ORDER_STATUSES:
            flash("결제 완료된 본인 주문만 환불을 신청할 수 있습니다.", "error")
            return redirect(url_for("auth.mypage", tab="orders"))
        pending = client.table("refunds").select("id").eq("order_id", order_id).eq(
            "profile_id", user_id
        ).eq("status", "requested").limit(1).execute().data
        if pending:
            if not retry:
                flash("이미 신청된 환불이 있습니다. 기존 신청을 다시 처리해 주세요.", "error")
                return redirect(url_for("auth.mypage", tab="orders"))
            if len(pending) != 1 or not pending[0].get("id"):
                current_app.logger.error("기존 환불 신청을 확인하지 못했습니다.")
                flash("기존 환불 신청을 확인하지 못했습니다. 다시 시도해 주세요.", "error")
                return redirect(url_for("auth.mypage", tab="orders"))
            refund_id = pending[0]["id"]
        else:
            if retry:
                flash("다시 처리할 환불 신청을 찾을 수 없습니다.", "error")
                return redirect(url_for("auth.mypage", tab="orders"))
            category = request.form.get("category", "")
            reason = request.form.get("reason", "").strip()
            if category not in REFUND_CATEGORIES or not reason or len(reason) > 1000:
                flash("환불 사유 분류와 1000자 이내의 상세 사유를 입력해 주세요.", "error")
                return redirect(url_for("auth.mypage", tab="orders"))
            created = client.table("refunds").insert({
                "profile_id": user_id, "order_id": order_id,
                "category": category, "reason": reason,
            }).execute().data
            if not isinstance(created, list) or len(created) != 1 or not created[0].get("id"):
                current_app.logger.error("환불 신청 저장 결과를 확인하지 못했습니다.")
                flash("신청 저장 결과를 확인하지 못했습니다. 내역 확인 후 다시 시도해 주세요.", "error")
                return redirect(url_for("auth.mypage", tab="orders"))
            refund_id = created[0]["id"]
        result = client.rpc(
            "finalize_order_refund", {"p_order_id": order_id, "p_refund_id": refund_id}
        ).execute().data
    except (APIError, httpx.HTTPError):
        current_app.logger.error("환불 신청 처리 결과를 확인하지 못했습니다.")
        flash("처리 결과를 확인하지 못했습니다. 신청 내역 확인 후 기존 신청을 다시 처리해 주세요.", "error")
        return redirect(url_for("auth.mypage", tab="orders"))
    if result is True:
        flash("환불이 신청되었습니다. 영업일 기준 3~5일 내 처리됩니다. 실제 결제 취소는 이루어지지 않았습니다.", "success")
        return redirect(url_for("auth.mypage", tab="refunds"))
    elif result is False:
        flash("환불 신청을 처리할 수 없습니다. 주문 상태와 기존 신청을 확인해 주세요.", "error")
    else:
        current_app.logger.error("환불 신청 응답을 확인하지 못했습니다.")
        flash("처리 결과를 확인하지 못했습니다. 신청 내역 확인 후 기존 신청을 다시 처리해 주세요.", "error")
    return redirect(url_for("auth.mypage", tab="orders"))


@auth.post("/mypage/orders/<uuid:order_id>/advance-demo")
@login_required
def advance_demo_order(order_id):
    from routes.shop import checkout_service_client, test_payment_ready

    if not test_payment_ready():
        abort(404)

    order_id = str(order_id)
    user_id = session["user_id"]
    try:
        client = user_supabase_client()
        orders = client.table("orders").select("id,status").eq("id", order_id).eq(
            "profile_id", user_id
        ).limit(1).execute().data
        if not orders:
            flash("테스트 주문을 찾을 수 없습니다.", "error")
            return redirect(url_for("auth.mypage", tab="orders"))
        if (not isinstance(orders, list) or len(orders) != 1
                or not isinstance(orders[0], Mapping) or orders[0].get("id") != order_id
                or not isinstance(orders[0].get("status"), str)):
            current_app.logger.error("테스트 주문 조회 결과를 확인하지 못했습니다.")
            flash("테스트 주문 조회 결과를 확인하지 못했습니다.", "error")
            return redirect(url_for("auth.mypage", tab="orders"))

        current_status = orders[0]["status"]
        transition = DEMO_ORDER_TRANSITIONS.get(current_status)
        if not transition:
            flash("이 주문은 더 진행할 테스트 단계가 없습니다.", "error")
            return redirect(url_for("auth.mypage", tab="orders"))

        next_status, label = transition
        values = {"status": next_status}
        if current_status == "unpaid":
            values["paid_at"] = datetime.now(timezone.utc).isoformat()
        changed = checkout_service_client().table("orders").update(values).eq(
            "id", order_id
        ).eq("profile_id", user_id).eq("status", current_status).execute().data
    except (APIError, httpx.HTTPError):
        current_app.logger.error("테스트 주문 상태를 변경하지 못했습니다.")
        flash("테스트 주문 상태를 변경하지 못했습니다. 다시 확인해 주세요.", "error")
        return redirect(url_for("auth.mypage", tab="orders"))

    if (not isinstance(changed, list) or len(changed) != 1
            or not isinstance(changed[0], Mapping)
            or changed[0].get("id") != order_id or changed[0].get("status") != next_status):
        flash("주문 상태가 변경되었거나 처리 결과를 확인할 수 없습니다. 새로고침해 주세요.", "error")
    else:
        flash(f"테스트 주문을 '{label}' 상태로 변경했습니다. 실제 결제나 배송은 이루어지지 않습니다.", "success")
    return redirect(url_for("auth.mypage", tab="orders"))


@auth.post("/mypage/refunds/<uuid:refund_id>/complete-demo")
@login_required
def complete_demo_refund(refund_id):
    from routes.shop import checkout_service_client, test_payment_ready

    if not test_payment_ready():
        abort(404)

    refund_id = str(refund_id)
    user_id = session["user_id"]
    try:
        refunds = user_supabase_client().table("refunds").select("id").eq(
            "id", refund_id
        ).eq("profile_id", user_id).eq("status", "requested").limit(1).execute().data
        if not refunds:
            flash("진행 중인 본인 테스트 환불을 찾을 수 없습니다.", "error")
            return redirect(url_for("auth.mypage", tab="refunds"))
        if (not isinstance(refunds, list) or len(refunds) != 1
                or not isinstance(refunds[0], Mapping) or refunds[0].get("id") != refund_id):
            current_app.logger.error("테스트 환불 조회 결과를 확인하지 못했습니다.")
            flash("테스트 환불 조회 결과를 확인하지 못했습니다.", "error")
            return redirect(url_for("auth.mypage", tab="refunds"))
        result = checkout_service_client().rpc(
            "complete_test_refund", {"p_refund_id": refund_id}
        ).execute().data
    except (APIError, httpx.HTTPError):
        current_app.logger.error("테스트 환불 완료 결과를 확인하지 못했습니다.")
        flash("테스트 환불 완료 결과를 확인하지 못했습니다. 내역을 새로고침해 주세요.", "error")
        return redirect(url_for("auth.mypage", tab="refunds"))

    if result is True:
        flash("테스트 환불을 완료 처리했습니다. 실제 환불은 실행되지 않았습니다.", "success")
    elif result is False:
        flash("테스트 환불을 완료 처리할 수 없습니다. 상태를 새로고침해 주세요.", "error")
    else:
        current_app.logger.error("테스트 환불 완료 응답을 확인하지 못했습니다.")
        flash("테스트 환불 완료 결과를 확인하지 못했습니다. 내역을 새로고침해 주세요.", "error")
    return redirect(url_for("auth.mypage", tab="refunds"))


@auth.post("/mypage/profile")
@login_required
def update_profile():
    full_name = request.form.get("full_name")
    phone = request.form.get("phone")
    if full_name is None or phone is None:
        flash("이름과 전화번호 입력란을 확인해 주세요.", "error")
        return redirect(url_for("auth.mypage"))
    full_name, phone = full_name.strip(), phone.strip()
    if len(full_name) > 100 or len(phone) > 30:
        flash("이름은 100자, 전화번호는 30자 이내로 입력해 주세요.", "error")
        return redirect(url_for("auth.mypage"))
    try:
        profiles = user_supabase_client().table("profiles").update({
            "full_name": full_name or None,
            "phone": phone or None,
        }).eq("id", session["user_id"]).execute().data
        if not profiles:
            current_app.logger.error("수정할 프로필을 찾지 못했습니다.")
            flash("프로필을 수정하지 못했습니다. 다시 시도해 주세요.", "error")
            return redirect(url_for("auth.mypage"))
    except (APIError, httpx.HTTPError):
        current_app.logger.error("프로필을 수정하지 못했습니다.")
        flash("프로필을 수정하지 못했습니다. 다시 시도해 주세요.", "error")
        return redirect(url_for("auth.mypage"))
    flash("내 정보를 수정했습니다.", "success")
    return redirect(url_for("auth.mypage"))


@auth.post("/mypage/change-password")
@login_required
def change_password():
    try:
        user = authenticated_user()
    except (AuthError, httpx.HTTPError, RuntimeError):
        current_app.logger.error("계정의 인증 방식을 확인하지 못했습니다.")
        flash("비밀번호를 변경하지 못했습니다. 잠시 후 다시 시도해 주세요.", "error")
        return redirect(url_for("auth.mypage"))
    if not has_email_identity(user):
        abort(403)

    current_password = request.form.get("current_password", "")
    new_password = request.form.get("new_password", "")
    if not current_password or len(new_password) < 6:
        flash(MESSAGES["invalid_input"], "error")
        return redirect(url_for("auth.mypage"))
    if new_password != request.form.get("password_confirm", ""):
        flash(MESSAGES["password_mismatch"], "error")
        return redirect(url_for("auth.mypage"))
    client = supabase_client()
    try:
        result = client.auth.sign_in_with_password({"email": user.email, "password": current_password})
        if not result.user or not result.session or str(result.user.id) != session["user_id"]:
            raise RuntimeError("재인증된 사용자가 일치하지 않습니다.")
    except AuthError as error:
        if getattr(error, "code", None) == "invalid_credentials":
            flash("현재 비밀번호가 일치하지 않습니다", "error")
        else:
            current_app.logger.error("비밀번호 변경을 위한 재인증에 실패했습니다.")
            flash("비밀번호를 변경하지 못했습니다. 잠시 후 다시 시도해 주세요.", "error")
        return redirect(url_for("auth.mypage"))
    except (httpx.HTTPError, RuntimeError):
        current_app.logger.error("비밀번호 변경을 위한 재인증에 실패했습니다.")
        flash("비밀번호를 변경하지 못했습니다. 잠시 후 다시 시도해 주세요.", "error")
        return redirect(url_for("auth.mypage"))

    if new_password == current_password:
        try:
            client.auth.sign_out({"scope": "local"})
        except (AuthError, httpx.HTTPError):
            current_app.logger.error("임시 재인증 세션을 종료하지 못했습니다.")
        flash("새로운 비밀번호가 현재 비밀번호와 동일합니다", "error")
        return redirect(url_for("auth.mypage"))

    try:
        updated = client.auth.update_user({"password": new_password})
        if not updated.user or str(updated.user.id) != session["user_id"]:
            raise RuntimeError("비밀번호 변경 결과를 확인하지 못했습니다.")
    except (AuthError, httpx.HTTPError, RuntimeError):
        current_app.logger.error("비밀번호 변경 요청을 완료하지 못했습니다.")
        flash("비밀번호 변경 결과를 확인하지 못했습니다. 다시 로그인하여 확인해 주세요.", "error")
        return redirect(url_for("auth.mypage"))

    try:
        save_auth_session(result)
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        current_app.logger.error("비밀번호 변경 후 인증 세션을 저장하지 못했습니다.")
        session.clear()
        return redirect(url_for("auth.login", success="password_reset"))
    flash("비밀번호가 변경되었습니다", "success")
    return redirect(url_for("auth.mypage"))
