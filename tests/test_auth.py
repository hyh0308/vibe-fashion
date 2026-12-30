import os
import json
from concurrent.futures import ThreadPoolExecutor
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
from supabase_auth import SyncGoTrueClient
from supabase_auth.errors import AuthApiError

from app import RedactingRequestHandler, admin_product_categories, admin_required, create_app
from routes.auth import FileSessionStore, get_orders, get_profile, get_refunds, refund_preview, user_supabase_client


class AuthTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.session_dir = Path(self.temp_dir.name) / "sessions"
        self.app = create_app({
            "TESTING": True,
            "SECRET_KEY": "test-key",
            "DATABASE": str(Path(self.temp_dir.name) / "test.sqlite"),
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_PUBLISHABLE_KEY": "test-key",
            "SITE_URL": "https://shop.example",
            "AUTH_SESSION_DIR": str(self.session_dir),
        })
        self.client = self.app.test_client()
        self.requests = []
        self.user = {
            "id": "user-1", "app_metadata": {}, "user_metadata": {},
            "aud": "authenticated", "created_at": "2024-01-01T00:00:00Z",
            "email": "test@example.com",
            "identities": [{
                "id": "identity-1", "identity_id": "identity-1", "user_id": "user-1",
                "identity_data": {}, "provider": "email", "created_at": "2024-01-01T00:00:00Z",
            }],
        }
        self.auth_response = {
            "user": self.user, "access_token": "fake-access-token",
            "refresh_token": "fake-refresh-token", "token_type": "bearer",
            "expires_in": 3600, "expires_at": int(time.time()) + 3600,
        }
        self.error = None
        self.error_path = None

        def fake_request(_, method, path, **kwargs):
            self.requests.append((method, path, kwargs))
            if self.error and (self.error_path is None or self.error_path == path):
                raise self.error
            if path == "signup" or path == "user":
                return httpx.Response(200, json=self.user)
            if path == "recover":
                return httpx.Response(200, json={})
            return httpx.Response(200, json=self.auth_response)

        patcher = patch.object(SyncGoTrueClient, "_request", autospec=True, side_effect=fake_request)
        patcher.start()
        self.addCleanup(patcher.stop)
        profile_patcher = patch("routes.auth.get_profile", return_value={
            "full_name": None, "email": "test@example.com", "phone": None,
        })
        profile_patcher.start()
        self.addCleanup(profile_patcher.stop)
        orders_patcher = patch("routes.auth.get_orders", return_value=[])
        orders_patcher.start()
        self.addCleanup(orders_patcher.stop)
        refunds_patcher = patch("routes.auth.get_refunds", return_value=[])
        refunds_patcher.start()
        self.addCleanup(refunds_patcher.stop)

    def post(self, url, **data):
        self.client.get("/auth/login")
        with self.client.session_transaction() as browser_session:
            data["csrf_token"] = browser_session["csrf_token"]
        return self.client.post(url, data=data)

    def signup(self):
        return self.post(
            "/auth/signup", email="test@example.com",
            password="secret123", password_confirm="secret123",
        )

    def assert_no_tokens_in_session(self):
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("fake-access-token", str(dict(browser_session)))
            self.assertNotIn("fake-refresh-token", str(dict(browser_session)))

    def test_signup_pkce_verifier_survives_and_code_exchange_consumes_it(self):
        response = self.signup()
        self.assertEqual(response.location, "/auth/signup-complete")
        self.assertIn("가입을 요청한 브라우저".encode(), self.client.get(response.location).data)
        signup_request = self.requests[-1]
        self.assertEqual(signup_request[1], "signup")
        self.assertEqual(signup_request[2]["redirect_to"], "https://shop.example/auth/confirm")
        self.assertEqual(signup_request[2]["body"]["code_challenge_method"], "s256")
        with self.client.session_transaction() as browser_session:
            stored = browser_session["pkce_signup"]
            self.assertTrue(stored["key"].endswith("-code-verifier"))
            verifier = stored["value"]

        response = self.client.get("/auth/confirm?code=fake-code")
        self.assertEqual(response.location, "/mypage")
        exchange = self.requests[-1]
        self.assertEqual(exchange[1], "token")
        self.assertEqual(exchange[2]["body"], {"auth_code": "fake-code", "code_verifier": verifier})
        with self.client.session_transaction() as browser_session:
            self.assertEqual(browser_session["user_id"], "user-1")
            self.assertNotIn("pkce_signup", browser_session)
        self.assert_no_tokens_in_session()
        self.assertEqual(self.client.get("/mypage").status_code, 200)

    def test_signup_code_without_verifier_does_not_authenticate(self):
        response = self.client.get("/auth/confirm?code=fake-code")
        self.assertEqual(response.location, "/auth/login?error=invalid_link")
        self.assertEqual(self.requests, [])
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("user_id", browser_session)

    def test_development_access_log_omits_auth_and_payment_queries(self):
        for path in (
            "/auth/confirm", "/auth/reset-password", "/auth/callback",
            "/payment/success", "/payment/fail", "/payment/demo/success", "/payment/demo/fail",
        ):
            with self.subTest(path=path):
                handler = object.__new__(RedactingRequestHandler)
                query = "paymentKey=fake-payment-key" if path.startswith("/payment/") else "code=fake-code"
                handler.path = f"{path}?{query}"
                handler.command = "GET"
                handler.request_version = "HTTP/1.1"
                handler.log = Mock()
                handler.log_request(302)
                self.assertNotIn(query.split("=", 1)[1], str(handler.log.call_args))
                self.assertIn(path, str(handler.log.call_args))
                self.assertEqual(handler.path, f"{path}?{query}")

    def test_signup_exchange_failure_clears_verifier_and_does_not_log_secrets(self):
        self.signup()
        self.error = AuthApiError("fake-code fake-access-token", 400, "bad_code_verifier")
        with self.assertLogs(self.app.logger, level="ERROR") as logs:
            response = self.client.get("/auth/confirm?code=fake-code")
        self.assertEqual(response.location, "/auth/login?error=invalid_link")
        self.assertNotIn("fake-code", str(logs.output))
        self.assertNotIn("fake-access-token", str(logs.output))
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("pkce_signup", browser_session)
            self.assertNotIn("user_id", browser_session)

    def test_login_unconfirmed_and_logout(self):
        self.error = AuthApiError("Email not confirmed", 400, "email_not_confirmed")
        with self.assertLogs(self.app.logger, level="ERROR"):
            response = self.post("/auth/login", email="test@example.com", password="secret123")
        self.assertEqual(response.location, "/auth/login?error=email_not_confirmed")
        self.error = None
        response = self.post("/auth/login", email="test@example.com", password="secret123")
        self.assertEqual(response.location, "/mypage")
        self.assert_no_tokens_in_session()
        restored = SimpleNamespace(user=SimpleNamespace(id="user-1"))
        with patch.object(SyncGoTrueClient, "set_session", return_value=restored) as restore:
            with patch.object(SyncGoTrueClient, "sign_out") as sign_out:
                self.assertEqual(self.post("/auth/logout").location, "/auth/login?success=logged_out")
        restore.assert_called_once_with("fake-access-token", "fake-refresh-token")
        sign_out.assert_called_once_with()
        self.assertEqual(list(self.session_dir.glob("*.session")), [])
        self.assertEqual(self.client.get("/mypage").location, "/auth/login?error=login_required")

    def test_password_recovery_pkce_exchange_and_update_use_same_client(self):
        response = self.post("/auth/forgot-password", email="test@example.com")
        self.assertEqual(response.location, "/auth/forgot-password?success=reset_sent")
        recovery_request = self.requests[-1]
        self.assertEqual(recovery_request[1], "recover")
        self.assertEqual(recovery_request[2]["redirect_to"], "https://shop.example/auth/reset-password")
        self.assertEqual(recovery_request[2]["body"]["code_challenge_method"], "s256")
        with self.client.session_transaction() as browser_session:
            verifier = browser_session["pkce_recovery"]["value"].split("/")[0]
        response = self.client.get("/auth/reset-password?code=fake-code")
        self.assertEqual(response.location, "/auth/reset-password")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(self.client.get(response.location).status_code, 200)
        response = self.post("/auth/reset-password", password="new-secret", password_confirm="new-secret")
        self.assertEqual(response.location, "/auth/login?success=password_reset")
        exchange, update = self.requests[-2:]
        self.assertEqual(exchange[2]["body"], {"auth_code": "fake-code", "code_verifier": verifier})
        self.assertEqual(update[1], "user")
        self.assertEqual(update[2]["body"], {"password": "new-secret"})
        self.assertEqual(update[2]["jwt"], "fake-access-token")
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("pkce_recovery", browser_session)
            self.assertNotIn("password_reset", browser_session)
        self.assert_no_tokens_in_session()

    def test_recovery_requires_verifier_and_valid_password(self):
        self.assertEqual(
            self.client.get("/auth/reset-password?code=fake-code").location,
            "/auth/forgot-password?error=invalid_link",
        )
        self.post("/auth/forgot-password", email="test@example.com")
        self.client.get("/auth/reset-password?code=fake-code")
        response = self.post("/auth/reset-password", password="new-secret", password_confirm="different")
        self.assertEqual(response.location, "/auth/reset-password?error=password_mismatch")
        self.assertIn("일치하지 않습니다".encode(), self.client.get(response.location).data)
        self.assertEqual([item[1] for item in self.requests], ["recover"])

    def test_expired_recovery_code_does_not_update_password(self):
        self.post("/auth/forgot-password", email="test@example.com")
        self.client.get("/auth/reset-password?code=fake-code")
        self.error = AuthApiError("expired fake-code", 403, "otp_expired")
        with self.assertLogs(self.app.logger, level="ERROR") as logs:
            response = self.post(
                "/auth/reset-password", password="new-secret", password_confirm="new-secret",
            )
        self.assertEqual(response.location, "/auth/forgot-password?error=invalid_link")
        self.assertNotIn("fake-code", str(logs.output))
        self.assertNotIn("user", [item[1] for item in self.requests])
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("pkce_recovery", browser_session)

    def test_failed_password_update_is_not_reported_as_success(self):
        self.post("/auth/forgot-password", email="test@example.com")
        self.client.get("/auth/reset-password?code=fake-code")
        self.error = AuthApiError("rejected", 400, "weak_password")
        self.error_path = "user"
        with self.assertLogs(self.app.logger, level="ERROR"):
            response = self.post(
                "/auth/reset-password", password="new-secret", password_confirm="new-secret",
            )
        self.assertEqual(response.location, "/auth/forgot-password?error=auth_error")
        self.assert_no_tokens_in_session()

    def test_token_hash_paths_are_separate_and_use_correct_types(self):
        with patch.object(SyncGoTrueClient, "verify_otp", autospec=True) as verify:
            verify.return_value = SimpleNamespace(
                user=SimpleNamespace(id="user-1", email="test@example.com"),
                session=SimpleNamespace(access_token="fake-access-token", refresh_token="fake-refresh-token",
                                        expires_at=int(time.time()) + 3600),
            )
            response = self.client.get("/auth/confirm?token_hash=fake-hash&type=signup")
            self.assertEqual(response.location, "/mypage")
            self.assertEqual(verify.call_args.args[1], {"token_hash": "fake-hash", "type": "email"})
            self.client.get("/auth/reset-password?token_hash=fake-hash&type=recovery")
            with patch.object(SyncGoTrueClient, "update_user", autospec=True):
                response = self.post("/auth/reset-password", password="new-secret", password_confirm="new-secret")
            self.assertEqual(response.location, "/auth/login?success=password_reset")
            self.assertEqual(verify.call_args.args[1], {"token_hash": "fake-hash", "type": "recovery"})
        response = self.client.get("/auth/confirm?code=fake-code&token_hash=fake-hash&type=email")
        self.assertEqual(response.location, "/auth/login?error=invalid_link")

    def test_microsoft_pkce_login_and_callback(self):
        response = self.client.get("/auth/microsoft")
        self.assertEqual(response.status_code, 302)
        parsed = urlsplit(response.location)
        self.assertEqual(parsed.path, "/auth/v1/authorize")
        query = parse_qs(parsed.query)
        self.assertEqual(query["provider"], ["azure"])
        self.assertEqual(query["redirect_to"], ["https://shop.example/auth/callback"])
        self.assertEqual(query["scopes"], ["email"])
        self.assertEqual(query["code_challenge_method"], ["s256"])
        with self.client.session_transaction() as browser_session:
            verifier = browser_session["pkce_social"]["value"]

        response = self.client.get("/auth/callback?code=fake-code")
        self.assertEqual(response.location, "/mypage")
        self.assertEqual(
            self.requests[-1][2]["body"],
            {"auth_code": "fake-code", "code_verifier": verifier},
        )
        with self.client.session_transaction() as browser_session:
            self.assertEqual(browser_session["user_id"], "user-1")
            self.assertEqual(browser_session["email"], "test@example.com")
            self.assertNotIn("pkce_social", browser_session)
        self.assert_no_tokens_in_session()
        self.assertEqual(self.client.get("/mypage").status_code, 200)

    def test_kakao_uses_localhost_callback_by_default(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch("app.load_dotenv"), patch.dict(os.environ, {}, clear=True):
                app = create_app({
                    "TESTING": True,
                    "SECRET_KEY": "test-key",
                    "DATABASE": str(Path(temp_dir) / "test.sqlite"),
                    "SUPABASE_URL": "https://example.supabase.co",
                    "SUPABASE_PUBLISHABLE_KEY": "test-key",
                    "AUTH_SESSION_DIR": str(Path(temp_dir) / "sessions"),
                })

            response = app.test_client().get("/auth/kakao")
            query = parse_qs(urlsplit(response.location).query)
            self.assertEqual(
                query["redirect_to"],
                ["http://localhost:5000/auth/callback"],
            )

    def test_callback_requires_verifier_and_handles_exchange_failure(self):
        self.assertEqual(
            self.client.get("/auth/callback?code=fake-code").location,
            "/auth/login?error=callback_failed",
        )
        self.assertEqual(self.requests, [])
        self.client.get("/auth/microsoft")
        self.error = AuthApiError("fake-code", 400, "bad_code_verifier")
        with self.assertLogs(self.app.logger, level="ERROR") as logs:
            response = self.client.get("/auth/callback?code=fake-code")
        self.assertEqual(response.location, "/auth/login?error=callback_failed")
        self.assertNotIn("fake-code", str(logs.output))
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("pkce_social", browser_session)
            self.assertNotIn("user_id", browser_session)

    def test_callback_without_email_fails_without_creating_session(self):
        self.client.get("/auth/microsoft")
        self.user.pop("email")
        with self.assertLogs(self.app.logger, level="ERROR"):
            response = self.client.get("/auth/callback?code=fake-code")
        self.assertEqual(response.location, "/auth/login?error=callback_failed")
        self.assertEqual(list(self.session_dir.glob("*.session")), [])
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("user_id", browser_session)

    def test_login_fails_if_session_storage_is_unavailable(self):
        with patch.object(FileSessionStore, "set", side_effect=OSError("offline")):
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.post("/auth/login", email="test@example.com", password="secret123")
        self.assertEqual(response.location, "/auth/login?error=auth_error")
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("user_id", browser_session)
        self.assert_no_tokens_in_session()

    def test_protected_page_fails_closed_when_session_storage_is_unavailable(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        with patch.object(FileSessionStore, "get", side_effect=OSError("offline")):
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.client.get("/mypage")
        self.assertEqual(response.location, "/auth/login?error=login_required")

    def test_session_file_is_encrypted_and_shared_between_app_instances(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        with self.client.session_transaction() as browser_session:
            session_id = browser_session["auth_session_id"]
        session_file = self.session_dir / f"{session_id}.session"
        data = session_file.read_bytes()
        self.assertNotIn(b"fake-access-token", data)
        self.assertNotIn(b"fake-refresh-token", data)
        self.assert_no_tokens_in_session()

        other_app = create_app({
            "TESTING": True,
            "SECRET_KEY": "test-key",
            "DATABASE": str(Path(self.temp_dir.name) / "other.sqlite"),
            "AUTH_SESSION_DIR": str(self.session_dir),
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_PUBLISHABLE_KEY": "test-key",
        })
        other_client = other_app.test_client()
        other_client.set_cookie("session", self.client.get_cookie("session").value)
        self.assertEqual(other_client.get("/mypage").status_code, 200)

    def test_browser_cookie_is_only_an_opaque_identifier_and_is_secure(self):
        response = self.post("/auth/login", email="test@example.com", password="secret123")
        cookie = response.headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertIn("Secure", cookie)
        value = self.client.get_cookie("session").value
        self.assertRegex(value, r"^[A-Za-z0-9_-]{43}$")
        self.assertNotIn("fake-access-token", cookie)
        self.assertNotIn("fake-refresh-token", cookie)
        self.assertNotIn("test@example.com", cookie)

    def test_expired_access_token_is_refreshed_and_persisted(self):
        self.auth_response["expires_at"] = int(time.time()) - 1
        self.post("/auth/login", email="test@example.com", password="secret123")
        with self.client.session_transaction() as browser_session:
            session_id = browser_session["auth_session_id"]
        self.auth_response.update(
            access_token="new-access-token",
            refresh_token="new-refresh-token",
            expires_at=int(time.time()) + 3600,
        )
        self.assertEqual(self.client.get("/mypage").status_code, 200)
        refresh_requests = [r for r in self.requests if r[1] == "token" and
                            r[2].get("body", {}).get("refresh_token") == "fake-refresh-token"]
        self.assertEqual(len(refresh_requests), 1)
        with self.app.app_context():
            saved = json.loads(FileSessionStore().get(session_id))
        self.assertEqual(saved["access_token"], "new-access-token")
        self.assertEqual(saved["refresh_token"], "new-refresh-token")
        self.assertEqual(self.client.get("/mypage").status_code, 200)
        self.assertEqual(len([r for r in self.requests if r[1] == "token"]), 2)

    def test_refresh_failure_deletes_session_and_requests_login(self):
        self.auth_response["expires_at"] = int(time.time()) - 1
        self.post("/auth/login", email="test@example.com", password="secret123")
        self.error = AuthApiError("fake-refresh-token", 400, "invalid_grant")
        with self.assertLogs(self.app.logger, level="ERROR") as logs:
            response = self.client.get("/mypage")
        self.assertEqual(response.location, "/auth/login?error=login_required")
        self.assertEqual(list(self.session_dir.glob("*.session")), [])
        self.assertNotIn("fake-refresh-token", str(logs.output))

    def test_simultaneous_requests_refresh_once(self):
        self.auth_response["expires_at"] = int(time.time()) - 1
        self.post("/auth/login", email="test@example.com", password="secret123")
        cookie = self.client.get_cookie("session").value
        self.auth_response.update(
            access_token="new-access-token",
            refresh_token="new-refresh-token",
            expires_at=int(time.time()) + 3600,
        )

        def request_page():
            client = self.app.test_client()
            client.set_cookie("session", cookie)
            return client.get("/mypage").status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _: request_page(), range(2)))
        self.assertEqual(statuses, [200, 200])
        refresh_requests = [r for r in self.requests if r[1] == "token" and
                            r[2].get("body", {}).get("refresh_token") == "fake-refresh-token"]
        self.assertEqual(len(refresh_requests), 1)

    def test_user_clients_are_isolated_and_send_user_bearer_token(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        with self.client.session_transaction() as browser_session:
            first_session = dict(browser_session)
        other_client = self.app.test_client()
        self.user["id"] = "user-2"
        self.auth_response.update(access_token="other-access-token", refresh_token="other-refresh-token")
        other_client.get("/auth/login")
        with other_client.session_transaction() as browser_session:
            csrf = browser_session["csrf_token"]
        other_client.post("/auth/login", data={
            "email": "other@example.com", "password": "secret123", "csrf_token": csrf,
        })
        with other_client.session_transaction() as browser_session:
            second_session = dict(browser_session)
        with self.app.test_request_context("/"):
            from flask import session
            session.update(first_session)
            first = user_supabase_client()
            self.assertEqual(first.postgrest.session.headers["Authorization"], "Bearer fake-access-token")
            self.assertEqual(first.postgrest.session.headers["apikey"], "test-key")
        with self.app.test_request_context("/"):
            session.update(second_session)
            second = user_supabase_client()
            self.assertEqual(second.postgrest.session.headers["Authorization"], "Bearer other-access-token")
        self.assertIsNot(first, second)

    def test_profile_query_is_scoped_to_the_current_user(self):
        client = Mock()
        profile = client.table.return_value.select.return_value.eq.return_value
        profile.limit.return_value.execute.return_value.data = []
        with self.app.test_request_context("/mypage"):
            from flask import session
            session["user_id"] = "user-1"
            with patch("routes.auth.user_supabase_client", return_value=client):
                self.assertIsNone(get_profile())
        client.table.assert_called_once_with("profiles")
        client.table.return_value.select.assert_called_once_with("full_name,email,phone,role")
        client.table.return_value.select.return_value.eq.assert_called_once_with("id", "user-1")

    def test_admin_requires_login_even_when_used_alone(self):
        with self.app.test_request_context("/"):
            response = admin_required(lambda: "allowed")()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/auth/login")

    def test_admin_route_redirects_without_login(self):
        response = self.client.get("/admin")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.location).path, "/auth/login")

    def test_admin_route_rejects_missing_auth_session(self):
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-1"
        with patch("app.user_supabase_client") as profile_client:
            response = self.client.get("/admin")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.location).path, "/auth/login")
        profile_client.assert_not_called()

    def test_admin_route_checks_current_user_role(self):
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-1"
            browser_session["auth_session_id"] = "test-session"
        for profiles, expected in (
            ([], 403), ([{"role": None}], 403), ([{"role": "user"}], 403), ([{"role": "admin"}], 200)
        ):
            with self.subTest(profiles=profiles):
                client = Mock()
                query = client.table.return_value.select.return_value.eq.return_value
                query.limit.return_value.execute.return_value.data = profiles
                client.rpc.return_value.execute.return_value.data = {
                    "today_orders": 2, "today_sales": "42000", "pending_refunds": 1,
                    "total_members": 3, "recent_orders": [{
                        "order_number": "ORDER-123", "customer_email": "customer@example.com",
                        "total_amount": "12000", "status": "paid", "created_at": "2026-12-30 12:30",
                    }],
                }
                with patch("routes.auth.user_supabase_client", return_value=client), \
                     patch("app.user_supabase_client", return_value=client):
                    response = self.client.get("/admin")
                self.assertEqual(response.status_code, expected)
                if expected == 200:
                    html = response.get_data(as_text=True)
                    for text in ("관리자 대시보드", "오늘 신규 주문 수", "오늘 매출", "처리 대기 환불",
                                 "전체 회원 수", "42,000원", "ORDER-123", "customer@example.com",
                                 "12,000원", "결제완료", "2026-12-30 12:30",
                                 "상품관리", "주문관리", "환불관리", 'href="/admin/products"'):
                        self.assertIn(text, html)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    client.rpc.assert_called_once_with("admin_dashboard")
                else:
                    client.rpc.assert_not_called()
                client.table.assert_called_once_with("profiles")
                client.table.return_value.select.assert_called_once_with("role")
                client.table.return_value.select.return_value.eq.assert_called_once_with("id", "user-1")

    def test_admin_dashboard_empty_orders_and_lookup_errors(self):
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-1"
            browser_session["auth_session_id"] = "test-session"
        client = Mock()
        client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"role": "admin"}
        ]
        result = client.rpc.return_value.execute.return_value
        result.data = {
            "today_orders": 0, "today_sales": "0", "pending_refunds": 0,
            "total_members": 1, "recent_orders": [],
        }
        with patch("routes.auth.user_supabase_client", return_value=client), \
             patch("app.user_supabase_client", return_value=client):
            response = self.client.get("/admin")
            self.assertEqual(response.status_code, 200)
            self.assertIn("최근 주문이 없습니다.", response.get_data(as_text=True))
            result.data = {"recent_orders": []}
            with self.assertLogs(self.app.logger, level="ERROR"):
                self.assertEqual(self.client.get("/admin").status_code, 503)
            client.rpc.return_value.execute.side_effect = httpx.ConnectError("unavailable")
            with self.assertLogs(self.app.logger, level="ERROR"):
                self.assertEqual(self.client.get("/admin").status_code, 503)

    def test_admin_products_requires_login_and_admin(self):
        response = self.client.get("/admin/products")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.location).path, "/auth/login")
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-1"
            browser_session["auth_session_id"] = "test-session"
        client = Mock()
        client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"role": "user"}
        ]
        with patch("routes.auth.user_supabase_client", return_value=client), \
             patch("app.user_supabase_client", return_value=client):
            self.assertEqual(self.client.get("/admin/products").status_code, 403)
        client.rpc.assert_not_called()

    def test_admin_products_displays_active_inactive_and_empty_options(self):
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-1"
            browser_session["auth_session_id"] = "test-session"
        client = Mock()
        client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"role": "admin"}
        ]
        result = client.rpc.return_value.execute.return_value
        result.data = [
            {"name": "셔츠", "category": "상의", "price": "12000", "stock": 7, "is_active": True},
            {"name": "<비활성>", "category": None, "price": "25000", "stock": 0, "is_active": False},
        ]
        with patch("routes.auth.user_supabase_client", return_value=client), \
             patch("app.user_supabase_client", return_value=client), \
             patch("app.admin_product_categories", return_value=[{"id": 1, "name": "상의"}]):
            response = self.client.get("/admin/products")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            html = response.get_data(as_text=True)
            for text in ("셔츠", "상의", "12,000원", "7개", "&lt;비활성&gt;", "미분류",
                         "25,000원", "0개", "비활성", 'href="/admin"'):
                self.assertIn(text, html)
            self.assertNotIn("<비활성>", html)
            self.assertNotIn('href="/admin/products/new"', html)
            client.rpc.assert_called_once_with("admin_products")
            result.data = []
            self.assertIn("등록된 상품이 없습니다.", self.client.get("/admin/products").get_data(as_text=True))
            result.data = [{"price": "10"}]
            with self.assertLogs(self.app.logger, level="ERROR"):
                self.assertEqual(self.client.get("/admin/products").status_code, 503)
            client.rpc.return_value.execute.side_effect = httpx.ConnectError("unavailable")
            with self.assertLogs(self.app.logger, level="ERROR"):
                self.assertEqual(self.client.get("/admin/products").status_code, 503)

    def test_create_admin_product_requires_login_admin_and_csrf(self):
        with self.client.session_transaction() as browser_session:
            browser_session["csrf_token"] = "test-csrf"
        response = self.client.post("/admin/products", data={"csrf_token": "test-csrf"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.location).path, "/auth/login")
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-1"
            browser_session["auth_session_id"] = "test-session"
        client = Mock()
        client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"role": "user"}
        ]
        with patch("routes.auth.user_supabase_client", return_value=client), \
             patch("app.user_supabase_client", return_value=client):
            self.assertEqual(self.client.post("/admin/products").status_code, 400)
            self.assertEqual(self.client.post(
                "/admin/products", data={"csrf_token": "test-csrf"}
            ).status_code, 403)
        client.rpc.assert_not_called()

    def test_admin_product_categories_reads_all_pages(self):
        client = Mock()
        category_query = client.table.return_value.select.return_value.order.return_value.range.return_value
        category_query.execute.side_effect = [
            Mock(data=[{"id": index, "name": "category"} for index in range(500)]),
            Mock(data=[{"id": 500, "name": "last"}]),
        ]
        with patch("app.user_supabase_client", return_value=client):
            self.assertEqual(len(admin_product_categories()), 501)
        ranges = client.table.return_value.select.return_value.order.return_value.range.call_args_list
        self.assertEqual([call.args for call in ranges], [(0, 499), (500, 999)])

    def test_create_admin_product_validates_and_submits_prices(self):
        with self.client.session_transaction() as browser_session:
            browser_session.update(user_id="user-1", auth_session_id="test-session", csrf_token="test-csrf")
        client = Mock()
        client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"role": "admin"}
        ]
        client.rpc.return_value.execute.return_value.data = "11111111-1111-4111-8111-111111111111"
        form = {
            "csrf_token": "test-csrf", "name": " 셔츠 ", "category_id": "1",
            "price": "12000", "sale_price": "", "description": " 상품 설명 ",
            "image_url": "https://example.com/image.jpg",
        }
        with patch("routes.auth.user_supabase_client", return_value=client), \
             patch("app.user_supabase_client", return_value=client):
            response = self.client.post("/admin/products", data=form)
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.get_json(), {"success": True})
            client.rpc.assert_called_once_with("admin_create_product", {
                "p_name": "셔츠", "p_category_id": 1, "p_price": "12000", "p_sale_price": None,
                "p_description": "상품 설명", "p_image_url": "https://example.com/image.jpg",
            })
            client.rpc.reset_mock()
            response = self.client.post("/admin/products", data={**form, "sale_price": "0"})
            self.assertEqual(response.status_code, 201)
            self.assertEqual(client.rpc.call_args.args[1]["p_sale_price"], "0")
            for changes in (
                {"price": "0"}, {"price": "-1"}, {"price": "NaN"}, {"price": "Infinity"},
                {"price": "1e999999"}, {"sale_price": "-1"}, {"sale_price": "12001"},
                {"sale_price": "NaN"}, {"name": " "}, {"category_id": "abc"},
                {"image_url": "javascript:alert(1)"}, {"description": ""},
            ):
                with self.subTest(changes=changes):
                    client.rpc.reset_mock()
                    self.assertEqual(self.client.post("/admin/products", data={**form, **changes}).status_code, 400)
                    client.rpc.assert_not_called()
            client.rpc.return_value.execute.side_effect = httpx.ConnectError("unavailable")
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.client.post("/admin/products", data=form)
            self.assertEqual(response.status_code, 503)
            self.assertIn("결과를 확인하지 못했습니다", response.get_json()["message"])

    def test_admin_route_reports_profile_lookup_failure(self):
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-1"
            browser_session["auth_session_id"] = "test-session"
        client = Mock()
        client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.side_effect = (
            httpx.ConnectError("unavailable")
        )
        with patch("routes.auth.user_supabase_client", return_value=client), \
             patch("app.user_supabase_client", return_value=client), \
             self.assertLogs(self.app.logger, level="ERROR"):
            response = self.client.get("/admin")
        self.assertEqual(response.status_code, 503)

    def test_mypage_shows_profile_and_three_tabs(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        profile = {"full_name": "홍길동", "email": "test@example.com", "phone": "010-1234"}
        with patch("routes.auth.get_profile", return_value=profile):
            response = self.client.get("/mypage")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertEqual(html.count('data-bs-toggle="tab"'), 3)
        for text in ("내 정보", "주문 내역", "환불 내역", "홍길동", "test@example.com",
                     "010-1234", "아직 주문 내역이 없습니다", "아직 환불 내역이 없습니다"):
            self.assertIn(text, html)
        self.assertNotIn("이 페이지는 실습이 진행되며 내용이 채워집니다", html)
        self.assertIn('action="/mypage/profile"', html)

    def test_mypage_admin_dashboard_link_only_for_admin(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        for role, expected in (("admin", True), ("user", False), (None, False)):
            with self.subTest(role=role):
                profile = {"full_name": "홍길동", "email": "test@example.com", "phone": None, "role": role}
                with patch("routes.auth.get_profile", return_value=profile):
                    response = self.client.get("/mypage?tab=orders")
                self.assertEqual(response.status_code, 200)
                self.assertEqual('href="/admin">관리자 대시보드</a>' in response.get_data(as_text=True), expected)

    def test_orders_query_is_scoped_and_sorted(self):
        client = Mock()
        query = client.table.return_value.select.return_value
        sorted_query = query.eq.return_value.order.return_value.order.return_value
        sorted_query.range.return_value.execute.side_effect = [
            SimpleNamespace(data=[{"id": str(index)} for index in range(500)]),
            SimpleNamespace(data=[{"id": "last"}]),
        ]
        with self.app.test_request_context("/mypage"):
            from flask import session
            session["user_id"] = "user-1"
            with patch("routes.auth.user_supabase_client", return_value=client):
                self.assertEqual(len(get_orders()), 501)
        self.assertEqual(client.table.call_count, 2)
        self.assertEqual(query.eq.call_count, 2)
        client.table.return_value.select.assert_called_with(
            "id,order_number,created_at,total_amount,shipping_fee_text:shipping_fee::text,status,"
            "items:order_items(product_name,color,size,quantity,price,price_text:price::text)"
        )
        query.eq.assert_called_with("profile_id", "user-1")
        query.eq.return_value.order.assert_called_with("created_at", desc=True)
        query.eq.return_value.order.return_value.order.assert_called_with("id", desc=True)
        self.assertEqual(sorted_query.range.call_args_list[0].args, (0, 499))
        self.assertEqual(sorted_query.range.call_args_list[1].args, (500, 999))

    def test_mypage_displays_orders_and_refund_form_for_paid_orders(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        statuses = {
            "pending": ("결제대기", "secondary"), "paid": ("결제완료", "primary"),
            "preparing": ("상품준비중", "primary"), "shipped": ("배송중", "info"),
            "delivered": ("배송완료", "success"), "cancelled": ("주문취소", "secondary"),
            "refund_requested": ("환불신청됨", "warning"), "refunded": ("환불완료", "warning"),
            "unpaid": ("미결제", "secondary"),
        }
        orders = [{
            "id": f"11111111-1111-4111-8111-{index:012d}", "order_number": f"ORDER-{index}",
            "status": status, "created_at": "2026-12-29T10:00:00Z", "total_amount": 43000,
            "shipping_fee_text": "3000",
            "items": [{"product_name": "티셔츠", "color": "블랙", "size": "M", "quantity": 2,
                       "price": 20000, "price_text": "20000"}],
        } for index, status in enumerate(statuses)]
        with patch("routes.auth.get_orders", return_value=orders):
            response = self.client.get("/mypage?tab=orders")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("현재 결제는 모의 결제이며 실제 결제는 이루어지지 않습니다.", html)
        for label, color in statuses.values():
            self.assertIn(f'<span class="badge text-bg-{color}">{label}</span>', html)
        for text in ("ORDER-0", "ORDER-8", "2026-12-29T10:00:00Z", "43,000원",
                     "티셔츠", "블랙", "M", "수량: 2개", "20,000원", "상세보기"):
            self.assertIn(text, html)
        self.assertLess(html.index("ORDER-0"), html.index("ORDER-8"))
        self.assertEqual(html.count(">환불 신청</button>"), 4)
        for index in (1, 2, 3, 4):
            self.assertIn(f'/order/{orders[index]["id"]}/refund', html)
        self.assertIn('data-bs-toggle="modal"', html)
        self.assertIn('data-shipping="3000"', html)
        self.assertIn("예상 환불 금액", html)
        self.assertIn(">신청하기</button>", html)
        for category in ("단순변심", "상품불량", "배송오류", "사이즈불일치", "기타"):
            self.assertIn(f'<option value="{category}">{category}</option>', html)
        self.assertIn('id="orders-panel" role="tabpanel"', html)
        self.assertIn("접수만으로 실제 결제가 취소되지는 않습니다", html)

    def test_refund_preview_rejects_missing_or_invalid_amounts(self):
        order = {"shipping_fee_text": "0", "items": [{"price_text": "12.50", "quantity": 2}]}
        with self.app.app_context():
            self.assertEqual(refund_preview(order), {
                "shipping": "0", "lines": [{"price": "12.50", "quantity": 2}],
            })
            for invalid in (
                {"shipping_fee_text": "3000", "items": []},
                {"shipping_fee_text": None, "items": [{"price_text": "1", "quantity": 1}]},
                {"shipping_fee_text": "0", "items": [{"price_text": "NaN", "quantity": 1}]},
                {"shipping_fee_text": "0", "items": [{"price_text": "1", "quantity": 0}]},
            ):
                with self.subTest(order=invalid), self.assertLogs(self.app.logger, level="ERROR"):
                    self.assertIsNone(refund_preview(invalid))

    def test_refund_modal_is_unavailable_without_order_items(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        order = {"id": "11111111-1111-4111-8111-111111111111", "order_number": "ORDER-1",
                 "status": "delivered", "created_at": "2026-12-29", "total_amount": 3000,
                 "shipping_fee_text": "3000", "items": []}
        with patch("routes.auth.get_orders", return_value=[order]), \
             self.assertLogs(self.app.logger, level="ERROR"):
            html = self.client.get("/mypage?tab=orders").get_data(as_text=True)
        self.assertIn("환불 예상 금액을 확인할 수 없습니다", html)
        self.assertNotIn('data-bs-toggle="modal"', html)

    def test_mypage_reports_order_query_errors(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        for result in (httpx.ConnectError("failure"), [{"status": "unknown"}]):
            with self.subTest(result=result), self.assertLogs(self.app.logger, level="ERROR"):
                with patch("routes.auth.get_orders", side_effect=result if isinstance(result, Exception) else None,
                           return_value=result):
                    response = self.client.get("/mypage?tab=orders")
                self.assertEqual(response.status_code, 503)
                self.assertIn("주문 내역을 불러오지 못했습니다".encode(), response.data)
                self.assertNotIn("아직 주문 내역이 없습니다".encode(), response.data)

    def test_refunds_query_is_scoped_joined_and_sorted(self):
        client = Mock()
        query = client.table.return_value.select.return_value
        sorted_query = query.eq.return_value.order.return_value.order.return_value
        sorted_query.range.return_value.execute.side_effect = [
            SimpleNamespace(data=[{"id": str(index)} for index in range(500)]),
            SimpleNamespace(data=[{"id": "last"}]),
        ]
        with self.app.test_request_context("/mypage"):
            from flask import session
            session["user_id"] = "user-1"
            with patch("routes.auth.user_supabase_client", return_value=client):
                self.assertEqual(len(get_refunds()), 501)
        self.assertEqual(client.table.call_count, 2)
        client.table.assert_called_with("refunds")
        client.table.return_value.select.assert_called_with(
            "id,order_id,category,reason,created_at,amount,status,"
            "order:orders!refunds_order_id_fkey(order_number,status)"
        )
        query.eq.assert_called_with("profile_id", "user-1")
        query.eq.return_value.order.assert_called_with("created_at", desc=True)
        query.eq.return_value.order.return_value.order.assert_called_with("id", desc=True)
        self.assertEqual(sorted_query.range.call_args_list[0].args, (0, 499))
        self.assertEqual(sorted_query.range.call_args_list[1].args, (500, 999))

    def test_mypage_displays_refund_history(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        refunds = [
            {"created_at": "2026-12-29T10:00:00Z", "order": {"order_number": "ORDER-NEW"},
             "amount": 43000, "status": "requested"},
            {"created_at": "2026-12-28T10:00:00Z", "order": {"order_number": "ORDER-OLD"},
             "amount": 0, "status": "approved"},
            {"created_at": "2026-12-27T10:00:00Z", "order": {"order_number": "ORDER-REJECTED"},
             "amount": 1000, "status": "rejected"},
        ]
        with patch("routes.auth.get_refunds", return_value=refunds):
            response = self.client.get("/mypage?tab=refunds")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('class="tab-pane fade show active" id="refunds-panel"', html)
        self.assertIn('id="refunds-tab"', html)
        self.assertIn('aria-controls="refunds-panel" aria-selected="true"', html)
        for text in ("2026-12-29T10:00:00Z", "ORDER-NEW", "43,000원", "ORDER-OLD", "0원"):
            self.assertIn(text, html)
        self.assertLess(html.index("ORDER-NEW"), html.index("ORDER-OLD"))
        for badge in ('class="badge refund-status-requested">환불 진행중',
                      'class="badge text-bg-success">환불 완료',
                      'class="badge text-bg-secondary">환불 반려'):
            self.assertIn(badge, html)
        self.assertNotIn("아직 환불 내역이 없습니다", html)

    def test_demo_refund_completion_button_is_test_only(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        refund = {
            "id": "22222222-2222-4222-8222-222222222222",
            "order_id": "11111111-1111-4111-8111-111111111111",
            "created_at": "2026-12-29T10:00:00Z", "amount": 1000,
            "status": "requested",
            "order": {"order_number": "ORDER-1", "status": "refund_requested"},
        }
        with patch("routes.auth.get_refunds", return_value=[refund]), \
             patch("routes.shop.test_payment_ready", return_value=True):
            page = self.client.get("/mypage?tab=refunds").get_data(as_text=True)
        self.assertIn("테스트: 환불 완료 처리", page)

        with patch("routes.auth.get_refunds", return_value=[refund]), \
             patch("routes.shop.test_payment_ready", return_value=False):
            page = self.client.get("/mypage?tab=refunds").get_data(as_text=True)
        self.assertNotIn("테스트: 환불 완료 처리", page)

    def test_demo_refund_completion_requires_owned_pending_request_and_test_database(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        refund_id = "22222222-2222-4222-8222-222222222222"
        path = f"/mypage/refunds/{refund_id}/complete-demo"
        client, service_client = Mock(), Mock()
        client.table.return_value.select.return_value.eq.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"id": refund_id}
        ]
        service_client.rpc.return_value.execute.return_value.data = True
        with patch("routes.shop.test_payment_ready", return_value=True), \
             patch("routes.auth.user_supabase_client", return_value=client), \
             patch("routes.shop.checkout_service_client", return_value=service_client):
            response = self.post(path)
            self.assertEqual(response.location, "/mypage?tab=refunds")
            service_client.rpc.assert_called_once_with(
                "complete_test_refund", {"p_refund_id": refund_id}
            )
            with patch("routes.shop.test_payment_ready", return_value=False):
                response = self.post(path)
        self.assertEqual(response.status_code, 404)

    def test_mypage_reports_refund_errors_without_hiding_orders(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        order = {"id": "11111111-1111-4111-8111-111111111111", "order_number": "ORDER-1",
                 "status": "paid", "created_at": "2026-12-29", "total_amount": 1000, "items": []}
        failures = (
            httpx.ConnectError("fake-access-token"),
            [{"status": "unknown", "order": {"order_number": "ORDER-1"}}],
            [{"status": "requested", "order": None}],
        )
        with patch("routes.auth.get_orders", return_value=[order]):
            for failure in failures:
                with self.subTest(failure=failure), self.assertLogs(self.app.logger, level="ERROR") as logs:
                    with patch("routes.auth.get_refunds",
                               side_effect=failure if isinstance(failure, Exception) else None,
                               return_value=failure):
                        response = self.client.get("/mypage")
                    html = response.get_data(as_text=True)
                    self.assertEqual(response.status_code, 503)
                    self.assertIn("환불 내역을 불러오지 못했습니다", html)
                    self.assertNotIn("아직 환불 내역이 없습니다", html)
                    self.assertIn("ORDER-1", html)
                    self.assertNotIn("fake-access-token", str(logs.output))

    def test_order_error_does_not_hide_refund_history(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        refunds = [{"status": "requested", "order": {"order_number": "ORDER-1"},
                    "created_at": "2026-12-29", "amount": 1000}]
        with patch("routes.auth.get_orders", side_effect=httpx.ConnectError("failure")), \
             patch("routes.auth.get_refunds", return_value=refunds), \
             self.assertLogs(self.app.logger, level="ERROR"):
            response = self.client.get("/mypage")
        self.assertEqual(response.status_code, 503)
        self.assertIn("주문 내역을 불러오지 못했습니다".encode(), response.data)
        self.assertIn("ORDER-1".encode(), response.data)
        self.assertIn("환불 진행중".encode(), response.data)

    def test_mypage_allows_retry_of_existing_refund(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        order_id = "11111111-1111-4111-8111-111111111111"
        order = {"id": order_id, "order_number": "ORDER-1", "status": "delivered",
                 "created_at": "2026-12-29", "total_amount": 43000, "items": []}
        refund = {"id": "refund-1", "order_id": order_id, "category": "상품불량",
                  "reason": "손상", "status": "requested", "created_at": "2026-12-29",
                  "amount": 0, "order": {"order_number": "ORDER-1", "status": "delivered"}}
        with patch("routes.auth.get_orders", return_value=[order]), \
             patch("routes.auth.get_refunds", return_value=[refund]):
            html = self.client.get("/mypage?tab=orders").get_data(as_text=True)
        self.assertIn("기존 신청 다시 처리", html)
        self.assertIn("상품불량 · 손상", html)
        self.assertIn("환불 금액: 계산 중", html)
        self.assertNotIn(">환불 신청</button>", html)

    def test_refund_request_checks_csrf_ownership_and_reason(self):
        order_id = "11111111-1111-4111-8111-111111111111"
        path = f"/order/{order_id}/refund"
        self.post("/auth/login", email="test@example.com", password="secret123")
        self.assertEqual(self.client.post(path, data={"reason": "사유"}).status_code, 400)
        client = Mock()
        orders, refunds = Mock(), Mock()
        client.table.side_effect = lambda name: {"orders": orders, "refunds": refunds}[name]
        order_result = orders.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute
        pending_result = refunds.select.return_value.eq.return_value.eq.return_value.eq.return_value.limit.return_value.execute
        order_result.return_value.data = []
        with patch("routes.auth.user_supabase_client", return_value=client), \
             patch("routes.auth.authenticated_user", return_value=None), \
             patch("routes.auth.has_email_identity", return_value=True):
            self.post(path, category="기타", reason="사유")
            refunds.select.assert_not_called()
            order_result.return_value.data = [{"id": order_id, "status": "pending"}]
            self.post(path, category="기타", reason="사유")
            refunds.select.assert_not_called()
            order_result.return_value.data = [{"id": order_id, "status": "delivered"}]
            pending_result.return_value.data = []
            self.post(path, category="기타", reason="  ")
            self.post(path, category="기타", reason="a" * 1001)
            self.post(path, category="잘못된 분류", reason="사유")
            refunds.insert.assert_not_called()
            client.rpc.assert_not_called()
            orders.select.return_value.eq.return_value.eq.assert_called_with("profile_id", "user-1")

    def test_refund_insert_finalize_and_retry_existing(self):
        order_id = "11111111-1111-4111-8111-111111111111"
        path = f"/order/{order_id}/refund"
        self.post("/auth/login", email="test@example.com", password="secret123")
        client = Mock()
        orders, refunds = Mock(), Mock()
        client.table.side_effect = lambda name: {"orders": orders, "refunds": refunds}[name]
        orders.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"id": order_id, "status": "paid"}
        ]
        pending_result = refunds.select.return_value.eq.return_value.eq.return_value.eq.return_value.limit.return_value.execute
        pending_result.return_value.data = []
        refunds.insert.return_value.execute.return_value.data = [{"id": "refund-1"}]
        with patch("routes.auth.user_supabase_client", return_value=client), \
             patch("routes.auth.authenticated_user", return_value=None), \
             patch("routes.auth.has_email_identity", return_value=True):
            client.rpc.return_value.execute.return_value.data = True
            response = self.post(path, category="사이즈불일치", reason="  사이즈 문제  ")
            self.assertEqual(response.location, "/mypage?tab=refunds")
            refunds.insert.assert_called_once_with({
                "profile_id": "user-1", "order_id": order_id,
                "category": "사이즈불일치", "reason": "사이즈 문제",
            })
            client.rpc.assert_called_once_with(
                "finalize_order_refund", {"p_order_id": order_id, "p_refund_id": "refund-1"}
            )
            self.assertIn("환불이 신청되었습니다. 영업일 기준 3~5일 내 처리됩니다".encode(), self.client.get(response.location).data)
            pending_result.return_value.data = [{"id": "refund-1"}]
            refunds.insert.reset_mock()
            client.rpc.reset_mock()
            response = self.post(path, category="기타", reason="다른 사유")
            self.assertIn("이미 신청된 환불".encode(), self.client.get(response.location).data)
            refunds.insert.assert_not_called()
            client.rpc.assert_not_called()
            client.rpc.return_value.execute.return_value.data = False
            response = self.post(path, retry="1")
            self.assertIn("환불 신청을 처리할 수 없습니다".encode(), self.client.get(response.location).data)
            refunds.insert.assert_not_called()
            client.rpc.assert_called_with(
                "finalize_order_refund", {"p_order_id": order_id, "p_refund_id": "refund-1"}
            )
            client.rpc.return_value.execute.side_effect = httpx.ConnectError("failure")
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.post(path, retry="1")
            self.assertIn("기존 신청을 다시 처리".encode(), self.client.get(response.location).data)
            client.rpc.return_value.execute.side_effect = None
            client.rpc.return_value.execute.return_value.data = True
            response = self.post(path, retry="1")
            self.assertIn("환불이 신청되었습니다. 영업일 기준 3~5일 내 처리됩니다".encode(), self.client.get(response.location).data)
            refunds.insert.assert_not_called()

    def test_refund_finalize_failure_recovers_saved_request(self):
        order_id = "11111111-1111-4111-8111-111111111111"
        path = f"/order/{order_id}/refund"
        self.post("/auth/login", email="test@example.com", password="secret123")
        client = Mock()
        orders, refunds = Mock(), Mock()
        client.table.side_effect = lambda name: {"orders": orders, "refunds": refunds}[name]
        orders.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"id": order_id, "status": "delivered"}
        ]
        pending = refunds.select.return_value.eq.return_value.eq.return_value.eq.return_value.limit.return_value.execute
        pending.return_value.data = []
        refunds.insert.return_value.execute.return_value.data = [{"id": "refund-1"}]
        client.rpc.return_value.execute.side_effect = httpx.ConnectError("failure")
        with patch("routes.auth.user_supabase_client", return_value=client), \
             patch("routes.auth.authenticated_user", return_value=None), \
             patch("routes.auth.has_email_identity", return_value=True):
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.post(path, category="상품불량", reason="불량")
            html = self.client.get(response.location).get_data(as_text=True)
            self.assertIn("기존 신청을 다시 처리", html)
            self.assertNotIn("환불이 신청되었습니다", html)
            pending.return_value.data = [{"id": "refund-1"}]
            client.rpc.return_value.execute.side_effect = None
            client.rpc.return_value.execute.return_value.data = True
            response = self.post(path, retry="1")
            self.assertIn("환불이 신청되었습니다. 영업일 기준 3~5일 내 처리됩니다".encode(), self.client.get(response.location).data)
            refunds.insert.assert_called_once()

    def test_demo_order_controls_are_visible_only_for_test_orders(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        order_id = "11111111-1111-4111-8111-111111111111"
        order = {"id": order_id, "order_number": "ORDER-1", "status": "paid",
                 "created_at": "2026-12-29", "total_amount": 3000,
                 "shipping_fee_text": "0",
                 "items": [{"price": 3000, "price_text": "3000", "quantity": 1}]}
        with patch("routes.auth.get_orders", return_value=[order]), \
             patch("routes.shop.test_payment_ready", return_value=True):
            page = self.client.get("/mypage?tab=orders").get_data(as_text=True)
        self.assertIn("테스트 진행: 상품 준비중", page)

        with patch("routes.auth.get_orders", return_value=[order]), \
             patch("routes.shop.test_payment_ready", return_value=False):
            page = self.client.get("/mypage?tab=orders").get_data(as_text=True)
        self.assertNotIn("테스트 진행:", page)

    def test_demo_order_transitions_are_sequential_and_test_database_only(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        order_id = "11111111-1111-4111-8111-111111111111"
        path = f"/mypage/orders/{order_id}/advance-demo"
        user_client, service_client = Mock(), Mock()
        order_query = user_client.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute
        order_query.return_value.data = [{"id": order_id, "status": "unpaid"}]
        update_result = service_client.table.return_value.update.return_value.eq.return_value.eq.return_value.eq.return_value.execute

        with patch("routes.shop.test_payment_ready", return_value=True), \
             patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.checkout_service_client", return_value=service_client):
            for current, expected in (
                ("unpaid", "paid"),
                ("paid", "preparing"),
                ("preparing", "shipped"),
                ("shipped", "delivered"),
            ):
                order_query.return_value.data = [{"id": order_id, "status": current}]
                update_result.return_value.data = [{"id": order_id, "status": expected}]
                response = self.post(path)
                self.assertEqual(response.status_code, 302)
                self.assertIn(expected, str(service_client.table.return_value.update.call_args))

            order_query.return_value.data = [{"id": order_id, "status": "delivered"}]
            service_client.table.return_value.update.reset_mock()
            response = self.post(path)
            self.assertEqual(response.status_code, 302)
            service_client.table.return_value.update.assert_not_called()

            with patch("routes.shop.test_payment_ready", return_value=False):
                response = self.post(path)
        self.assertEqual(response.status_code, 404)

    def test_mypage_reports_missing_profile_and_backend_failure(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        with patch("routes.auth.get_profile", return_value=None):
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.client.get("/mypage")
            self.assertIn("프로필 정보를 찾을 수 없습니다".encode(), response.data)
            self.assertNotIn(b'action="/mypage/profile"', response.data)
        with patch("routes.auth.get_profile", side_effect=httpx.ConnectError("fake-access-token")):
            with self.assertLogs(self.app.logger, level="ERROR") as logs:
                response = self.client.get("/mypage")
            self.assertEqual(response.status_code, 503)
            self.assertIn("회원 정보를 불러오지 못했습니다".encode(), response.data)
            self.assertNotIn("fake-access-token", str(logs.output))

    def test_profile_update_requires_login_and_csrf(self):
        self.assertEqual(self.client.get("/mypage").location, "/auth/login?error=login_required")
        self.assertEqual(
            self.post("/mypage/profile", full_name="이름", phone="010").location,
            "/auth/login?error=login_required",
        )
        self.post("/auth/login", email="test@example.com", password="secret123")
        self.assertEqual(self.client.post("/mypage/profile", data={
            "full_name": "이름", "phone": "010",
        }).status_code, 400)

    def test_profile_update_uses_user_client_and_only_editable_fields(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        client = Mock()
        client.table.return_value.update.return_value.eq.return_value.execute.return_value.data = [{"id": "user-1"}]
        with patch("routes.auth.user_supabase_client", return_value=client):
            response = self.post(
                "/mypage/profile", full_name=" 새 이름 ", phone=" 010-1234 ",
                email="other@example.com", role="admin", profile_id="user-2",
            )
        self.assertEqual(response.location, "/mypage")
        client.table.assert_called_once_with("profiles")
        update = client.table.return_value.update
        update.assert_called_once_with({"full_name": "새 이름", "phone": "010-1234"})
        update.return_value.eq.assert_called_once_with("id", "user-1")
        with self.client.session_transaction() as store_session:
            self.assertIn(["success", "내 정보를 수정했습니다."], store_session["_flashes"])

    def test_profile_update_rejects_missing_or_overlong_fields(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        client = Mock()
        with patch("routes.auth.user_supabase_client", return_value=client):
            for fields in ({"full_name": "이름"}, {"full_name": "a" * 101, "phone": "010"}):
                response = self.post("/mypage/profile", **fields)
                self.assertEqual(response.location, "/mypage")
            client.table.assert_not_called()

    def test_profile_update_reports_missing_profile_and_backend_failure(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        client = Mock()
        execute = client.table.return_value.update.return_value.eq.return_value.execute
        execute.return_value.data = []
        user = SimpleNamespace(email="test@example.com", identities=[SimpleNamespace(provider="email")])
        with patch("routes.auth.user_supabase_client", return_value=client), \
             patch("routes.auth.authenticated_user", return_value=user):
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.post("/mypage/profile", full_name="이름", phone="010")
            self.assertIn("프로필을 수정하지 못했습니다".encode(), self.client.get(response.location).data)
            execute.side_effect = httpx.ConnectError("fake-access-token")
            with self.assertLogs(self.app.logger, level="ERROR") as logs:
                response = self.post("/mypage/profile", full_name="이름", phone="010")
            self.assertIn("프로필을 수정하지 못했습니다".encode(), self.client.get(response.location).data)
            self.assertNotIn("fake-access-token", str(logs.output))

    def test_password_form_is_only_for_email_identity(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        html = self.client.get("/mypage").get_data(as_text=True)
        self.assertIn('action="/mypage/change-password"', html)
        self.assertLess(html.index('id="profile-panel"'), html.index('action="/mypage/change-password"'))
        self.assertLess(html.index('action="/mypage/change-password"'), html.index('id="orders-panel"'))
        for field in ("current_password", "new_password", "password_confirm"):
            self.assertIn(f'name="{field}"', html)
        for provider in ("azure", "kakao"):
            with self.subTest(provider=provider):
                self.user["identities"][0]["provider"] = provider
                self.assertNotIn(b'action="/mypage/change-password"', self.client.get("/mypage").data)
                response = self.post("/mypage/change-password", current_password="secret123",
                                     new_password="new-secret", password_confirm="new-secret")
                self.assertEqual(response.status_code, 403)
        self.user["identities"].append({
            "id": "identity-2", "identity_id": "identity-2", "user_id": "user-1",
            "identity_data": {}, "provider": "email", "created_at": "2024-01-01T00:00:00Z",
        })
        self.assertIn(b'action="/mypage/change-password"', self.client.get("/mypage").data)

    def test_password_change_requires_login_and_csrf(self):
        self.assertEqual(self.post("/mypage/change-password").location,
                         "/auth/login?error=login_required")
        self.post("/auth/login", email="test@example.com", password="secret123")
        self.assertEqual(self.client.post("/mypage/change-password").status_code, 400)

    def test_password_change_reauthenticates_and_uses_verified_user_session(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        with self.client.session_transaction() as browser_session:
            old_id = browser_session["auth_session_id"]
        self.auth_response.update(access_token="reauth-access", refresh_token="reauth-refresh")
        response = self.post("/mypage/change-password", current_password="secret123",
                             new_password="new-secret", password_confirm="new-secret")
        self.assertEqual(response.location, "/mypage")
        get_user, reauth, update = self.requests[-3:]
        self.assertEqual(get_user[1], "user")
        self.assertEqual(get_user[2]["jwt"], "fake-access-token")
        self.assertEqual(reauth[1], "token")
        self.assertEqual(reauth[2]["body"]["email"], "test@example.com")
        self.assertEqual(reauth[2]["body"]["password"], "secret123")
        self.assertEqual(update[1], "user")
        self.assertEqual(update[2]["jwt"], "reauth-access")
        self.assertEqual(update[2]["body"], {"password": "new-secret"})
        with self.client.session_transaction() as browser_session:
            new_id = browser_session["auth_session_id"]
            self.assertNotEqual(old_id, new_id)
        with self.app.app_context():
            saved = json.loads(FileSessionStore().get(new_id))
            self.assertIsNone(FileSessionStore().get(old_id))
        self.assertEqual(saved["access_token"], "reauth-access")
        self.assertEqual(saved["refresh_token"], "reauth-refresh")
        self.assertIn("비밀번호가 변경되었습니다".encode(), self.client.get(response.location).data)
        self.assert_no_tokens_in_session()

    def test_password_change_rejects_invalid_input_without_reauth(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        for current, new, confirm, message in (
            ("secret123", "short", "short", "비밀번호는 6자 이상이어야 합니다"),
            ("secret123", "new-secret", "different", "비밀번호가 서로 일치하지 않습니다"),
        ):
            with self.subTest(message=message):
                self.requests.clear()
                response = self.post("/mypage/change-password", current_password=current,
                                     new_password=new, password_confirm=confirm)
                self.assertIn(message.encode(), self.client.get(response.location).data)
                self.assertFalse(any(path == "token" for _, path, _ in self.requests))

    def test_password_change_rejects_same_password_after_verification(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        with patch.object(SyncGoTrueClient, "sign_out") as sign_out:
            response = self.post("/mypage/change-password", current_password="secret123",
                                 new_password="secret123", password_confirm="secret123")
        sign_out.assert_called_once_with({"scope": "local"})
        self.assertIn("새로운 비밀번호가 현재 비밀번호와 동일합니다".encode(),
                      self.client.get(response.location).data)
        self.assertFalse(any(method == "PUT" and path == "user" for method, path, _ in self.requests))

    def test_password_change_handles_wrong_password_and_server_error(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        self.error = AuthApiError("secret123 fake-access-token", 400, "invalid_credentials")
        self.error_path = "token"
        response = self.post("/mypage/change-password", current_password="secret123",
                             new_password="new-secret", password_confirm="new-secret")
        self.assertIn("현재 비밀번호가 일치하지 않습니다".encode(), self.client.get(response.location).data)
        response = self.post("/mypage/change-password", current_password="wrong-password",
                             new_password="wrong-password", password_confirm="wrong-password")
        self.assertIn("현재 비밀번호가 일치하지 않습니다".encode(), self.client.get(response.location).data)
        self.assertFalse(any(method == "PUT" and path == "user" for method, path, _ in self.requests))
        self.error = None
        with patch.object(SyncGoTrueClient, "update_user",
                          side_effect=AuthApiError("new-secret fake-access-token", 500, "server_error")):
            with self.assertLogs(self.app.logger, level="ERROR") as logs:
                response = self.post("/mypage/change-password", current_password="secret123",
                                     new_password="new-secret", password_confirm="new-secret")
        self.assertIn("비밀번호 변경 결과를 확인하지 못했습니다".encode(), self.client.get(response.location).data)
        self.assertNotIn("new-secret", str(logs.output))
        self.assertNotIn("fake-access-token", str(logs.output))

    def test_password_change_rejects_different_reauthenticated_user(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        other_user = SimpleNamespace(user=SimpleNamespace(id="user-2"), session=object())
        with patch.object(SyncGoTrueClient, "sign_in_with_password", return_value=other_user), \
             patch.object(SyncGoTrueClient, "update_user") as update:
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.post("/mypage/change-password", current_password="secret123",
                                     new_password="new-secret", password_confirm="new-secret")
        self.assertEqual(response.location, "/mypage")
        update.assert_not_called()

    def test_password_change_fails_closed_when_identity_is_unavailable(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        self.user["identities"] = None
        with self.assertLogs(self.app.logger, level="ERROR"):
            response = self.client.get("/mypage")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(b'action="/mypage/change-password"', response.data)
        with self.assertLogs(self.app.logger, level="ERROR"):
            response = self.post("/mypage/change-password", current_password="secret123",
                                 new_password="new-secret", password_confirm="new-secret")
        self.assertEqual(response.location, "/mypage")
        self.assertFalse(any(method == "PUT" and path == "user" for method, path, _ in self.requests))

    def test_expired_browser_session_requires_login(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        future = time.time() + 30 * 24 * 60 * 60 + 60
        with patch("routes.auth.time.time", return_value=future):
            response = self.client.get("/mypage")
        self.assertEqual(response.location, "/auth/login?error=login_required")

    def test_expired_files_are_cleaned_when_a_new_session_is_created(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        old_file = next(self.session_dir.glob("*.session"))
        expired_time = time.time() - 31 * 24 * 60 * 60
        os.utime(old_file, (expired_time, expired_time))
        with self.client.session_transaction() as browser_session:
            browser_session.clear()
        self.post("/auth/login", email="test@example.com", password="secret123")
        self.assertFalse(old_file.exists())
        self.assertEqual(len(list(self.session_dir.glob("*.session"))), 1)

    def test_tampered_session_file_is_rejected(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        with self.client.session_transaction() as browser_session:
            session_file = self.session_dir / f'{browser_session["auth_session_id"]}.session'
        session_file.write_bytes(b"tampered")
        with self.assertLogs(self.app.logger, level="ERROR"):
            response = self.client.get("/mypage")
        self.assertEqual(response.location, "/auth/login?error=login_required")

    def test_session_id_cannot_traverse_storage_directory(self):
        with self.app.app_context():
            with self.assertRaises(ValueError):
                FileSessionStore().get("../outside")

    def test_session_file_cannot_be_substituted_for_another_id(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        original = next(self.session_dir.glob("*.session"))
        other_id = secrets.token_urlsafe(32)
        (self.session_dir / f"{other_id}.session").write_bytes(original.read_bytes())
        with self.app.app_context():
            with self.assertRaises(ValueError):
                FileSessionStore().get(other_id)

    def test_azure_uses_local_storage_for_sessions(self):
        with patch.dict(os.environ, {"WEBSITE_SITE_NAME": "test-app", "AUTH_SESSION_DIR": ""}):
            app = create_app({
                "TESTING": True,
                "DATABASE": str(Path(self.temp_dir.name) / "azure.sqlite"),
            })
        self.assertEqual(
            app.config["AUTH_SESSION_DIR"],
            str(Path(tempfile.gettempdir()) / "vibe-fashion-auth-sessions"),
        )

    def test_get_logout_revokes_and_invalidates_old_cookie(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        old_cookie = self.client.get_cookie("session").value
        restored = SimpleNamespace(user=SimpleNamespace(id="user-1"))
        with patch.object(SyncGoTrueClient, "set_session", return_value=restored):
            with patch.object(SyncGoTrueClient, "sign_out") as sign_out:
                response = self.client.get("/auth/logout")
        self.assertEqual(response.location, "/auth/login?success=logged_out")
        sign_out.assert_called_once_with()
        stale_client = self.app.test_client()
        stale_client.set_cookie("session", old_cookie)
        self.assertEqual(stale_client.get("/mypage").location, "/auth/login?error=login_required")

    def test_logout_failure_clears_session_and_reports_error(self):
        self.post("/auth/login", email="test@example.com", password="secret123")
        with patch.object(SyncGoTrueClient, "set_session", side_effect=AuthApiError("error", 400, None)):
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.client.get("/auth/logout")
        self.assertEqual(response.location, "/auth/login?error=logout_failed")
        self.assertEqual(list(self.session_dir.glob("*.session")), [])
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("user_id", browser_session)

    def test_auth_forms_require_csrf(self):
        for path in ("/auth/login", "/auth/signup", "/auth/forgot-password", "/auth/reset-password", "/auth/logout"):
            with self.subTest(path=path):
                self.assertEqual(self.client.post(path).status_code, 400)


if __name__ == "__main__":
    unittest.main()
