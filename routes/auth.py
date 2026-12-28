from functools import wraps

import httpx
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
}


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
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
            session["user_id"] = str(result.user.id)
            return redirect("/mypage")
        except AuthError as error:
            code = getattr(error, "code", None)
            message = code if code in ("email_not_confirmed", "invalid_credentials") else "auth_error"
            return auth_failure("auth.login", message)
        except (httpx.HTTPError, RuntimeError):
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
        session["user_id"] = str(result.user.id)
        return redirect("/mypage")
    except AuthError:
        return auth_failure("auth.login", "invalid_link")
    except (httpx.HTTPError, RuntimeError):
        return auth_failure("auth.login")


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


@auth.post("/auth/logout")
def logout():
    session.pop("user_id", None)
    PKCEStorage("signup").clear()
    PKCEStorage("recovery").clear()
    session.pop("password_reset", None)
    return redirect(url_for("auth.login"))


@auth.get("/mypage")
@login_required
def mypage():
    return render_template("auth/mypage.html")
