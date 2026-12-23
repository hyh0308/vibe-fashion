import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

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
            }
        )
        self.client = self.app.test_client()
        self.supabase_client = MagicMock()
        self.supabase_client.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {
                "name": "베이직 크롭 티셔츠",
                "price": 29900,
                "sale_price": 19900,
                "thumbnail_url": "https://picsum.photos/seed/vibe-shirt/600/600",
                "category": {"name": "상의"},
            },
            {
                "name": "와이드 데님 팬츠",
                "price": 39900,
                "sale_price": None,
                "thumbnail_url": "https://picsum.photos/seed/vibe-pants/600/600",
                "category": {"name": "하의"},
            },
            {
                "name": "오버핏 코튼 자켓",
                "price": 59900,
                "sale_price": None,
                "thumbnail_url": "https://picsum.photos/seed/vibe-jacket/600/600",
                "category": {"name": "아우터"},
            },
            {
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
            "name, price, sale_price, thumbnail_url, category:categories(name)"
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

    def test_checkout_saves_order_with_shipping_and_clears_cart(self):
        token = self.csrf_token()
        self.client.post("/cart/add/4", data={"csrf_token": token})

        cart_response = self.client.get("/cart")
        self.assertIn("32,000원".encode(), cart_response.data)

        response = self.client.post(
            "/checkout",
            data={
                "csrf_token": token,
                "name": "홍길동",
                "phone": "010-1234-5678",
                "address": "서울시 마포구",
            },
        )
        self.assertEqual(response.status_code, 302)
        order_url = response.headers["Location"]
        self.assertRegex(order_url, re.compile(r"/order/[A-Za-z0-9_-]+$"))

        complete = self.client.get(order_url)
        self.assertEqual(complete.status_code, 200)
        self.assertIn("홍길동".encode(), complete.data)
        self.assertIn("32,000원".encode(), complete.data)
        self.assertEqual(self.client.get("/cart").status_code, 200)
        self.assertIn("장바구니가 비어 있어요.".encode(), self.client.get("/cart").data)

    def test_checkout_rejects_missing_delivery_details(self):
        token = self.csrf_token()
        self.client.post("/cart/add/1", data={"csrf_token": token})

        response = self.client.post(
            "/checkout",
            data={"csrf_token": token, "name": "", "phone": "", "address": ""},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("모두 입력해 주세요.".encode(), response.data)

    def test_checkout_rejects_cart_quantity_above_inventory(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["cart"] = {"4": 13}

        response = self.client.post(
            "/checkout",
            data={
                "csrf_token": token,
                "name": "홍길동",
                "phone": "010-1234-5678",
                "address": "서울시 마포구",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/cart")
        connection = sqlite3.connect(self.database)
        try:
            self.assertEqual(connection.execute("SELECT stock FROM inventory WHERE id = 4").fetchone()[0], 12)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 0)
        finally:
            connection.close()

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
