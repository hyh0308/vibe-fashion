import base64
import json
import os
import re
import secrets
import time
from functools import wraps
from pathlib import Path

import httpx
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import Blueprint, current_app, redirect, render_template, request, session, url_for
from supabase import ClientOptions, create_client
from supabase_auth import SyncSupportedStorage
from supabase_auth.errors import AuthError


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
}

AUTH_SESSION_TTL = 30 * 24 * 60 * 60
SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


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


def save_auth_session(result):
    if not result.user or not result.session:
        raise RuntimeError("인증 응답에 사용자 또는 세션이 없습니다.")
    store = session_store()
    session_id = secrets.token_urlsafe(32)
    tokens = json.dumps({
        "access_token": result.session.access_token,
        "refresh_token": result.session.refresh_token,
    })
    if not store.set(auth_key(session_id), tokens, ex=AUTH_SESSION_TTL):
        raise RuntimeError("인증 세션을 저장하지 못했습니다.")
    old_session_id = session.get("auth_session_id")
    if old_session_id:
        store.delete(auth_key(old_session_id))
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
            if not session_store().exists(auth_key(session_id)):
                session.clear()
                return redirect(url_for("auth.login", error="login_required"))
        except (OSError, RuntimeError, ValueError):
            current_app.logger.error("인증 세션 저장소에 연결하지 못했습니다.")
            return redirect(url_for("auth.login", error="auth_error"))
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
        except (httpx.HTTPError, OSError, RuntimeError, ValueError):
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
    except (httpx.HTTPError, OSError, RuntimeError, ValueError):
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
    except (AuthError, httpx.HTTPError, OSError, RuntimeError, ValueError):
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
        session.pop("user_id", None)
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
            raw_tokens = store.get(auth_key(session_id))
            if not raw_tokens:
                raise RuntimeError("인증 세션을 찾을 수 없습니다.")
            tokens = json.loads(raw_tokens)
            client = supabase_client()
            result = client.auth.set_session(tokens["access_token"], tokens["refresh_token"])
            if not result.user or str(result.user.id) != user_id:
                raise RuntimeError("인증 세션의 사용자가 일치하지 않습니다.")
            client.auth.sign_out()
        except (AuthError, httpx.HTTPError, OSError, RuntimeError, ValueError, KeyError, TypeError):
            current_app.logger.error("Supabase 로그아웃을 완료하지 못했습니다.")
            failed = True
        finally:
            if store is not None:
                try:
                    store.delete(auth_key(session_id))
                except (OSError, ValueError):
                    current_app.logger.error("로그아웃한 인증 세션을 삭제하지 못했습니다.")
                    failed = True
    elif user_id:
        current_app.logger.error("Supabase 로그아웃을 위한 세션이 없습니다.")
        failed = True
    session.clear()
    if failed:
        return redirect(url_for("auth.login", error="logout_failed"))
    if request.method == "POST":
        return redirect(url_for("auth.login"))
    return redirect(url_for("shop.index"))


@auth.get("/mypage")
@login_required
def mypage():
    return render_template("auth/mypage.html")
