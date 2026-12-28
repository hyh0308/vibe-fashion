import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from supabase_auth import SyncGoTrueClient
from supabase_auth.errors import AuthApiError

from app import RedactingRequestHandler, create_app


class AuthTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.app = create_app({
            "TESTING": True,
            "SECRET_KEY": "test-key",
            "DATABASE": str(Path(self.temp_dir.name) / "test.sqlite"),
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_PUBLISHABLE_KEY": "test-key",
            "SITE_URL": "https://shop.example",
        })
        self.client = self.app.test_client()
        self.requests = []
        self.user = {
            "id": "user-1", "app_metadata": {}, "user_metadata": {},
            "aud": "authenticated", "created_at": "2024-01-01T00:00:00Z",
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
            if path == "signup" or (path == "user" and method == "PUT"):
                return httpx.Response(200, json=self.user)
            if path == "recover":
                return httpx.Response(200, json={})
            return httpx.Response(200, json=self.auth_response)

        patcher = patch.object(SyncGoTrueClient, "_request", autospec=True, side_effect=fake_request)
        patcher.start()
        self.addCleanup(patcher.stop)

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

    def test_development_access_log_omits_auth_callback_query(self):
        for path in ("/auth/confirm", "/auth/reset-password"):
            with self.subTest(path=path):
                handler = object.__new__(RedactingRequestHandler)
                handler.path = f"{path}?code=fake-code"
                handler.command = "GET"
                handler.request_version = "HTTP/1.1"
                handler.log = Mock()
                handler.log_request(302)
                self.assertNotIn("fake-code", str(handler.log.call_args))
                self.assertIn(path, str(handler.log.call_args))
                self.assertEqual(handler.path, f"{path}?code=fake-code")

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
        self.assertEqual(self.post("/auth/logout").location, "/auth/login")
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
            from types import SimpleNamespace
            verify.return_value = SimpleNamespace(user=SimpleNamespace(id="user-1"), session=object())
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

    def test_auth_forms_require_csrf(self):
        for path in ("/auth/login", "/auth/signup", "/auth/forgot-password", "/auth/reset-password", "/auth/logout"):
            with self.subTest(path=path):
                self.assertEqual(self.client.post(path).status_code, 400)


if __name__ == "__main__":
    unittest.main()
