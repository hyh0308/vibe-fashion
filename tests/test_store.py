import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

from app import create_app


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Path(self.temp_dir.name) / "test.sqlite"
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "DATABASE": str(self.database),
                "SUPABASE_URL": "https://example.supabase.co",
                "SUPABASE_PUBLISHABLE_KEY": "test-publishable-key",
                "AUTH_SESSION_DIR": str(Path(self.temp_dir.name) / "sessions"),
            }
        )
        self.client = self.app.test_client()
        self.supabase_client = MagicMock()
        self.supabase_client.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {
                "id": "98a7f391-5080-4e96-96aa-aa9237207d7d",
                "options": [{"id": "11111111-1111-1111-1111-111111111111", "color": "블랙", "size": "M", "stock": 10, "additional_price": 0}],
                "name": "베이직 크롭 티셔츠",
                "price": 29900,
                "sale_price": 19900,
                "thumbnail_url": "https://picsum.photos/seed/vibe-shirt/600/600",
                "category": {"name": "상의"},
            },
            {
                "id": "96516bfd-663e-4df8-af73-d25240283dbe",
                "options": [],
                "name": "와이드 데님 팬츠",
                "price": 39900,
                "sale_price": None,
                "thumbnail_url": "https://picsum.photos/seed/vibe-pants/600/600",
                "category": {"name": "하의"},
            },
            {
                "id": "1e7f3ffb-53aa-41c3-9cd5-ec2eeb009700",
                "options": [],
                "name": "오버핏 코튼 자켓",
                "price": 59900,
                "sale_price": None,
                "thumbnail_url": "https://picsum.photos/seed/vibe-jacket/600/600",
                "category": {"name": "아우터"},
            },
            {
                "id": "829b84da-6440-4d13-a4e5-b697aa9f2e6a",
                "options": [],
                "name": "플로럴 미디 원피스",
                "price": 45900,
                "sale_price": None,
                "thumbnail_url": "https://picsum.photos/seed/vibe-dress/600/600",
                "category": {"name": "원피스/세트"},
            },
        ]
        self.supabase_patcher = patch(
            "routes.shop.create_client", return_value=self.supabase_client
        )
        self.supabase_patcher.start()
        self.addCleanup(self.supabase_patcher.stop)

    def tearDown(self):
        self.temp_dir.cleanup()

    def csrf_token(self):
        self.client.get("/")
        with self.client.session_transaction() as store_session:
            return store_session["csrf_token"]

    def test_catalog_search_filters_products(self):
        response = self.client.get("/?q=티셔츠")

        self.assertEqual(response.status_code, 200)
        self.assertIn("베이직 크롭 티셔츠".encode(), response.data)
        self.assertNotIn("와이드 데님 팬츠".encode(), response.data)

    def test_homepage_shows_featured_supabase_products(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"VIBE-FASHION", response.data)
        self.assertIn(b"bootstrap@5.3.3", response.data)
        self.assertEqual(response.data.count(b'class="card product-card h-100 border-0"'), 4)
        product_image_count = sum(
            response.data.count(f"https://picsum.photos/seed/vibe-{seed}".encode())
            for seed in ("shirt", "pants", "jacket", "dress")
        )
        self.assertEqual(product_image_count, 4)
        self.assertIn("19,900원".encode(), response.data)
        self.assertIn("39,900원".encode(), response.data)

        select = self.supabase_client.table.return_value.select
        self.supabase_client.table.assert_called_once_with("products")
        select.assert_called_once_with(
            "id,name,price,sale_price,thumbnail_url,category:categories(name),"
            "options:product_options(id,color,size,additional_price,stock)"
        )
        query = select.return_value
        query.eq.assert_called_once_with("is_active", True)
        query.eq.return_value.eq.assert_called_once_with("is_featured", True)
        query.eq.return_value.eq.return_value.limit.assert_called_once_with(4)

    def test_homepage_logs_supabase_failure_and_renders_empty_catalog(self):
        with patch("routes.shop.create_client", side_effect=ConnectionError("offline")):
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'class="card product-card h-100 border-0"', response.data)
        self.assertIn("찾으시는 상품이 없어요.".encode(), response.data)

    def test_cart_requires_csrf_token(self):
        response = self.client.post("/cart/add/1")

        self.assertEqual(response.status_code, 400)

    def test_cart_and_checkout_require_login(self):
        self.assertEqual(self.client.get("/cart").location, "/auth/login?error=login_required")
        self.assertEqual(self.client.get("/checkout").location, "/auth/login?error=login_required")
        self.assertEqual(self.client.get("/order/example").location, "/auth/login?error=login_required")

    def test_add_to_cart_uses_selected_option_and_user_identity(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        options = MagicMock()
        carts = MagicMock()
        user_client.table.side_effect = lambda name: {"product_options": options, "carts": carts}[name]
        options.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{"stock": 2}]
        carts.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = []
        product_id = "98a7f391-5080-4e96-96aa-aa9237207d7d"
        option_id = "11111111-1111-1111-1111-111111111111"
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            response = self.client.post(f"/cart/add/{product_id}", data={
                "csrf_token": token, "option_id": option_id,
            })
        self.assertEqual(response.location, "/")
        carts.insert.assert_called_once_with({
            "profile_id": "user-1", "product_id": product_id,
            "option_id": option_id, "quantity": 1,
        })

    def test_checkout_uses_user_client_and_atomic_checkout_rpc(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        user_client.rpc.return_value.execute.return_value.data = "order-123"
        items = [{"name": "티셔츠", "quantity": 1, "subtotal": 29000}]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client), \
             patch("routes.shop.get_cart_items", return_value=items):
            response = self.client.post("/checkout", data={
                "csrf_token": token, "name": "홍길동",
                "phone": "010-1234-5678", "address": "서울시 마포구",
            })
        self.assertEqual(response.location, "/order/order-123")
        user_client.rpc.assert_called_once_with("checkout_cart", {
            "recipient": "홍길동", "phone": "010-1234-5678", "address": "서울시 마포구",
        })
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 0)

    def test_uncertain_checkout_does_not_send_user_to_placeholder_orders(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        user_client.rpc.return_value.execute.side_effect = httpx.ConnectError("offline")
        items = [{"name": "티셔츠", "quantity": 1, "subtotal": 29000}]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client), \
             patch("routes.shop.get_cart_items", return_value=items) as cart_items:
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.client.post("/checkout", data={
                    "csrf_token": token, "name": "홍길동",
                    "phone": "010-1234-5678", "address": "서울시 마포구",
                })
            self.assertEqual(response.location, "/cart")
            cart_items.return_value = []
            cart = self.client.get(response.location)
        self.assertIn("중복 주문을 방지하려면 다시 시도하지 말고".encode(), cart.data)

    def test_unavailable_cart_item_can_be_removed_but_not_ordered(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        query = user_client.table.return_value.select.return_value.eq.return_value.execute
        query.return_value.data = [{
            "id": "11111111-1111-1111-1111-111111111111",
            "quantity": 1, "product": None, "option": None,
        }]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            cart = self.client.get("/cart")
            checkout = self.client.post("/checkout", data={
                "csrf_token": token, "name": "홍길동",
                "phone": "010-1234-5678", "address": "서울시 마포구",
            })
        self.assertEqual(cart.status_code, 200)
        self.assertIn("판매 중지 상품".encode(), cart.data)
        self.assertEqual(checkout.location, "/cart")
        user_client.rpc.assert_not_called()

    def test_order_lookup_uses_authenticated_profile(self):
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        result = user_client.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute
        result.return_value.data = []
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            response = self.client.get("/order/other-order")
        self.assertEqual(response.status_code, 404)
        query = user_client.table.return_value.select.return_value.eq.return_value
        query.eq.assert_called_once_with("profile_id", "user-1")

    def test_existing_database_gets_order_reference_migration(self):
        legacy_database = Path(self.temp_dir.name) / "legacy.sqlite"
        connection = sqlite3.connect(legacy_database)
        connection.execute(
            """
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_name TEXT NOT NULL,
                phone TEXT NOT NULL,
                address TEXT NOT NULL,
                total INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            "INSERT INTO orders (customer_name, phone, address, total) VALUES (?, ?, ?, ?)",
            ("기존 고객", "010-0000-0000", "서울", 50000),
        )
        connection.commit()
        connection.close()

        create_app({"TESTING": True, "DATABASE": str(legacy_database)})

        connection = sqlite3.connect(legacy_database)
        try:
            reference = connection.execute("SELECT reference FROM orders WHERE id = 1").fetchone()[0]
            self.assertTrue(reference)
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
