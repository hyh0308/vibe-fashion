import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from postgrest.exceptions import APIError

from app import create_app
from routes.payment import PaymentProblem
from routes.shop import get_cart_items, toss_order_details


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
                "CHECKOUT_TEST_SUPABASE_URL": "https://example.supabase.co",
                "CHECKOUT_PRODUCTION_SUPABASE_URL": "https://production.supabase.co",
                "CHECKOUT_TEST_SECRET_KEY": "test-only-key",
                "TOSS_CLIENT_KEY": "test_ck_client",
                "TOSS_SECRET_KEY": "test_sk_secret",
                "TOSS_DEMO_CHECKOUT_ENABLED": "false",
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

    def test_all_products_shows_regular_sale_and_zero_prices(self):
        query = self.supabase_client.table.return_value.select.return_value.eq.return_value.order.return_value.range.return_value.execute
        query.return_value.data = [
            {"id": "98a7f391-5080-4e96-96aa-aa9237207d7d", "name": "할인 상품",
             "price": 10000, "sale_price": 0, "thumbnail_url": "", "category": None, "options": []},
            {"id": "96516bfd-663e-4df8-af73-d25240283dbe", "name": "정가 상품",
             "price": 5000, "sale_price": None, "thumbnail_url": "", "category": None, "options": []},
        ]
        response = self.client.get("/products")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("10,000원", html)
        self.assertIn(">0원</strong>", html)
        self.assertIn("5,000원", html)
        self.assertIn('/products/98a7f391-5080-4e96-96aa-aa9237207d7d', html)
        self.assertIn('<del>10,000원</del>', html)
        self.supabase_client.table.return_value.select.return_value.eq.assert_called_once_with("is_active", True)

    def test_all_products_fetches_additional_pages(self):
        query = self.supabase_client.table.return_value.select.return_value.eq.return_value.order.return_value.range
        item = {"id": "98a7f391-5080-4e96-96aa-aa9237207d7d", "name": "상품",
                "price": 10000, "sale_price": None, "thumbnail_url": "", "category": None, "options": []}
        query.return_value.execute.side_effect = [
            MagicMock(data=[item] * 500),
            MagicMock(data=[{**item, "name": "마지막 상품"}]),
        ]
        response = self.client.get("/products?q=마지막")
        self.assertEqual(response.status_code, 200)
        self.assertIn("마지막 상품".encode(), response.data)
        self.assertEqual([call.args for call in query.call_args_list], [(0, 499), (500, 999)])

    def test_product_detail_uses_active_product_and_distinct_color_view(self):
        product_id = "98a7f391-5080-4e96-96aa-aa9237207d7d"
        products, colors = MagicMock(), MagicMock()
        self.supabase_client.table.side_effect = lambda name: {"products": products, "product_colors": colors}[name]
        products.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{
            "id": product_id, "name": "티셔츠", "price": 10000, "sale_price": 0, "thumbnail_url": "",
        }]
        colors.select.return_value.eq.return_value.order.return_value.execute.return_value.data = [
            {"color": "블랙"}, {"color": "화이트"},
        ]
        response = self.client.get(f"/products/{product_id}")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        for text in ("티셔츠", "10,000원", "0원", "블랙", "화이트", "장바구니 담기"):
            self.assertIn(text, html)
        self.assertIn(">0원</strong>", html)
        self.assertIn(f'data-options-url="/api/products/{product_id}/sizes"', html)
        colors.select.return_value.eq.assert_called_once_with("product_id", product_id)
        products.select.return_value.eq.return_value.eq.assert_called_once_with("is_active", True)

    def test_options_are_scoped_by_active_product_and_selected_color(self):
        product_id = "98a7f391-5080-4e96-96aa-aa9237207d7d"
        products, options = MagicMock(), MagicMock()
        self.supabase_client.table.side_effect = lambda name: {"products": products, "product_options": options}[name]
        product_query = products.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute
        product_query.return_value.data = [{"id": product_id, "price": 10000, "sale_price": 0}]
        records = [{"id": "option-1", "size": "S", "stock": 0, "additional_price": 0},
                   {"id": "option-2", "size": "M", "stock": 3, "additional_price": 500}]
        query = options.select.return_value.eq.return_value.eq.return_value.order.return_value.execute
        query.return_value.data = records
        response = self.client.get(f"/api/products/{product_id}/sizes", query_string={"color": " 블랙 "})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), [
            {**records[0], "unit_price": "0"},
            {**records[1], "unit_price": "500"},
        ])
        options.select.return_value.eq.assert_called_once_with("product_id", product_id)
        options.select.return_value.eq.return_value.eq.assert_called_once_with("color", " 블랙 ")
        self.assertEqual(self.client.get(f"/api/products/{product_id}/sizes").status_code, 400)
        self.assertEqual(
            self.client.get(f"/products/{product_id}/options", query_string={"color": "블랙"}).status_code,
            200,
        )
        product_query.return_value.data = []
        self.assertEqual(self.client.get(f"/products/{product_id}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/products/{product_id}/sizes?color=black").status_code, 404)

    def test_sizes_calculates_unit_price_from_regular_or_sale_price(self):
        product_id = "98a7f391-5080-4e96-96aa-aa9237207d7d"
        products, options = MagicMock(), MagicMock()
        self.supabase_client.table.side_effect = lambda name: {"products": products, "product_options": options}[name]
        product_query = products.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute
        query = options.select.return_value.eq.return_value.eq.return_value.order.return_value.execute
        query.return_value.data = [{"id": "option-1", "size": "M", "stock": 3, "additional_price": "0.2"}]
        for sale_price, expected in ((None, "0.3"), (0, "0.2"), ("1.5", "1.7")):
            with self.subTest(sale_price=sale_price):
                product_query.return_value.data = [{"id": product_id, "price": "0.1", "sale_price": sale_price}]
                response = self.client.get(f"/api/products/{product_id}/sizes?color=black")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()[0]["unit_price"], expected)
        query.return_value.data = []
        self.assertEqual(self.client.get(f"/api/products/{product_id}/sizes?color=black").get_json(), [])

    def test_sizes_reports_database_failure(self):
        product_id = "98a7f391-5080-4e96-96aa-aa9237207d7d"
        self.supabase_client.table.side_effect = httpx.ConnectError("offline")
        with self.assertLogs(self.app.logger, level="ERROR"):
            response = self.client.get(f"/api/products/{product_id}/sizes?color=black")
        self.assertEqual(response.status_code, 503)

    def test_cart_price_includes_option_price_when_sale_price_is_zero(self):
        user_client = MagicMock()
        user_client.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [{
            "id": "cart-1", "quantity": 2,
            "product": {"name": "상품", "price": 10000, "sale_price": 0,
                        "thumbnail_url": "", "category": None},
            "option": {"color": "블랙", "size": "M", "stock": 3, "additional_price": 500},
        }]
        with self.app.test_request_context("/cart"):
            from flask import session
            session["user_id"] = "user-1"
            with patch("routes.shop.user_supabase_client", return_value=user_client):
                items = get_cart_items()
        self.assertEqual(items[0]["price"], 500)
        self.assertEqual(items[0]["subtotal"], 1000)

    def test_cart_shows_sold_out_item_and_disables_checkout(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        carts = user_client.table.return_value
        carts.select.return_value.execute.return_value.data = [{"quantity": 2}]
        carts.select.return_value.eq.return_value.execute.return_value.data = [{
            "id": "11111111-1111-1111-1111-111111111111", "quantity": 2,
            "product": {"name": "품절 상품", "price": 30000, "sale_price": 25000,
                        "thumbnail_url": "", "category": {"name": "상의"}},
            "option": {"color": "블랙", "size": "M", "stock": 0, "additional_price": 0},
        }]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            page = self.client.get("/cart").get_data(as_text=True)
            self.assertIn("품절됨", page)
            self.assertIn("블랙 / M", page)
            self.assertIn("25,000원", page)
            self.assertIn("50,000원", page)
            self.assertIn('id="cart-shipping">무료', page)
            self.assertIn('aria-label="품절 상품 수량 줄이기" disabled', page)
            self.assertIn('aria-label="품절 상품 수량 늘리기" disabled', page)
            self.assertRegex(page, r'id="cart-checkout"[^>]*disabled')
            self.assertIn('action="/order/checkout"', page)
            self.assertEqual(self.client.get("/order/checkout").location, "/cart")
            with self.client.session_transaction() as store_session:
                self.assertIn(["error", "품절된 상품이 있어 주문할 수 없습니다"], store_session["_flashes"])
            self.assertEqual(self.client.post("/order/checkout", data={
                "csrf_token": token, "name": "홍길동", "phone": "123", "address": "서울",
            }).location, "/cart")
            user_client.rpc.assert_not_called()
        self.assertIn("product:products!carts_product_id_fkey",
                      str(carts.select.call_args_list))
        self.assertIn("option:product_options!cart_option_product_fk",
                      str(carts.select.call_args_list))

    def test_product_detail_reports_database_failure(self):
        product_id = "98a7f391-5080-4e96-96aa-aa9237207d7d"
        self.supabase_client.table.side_effect = httpx.ConnectError("offline")
        with self.assertLogs(self.app.logger, level="ERROR"):
            response = self.client.get(f"/products/{product_id}")
        self.assertEqual(response.status_code, 503)

    def test_cart_requires_csrf_token(self):
        response = self.client.post("/cart/add/1")

        self.assertEqual(response.status_code, 400)

    def test_cart_and_checkout_require_login(self):
        self.assertEqual(self.client.get("/cart").location, "/auth/login?error=login_required")
        self.assertEqual(self.client.get("/checkout").location, "/auth/login?error=login_required")
        self.assertEqual(self.client.get("/order/checkout").location, "/auth/login?error=login_required")
        self.assertEqual(self.client.get("/order/example").location, "/auth/login?error=login_required")

    def test_checkout_redirects_empty_cart(self):
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        with patch("routes.auth.user_supabase_client"), \
             patch("routes.shop.get_cart_items", return_value=[]):
            self.assertEqual(self.client.get("/order/checkout").location, "/cart")

    def test_create_order_requires_login_csrf_and_test_environment(self):
        self.assertEqual(self.client.post("/order/create", json={}).location,
                         "/auth/login?error=login_required")
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            self.assertEqual(self.client.post("/order/create", json={}).status_code, 400)
            self.app.config["CHECKOUT_TEST_SUPABASE_URL"] = ""
            response = self.client.post("/order/create", json={}, headers={"X-CSRF-Token": token})
            self.assertEqual(response.status_code, 403)
        user_client.rpc.assert_not_called()

    def test_create_order_uses_user_jwt_rpc_and_ignores_forged_fields(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        user_client.rpc.return_value.execute.return_value.data = [{
            "order_id": "order-id", "order_number": "order-number",
        }]
        payload = {
            "name": "홍길동", "phone": "010-1234-5678", "address": "서울시 마포구",
            "profile_id": "another-user", "price": 0, "quantity": 1000,
        }
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            response = self.client.post("/order/create", json=payload, headers={"X-CSRF-Token": token})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json(), {
            "success": True, "order_id": "order-id", "order_number": "order-number",
        })
        user_client.rpc.assert_called_once_with("create_pending_order", {
            "recipient": "홍길동", "phone": "010-1234-5678", "address": "서울시 마포구",
        })
        user_client.table.assert_not_called()

    def test_create_order_reports_validation_and_uncertain_results(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        execution = user_client.rpc.return_value.execute
        data = {"name": "홍길동", "phone": "010-1234-5678", "address": "서울시 마포구"}
        headers = {"X-CSRF-Token": token}
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            self.assertEqual(self.client.post("/order/create", json=[], headers=headers).status_code, 400)
            self.assertEqual(self.client.post("/order/create", json={**data, "name": None}, headers=headers).status_code, 400)
            for message, status in (
                ("ORDER_EMPTY_CART", 400), ("ORDER_INVALID_DELIVERY", 400), ("ORDER_INVALID_CART", 409),
            ):
                execution.side_effect = APIError({"message": message, "code": "P0001", "details": None, "hint": None})
                self.assertEqual(self.client.post("/order/create", json=data, headers=headers).status_code, status)
            execution.side_effect = httpx.ConnectError("fake-access-token")
            with self.assertLogs(self.app.logger, level="ERROR") as logs:
                response = self.client.post("/order/create", json=data, headers=headers)
            self.assertEqual(response.status_code, 503)
            self.assertIn("중복 생성 방지", response.get_json()["message"])
            self.assertNotIn("fake-access-token", str(logs.output))
            execution.side_effect = None
            execution.return_value.data = []
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.client.post("/order/create", data={**data, "csrf_token": token})
            self.assertEqual(response.status_code, 503)
            self.assertIn("중복 생성 방지", response.get_json()["message"])

    def test_cart_add_api_requires_login_before_csrf(self):
        response = self.client.post("/cart/add", json={"option_id": "missing", "quantity": 1})
        self.assertEqual(response.location, "/auth/login?error=login_required")

    def test_cart_add_api_inserts_and_accumulates_using_user_identity(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client, options, carts = MagicMock(), MagicMock(), MagicMock()
        user_client.table.side_effect = lambda name: {"product_options": options, "carts": carts}[name]
        option_id = "11111111-1111-1111-1111-111111111111"
        product_id = "98a7f391-5080-4e96-96aa-aa9237207d7d"
        options.select.return_value.eq.return_value.execute.return_value.data = [{
            "id": option_id, "product_id": product_id, "stock": 10,
        }]
        carts.upsert.return_value.execute.return_value.data = [{"id": "cart-1"}]
        query = carts.select.return_value.eq.return_value.eq.return_value.execute
        query.return_value.data = []
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            payload = {"option_id": option_id, "quantity": 3, "product_id": "forged", "profile_id": "other"}
            self.assertEqual(self.client.post("/cart/add", json=payload).status_code, 400)
            response = self.client.post("/cart/add", json=payload, headers={"X-CSRF-Token": token})
            self.assertEqual(response.get_json(), {"success": True, "message": "장바구니에 담겼습니다"})
            carts.upsert.assert_called_once_with({
                "profile_id": "user-1", "option_id": option_id, "product_id": product_id, "quantity": 3,
            }, on_conflict="profile_id,option_id", ignore_duplicates=True)
            query.return_value.data = [{"id": "cart-1", "quantity": 3}]
            carts.update.return_value.eq.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{"id": "cart-1"}]
            response = self.client.post("/cart/add", data={
                "option_id": option_id, "quantity": "2", "csrf_token": token,
            })
            self.assertEqual(response.status_code, 200)
            carts.update.assert_called_once_with({"quantity": 5})

    def test_cart_add_api_rejects_insufficient_stock_without_writing(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client, options, carts = MagicMock(), MagicMock(), MagicMock()
        user_client.table.side_effect = lambda name: {"product_options": options, "carts": carts}[name]
        option_id = "11111111-1111-1111-1111-111111111111"
        options.select.return_value.eq.return_value.execute.return_value.data = [{
            "id": option_id, "product_id": "product-1", "stock": 4,
        }]
        query = carts.select.return_value.eq.return_value.eq.return_value.execute
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            for existing, requested in (([], 5), ([{"id": "cart-1", "quantity": 3}], 2)):
                query.return_value.data = existing
                response = self.client.post("/cart/add", json={"option_id": option_id, "quantity": requested},
                                            headers={"X-CSRF-Token": token})
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.get_json(), {"success": False, "message": "재고가 부족합니다(현재 4개)"})
            carts.insert.assert_not_called()
            carts.update.assert_not_called()
            carts.upsert.assert_not_called()

    def test_cart_add_api_rejects_invalid_data_and_missing_options(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        user_client.table.return_value.select.return_value.eq.return_value.execute.return_value.data = []
        headers = {"X-CSRF-Token": token}
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            option_id = "11111111-1111-1111-1111-111111111111"
            for value in (0, -1, 1.5, True, "1.5", None):
                response = self.client.post("/cart/add", json={"option_id": option_id, "quantity": value}, headers=headers)
                self.assertEqual(response.status_code, 400)
            self.assertEqual(self.client.post("/cart/add", json={"option_id": "invalid", "quantity": 1}, headers=headers).status_code, 400)
            self.assertEqual(self.client.post("/cart/add", json={"option_id": option_id, "quantity": 1}, headers=headers).status_code, 404)
            user_client.table.return_value.insert.assert_not_called()
            user_client.table.return_value.update.assert_not_called()
            user_client.table.return_value.upsert.assert_not_called()

    def test_cart_add_api_rechecks_after_concurrent_insert(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client, options, carts = MagicMock(), MagicMock(), MagicMock()
        user_client.table.side_effect = lambda name: {"product_options": options, "carts": carts}[name]
        option_id = "11111111-1111-1111-1111-111111111111"
        options.select.return_value.eq.return_value.execute.return_value.data = [{
            "id": option_id, "product_id": "product-1", "stock": 5,
        }]
        carts.select.return_value.eq.return_value.eq.return_value.execute.side_effect = [
            MagicMock(data=[]), MagicMock(data=[{"id": "cart-1", "quantity": 3}]),
        ]
        carts.upsert.return_value.execute.return_value.data = []
        carts.update.return_value.eq.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{"id": "cart-1"}]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            response = self.client.post("/cart/add", json={"option_id": option_id, "quantity": 2},
                                        headers={"X-CSRF-Token": token})
        self.assertEqual(response.status_code, 200)
        carts.upsert.assert_called_once()
        carts.update.assert_called_once_with({"quantity": 5})
        self.assertEqual(options.select.return_value.eq.return_value.execute.call_count, 2)

    def test_cart_add_api_preserves_existing_cart_limit(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client, options, carts = MagicMock(), MagicMock(), MagicMock()
        user_client.table.side_effect = lambda name: {"product_options": options, "carts": carts}[name]
        option_id = "11111111-1111-1111-1111-111111111111"
        options.select.return_value.eq.return_value.execute.return_value.data = [{
            "id": option_id, "product_id": "product-1", "stock": 100,
        }]
        carts.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = []
        carts.upsert.return_value.execute.return_value.data = [{"id": "cart-1"}]
        headers = {"X-CSRF-Token": token}
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            rejected = self.client.post("/cart/add", json={"option_id": option_id, "quantity": 100}, headers=headers)
            self.assertEqual(rejected.status_code, 400)
            self.assertIn("최대 99개", rejected.get_json()["message"])
            carts.upsert.assert_not_called()
            accepted = self.client.post("/cart/add", json={"option_id": option_id, "quantity": 99}, headers=headers)
            self.assertEqual(accepted.status_code, 200)

    def test_cart_add_api_reports_conflicts_and_database_errors(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client, options, carts = MagicMock(), MagicMock(), MagicMock()
        user_client.table.side_effect = lambda name: {"product_options": options, "carts": carts}[name]
        option_id = "11111111-1111-1111-1111-111111111111"
        options.select.return_value.eq.return_value.execute.return_value.data = [{
            "id": option_id, "product_id": "product-1", "stock": 5,
        }]
        carts.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{"id": "cart-1", "quantity": 1}]
        carts.update.return_value.eq.return_value.eq.return_value.eq.return_value.execute.return_value.data = []
        data, headers = {"option_id": option_id, "quantity": 1}, {"X-CSRF-Token": token}
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            with self.assertLogs(self.app.logger, level="WARNING"):
                response = self.client.post("/cart/add", json=data, headers=headers)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(carts.update.call_count, 3)
            options.select.return_value.eq.return_value.execute.side_effect = httpx.ConnectError("fake-access-token")
            with self.assertLogs(self.app.logger, level="ERROR") as logs:
                response = self.client.post("/cart/add", json=data, headers=headers)
            self.assertEqual(response.status_code, 503)
            self.assertIn("장바구니를 확인해 주세요", response.get_json()["message"])
            self.assertNotIn("fake-access-token", str(logs.output))

    def test_cart_patch_requires_login_and_csrf(self):
        path = "/cart/11111111-1111-1111-1111-111111111111"
        self.assertEqual(self.client.patch(path, json={"quantity": 1}).location,
                         "/auth/login?error=login_required")
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            self.assertEqual(self.client.patch(path, json={"quantity": 1}).status_code, 400)
        user_client.table.assert_not_called()

    def test_cart_patch_updates_owned_item_and_returns_subtotal(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        carts = user_client.table.return_value
        cart_id = "11111111-1111-1111-1111-111111111111"
        item = {
            "id": cart_id, "quantity": 1,
            "product": {"price": 10000, "sale_price": 0},
            "option": {"stock": 3, "additional_price": 500},
        }
        selected = carts.select.return_value.eq.return_value.eq.return_value.execute
        selected.return_value.data = [item]
        changed = carts.update.return_value.eq.return_value.eq.return_value.eq.return_value.execute
        changed.return_value.data = [{"id": cart_id}]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            response = self.client.patch(f"/cart/{cart_id}", json={
                "quantity": 3, "profile_id": "other",
            }, headers={"X-CSRF-Token": token})
            self.assertEqual(response.get_json(), {"success": True, "subtotal": 1500})
            item["product"]["sale_price"] = None
            response = self.client.patch(f"/cart/{cart_id}", data={
                "quantity": "2", "csrf_token": token,
            })
            self.assertEqual(response.get_json(), {"success": True, "subtotal": 21000})
        carts.select.return_value.eq.assert_called_with("id", cart_id)
        carts.select.return_value.eq.return_value.eq.assert_called_with("profile_id", "user-1")
        carts.update.assert_called_with({"quantity": 2})
        carts.update.return_value.eq.assert_called_with("id", cart_id)
        carts.update.return_value.eq.return_value.eq.assert_called_with("profile_id", "user-1")
        carts.update.return_value.eq.return_value.eq.return_value.eq.assert_called_with("quantity", 1)

    def test_cart_patch_rejects_invalid_unowned_and_out_of_stock(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        carts = user_client.table.return_value
        selected = carts.select.return_value.eq.return_value.eq.return_value.execute
        cart_id = "11111111-1111-1111-1111-111111111111"
        path, headers = f"/cart/{cart_id}", {"X-CSRF-Token": token}
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            for value in (0, -1, 1.5, True, None, "1.5"):
                self.assertEqual(self.client.patch(path, json={"quantity": value}, headers=headers).status_code, 400)
            self.assertEqual(self.client.patch(path, json=[], headers=headers).status_code, 400)
            selected.return_value.data = []
            self.assertEqual(self.client.patch(path, json={"quantity": 1}, headers=headers).status_code, 404)
            selected.return_value.data = [{
                "id": cart_id, "quantity": 1, "product": {"price": 100, "sale_price": None},
                "option": {"stock": 2, "additional_price": 0},
            }]
            response = self.client.patch(path, json={"quantity": 3}, headers=headers)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.get_json()["message"], "재고가 부족합니다(현재 2개)")
            self.assertEqual(response.get_json()["stock"], 2)
            selected.return_value.data[0]["option"]["stock"] = 100
            self.assertEqual(self.client.patch(path, json={"quantity": 100}, headers=headers).status_code, 400)
            selected.return_value.data[0]["product"] = None
            self.assertEqual(self.client.patch(path, json={"quantity": 1}, headers=headers).status_code, 409)
        carts.update.assert_not_called()

    def test_cart_patch_reports_concurrent_change_and_database_failure(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        carts = user_client.table.return_value
        carts.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{
            "id": "11111111-1111-1111-1111-111111111111", "quantity": 1,
            "product": {"price": 100, "sale_price": None},
            "option": {"stock": 3, "additional_price": 0},
        }]
        changed = carts.update.return_value.eq.return_value.eq.return_value.eq.return_value.execute
        changed.return_value.data = []
        path = "/cart/11111111-1111-1111-1111-111111111111"
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            response = self.client.patch(path, json={"quantity": 2}, headers={"X-CSRF-Token": token})
            self.assertEqual(response.status_code, 409)
            changed.side_effect = httpx.ConnectError("fake-access-token")
            with self.assertLogs(self.app.logger, level="ERROR") as logs:
                response = self.client.patch(path, json={"quantity": 2}, headers={"X-CSRF-Token": token})
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("fake-access-token", str(logs.output))

    def test_cart_delete_requires_login_and_csrf(self):
        path = "/cart/11111111-1111-1111-1111-111111111111"
        self.assertEqual(self.client.delete(path).location, "/auth/login?error=login_required")
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            self.assertEqual(self.client.delete(path).status_code, 400)
        user_client.table.assert_not_called()

    def test_cart_delete_filters_by_owner_and_reports_missing_item(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        query = user_client.table.return_value.delete.return_value
        execution = query.eq.return_value.eq.return_value.execute
        cart_id = "11111111-1111-1111-1111-111111111111"
        execution.return_value.data = [{"id": cart_id}]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            response = self.client.delete(f"/cart/{cart_id}", headers={"X-CSRF-Token": token})
            self.assertEqual(response.get_json(), {"success": True})
            execution.return_value.data = []
            response = self.client.delete(f"/cart/{cart_id}", headers={"X-CSRF-Token": token})
            self.assertEqual(response.status_code, 404)
            self.assertFalse(response.get_json()["success"])
            execution.side_effect = httpx.ConnectError("fake-access-token")
            with self.assertLogs(self.app.logger, level="ERROR") as logs:
                response = self.client.delete(f"/cart/{cart_id}", headers={"X-CSRF-Token": token})
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("fake-access-token", str(logs.output))
        user_client.table.assert_called_with("carts")
        query.eq.assert_called_with("id", cart_id)
        query.eq.return_value.eq.assert_called_with("profile_id", "user-1")

    def test_add_to_cart_uses_selected_option_and_user_identity(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        options = MagicMock()
        carts = MagicMock()
        user_client.table.side_effect = lambda name: {"product_options": options, "carts": carts}[name]
        options.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{
            "stock": 2, "product_id": "98a7f391-5080-4e96-96aa-aa9237207d7d",
        }]
        carts.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = []
        carts.upsert.return_value.execute.return_value.data = [{"id": "cart-1"}]
        product_id = "98a7f391-5080-4e96-96aa-aa9237207d7d"
        option_id = "11111111-1111-1111-1111-111111111111"
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            response = self.client.post(f"/cart/add/{product_id}", data={
                "csrf_token": token, "option_id": option_id,
            })
        self.assertEqual(response.location, "/")
        carts.upsert.assert_called_once_with({
            "profile_id": "user-1", "product_id": product_id,
            "option_id": option_id, "quantity": 1,
        }, on_conflict="profile_id,option_id", ignore_duplicates=True)

    def test_add_to_cart_checks_requested_and_existing_quantities_against_stock(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client, options, carts = MagicMock(), MagicMock(), MagicMock()
        user_client.table.side_effect = lambda name: {"product_options": options, "carts": carts}[name]
        options.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{
            "stock": 4, "product_id": "98a7f391-5080-4e96-96aa-aa9237207d7d",
        }]
        carts.upsert.return_value.execute.return_value.data = [{"id": "cart-1"}]
        cart_query = carts.select.return_value.eq.return_value.eq.return_value.execute
        cart_query.return_value.data = []
        product_id = "98a7f391-5080-4e96-96aa-aa9237207d7d"
        option_id = "11111111-1111-1111-1111-111111111111"
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            data = {"csrf_token": token, "option_id": option_id, "quantity": "3", "source": "detail"}
            response = self.client.post(f"/cart/add/{product_id}", data=data)
            self.assertEqual(response.location, f"/products/{product_id}")
            self.assertEqual(carts.upsert.call_args.args[0]["quantity"], 3)
            carts.upsert.reset_mock()
            self.client.post(f"/cart/add/{product_id}", data={**data, "quantity": "5"})
            carts.upsert.assert_not_called()
            cart_query.return_value.data = [{"id": "cart-1", "quantity": 2}]
            self.client.post(f"/cart/add/{product_id}", data=data)
            carts.update.assert_not_called()
            carts.upsert.assert_not_called()
            carts.update.return_value.eq.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{"id": "cart-1"}]
            self.client.post(f"/cart/add/{product_id}", data={**data, "quantity": "2"})
            carts.update.assert_called_once_with({"quantity": 4})
            for value in ("0", "11", "-1", "1.5"):
                self.assertEqual(self.client.post(
                    f"/cart/add/{product_id}", data={**data, "quantity": value}
                ).status_code, 400)

    def test_checkout_creates_pending_order_then_renders_toss_test_payment(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        order_id = "11111111-1111-4111-8111-111111111111"
        user_client.rpc.return_value.execute.return_value.data = [{"order_id": order_id, "order_number": "order-123"}]
        items = [{"name": "티셔츠", "quantity": 1, "subtotal": 29000, "stock": 2}]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client), \
             patch("routes.shop.get_cart_items", return_value=items), \
             patch("routes.shop.toss_order_details", return_value=("티셔츠", 32000)), \
             patch("routes.shop.finalize_toss_payment") as payment:
            response = self.client.post("/checkout", data={
                "csrf_token": token, "name": "홍길동",
                "phone": "010-1234-5678", "address": "서울시 마포구", "memo": "문 앞에 놓아 주세요",
            })
        self.assertEqual(response.status_code, 200)
        self.assertIn("결제수단을 선택해 주세요".encode(), response.data)
        self.assertIn('id="payment-method"'.encode(), response.data)
        self.assertIn('id="payment-agreement"'.encode(), response.data)
        self.assertIn(">결제하기</button>".encode(), response.data)
        self.assertIn(b"test_ck_client", response.data)
        self.assertNotIn(b"test_sk_secret", response.data)
        user_client.rpc.assert_called_once_with("create_pending_order", {
            "recipient": "홍길동", "phone": "010-1234-5678",
            "address": "서울시 마포구",
        })
        payment.assert_not_called()
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 0)

    def test_toss_success_callback_confirms_then_finalizes_owned_order(self):
        order_id = "11111111-1111-4111-8111-111111111111"
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        user_client.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{
            "id": order_id, "order_number": "order-123", "status": "pending",
            "payment_attempt_id": None, "toss_payment_key": None,
        }]
        payment = {
            "paymentKey": "payment-1", "orderId": "order-123",
            "totalAmount": 32000, "status": "DONE",
        }
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client), \
             patch("routes.shop.toss_order_details", return_value=("티셔츠", 32000)), \
             patch("routes.shop.confirm_toss_payment", return_value=payment) as confirm, \
             patch("routes.shop.finalize_toss_payment") as finalize:
            response = self.client.get(
                "/payment/success?paymentKey=payment-1&orderId=order-123&amount=32000"
            )
        self.assertEqual(response.location, f"/order/complete/{order_id}")
        confirm.assert_called_once_with("test_sk_secret", "payment-1", "order-123", 32000)
        self.assertEqual(
            finalize.call_args.args[1:],
            (order_id, "user-1", "payment-1", 32000, ""),
        )

    def test_toss_callback_rejects_tampered_amount_before_gateway_confirmation(self):
        order_id = "11111111-1111-4111-8111-111111111111"
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        user_client.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{
            "id": order_id, "order_number": "order-123", "status": "pending",
            "payment_attempt_id": None, "toss_payment_key": None,
        }]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client), \
             patch("routes.shop.toss_order_details", return_value=("티셔츠", 32000)), \
             patch("routes.shop.confirm_toss_payment") as confirm:
            response = self.client.get(
                "/payment/success?paymentKey=payment-1&orderId=order-123&amount=1"
            )
        self.assertEqual(response.location, "/payment/retry/order-123")
        confirm.assert_not_called()

    def test_toss_order_amount_uses_order_snapshot_and_shipping_threshold(self):
        order_query = MagicMock()
        item_query = MagicMock()
        order_query.select.return_value.eq.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{
            "id": "order-1", "order_number": "number-1", "status": "pending",
            "payment_attempt_id": None,
        }]
        item_query.select.return_value.eq.return_value.order.return_value.execute.return_value.data = [
            {"product_name": "티셔츠", "quantity": 1, "price": "49000"},
            {"product_name": "가방", "quantity": 1, "price": "0"},
        ]
        client = MagicMock()
        client.table.side_effect = lambda name: {
            "orders": order_query, "order_items": item_query,
        }[name]
        self.assertEqual(
            toss_order_details(client, "order-1", "number-1", "user-1"),
            ("티셔츠 외 1개", 52000),
        )
        item_query.select.return_value.eq.return_value.order.return_value.execute.return_value.data[0]["price"] = "50000"
        self.assertEqual(
            toss_order_details(client, "order-1", "number-1", "user-1"),
            ("티셔츠 외 1개", 50000),
        )

    def test_checkout_form_and_validation(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        user_client.table.return_value.select.return_value.execute.return_value.data = []
        items = [{
            "name": "티셔츠", "color": "블랙", "size": "M", "price": 20000,
            "quantity": 2, "subtotal": 40000, "stock": 3,
        }]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client), \
             patch("routes.shop.get_cart_items", return_value=items):
            page = self.client.get("/order/checkout").get_data(as_text=True)
            for text in ("블랙 / M", "40,000원", "3,000원", "43,000원", "배송 메모", "결제하기"):
                self.assertIn(text, page)
            self.assertIn('pattern="010-[0-9]{4}-[0-9]{4}"', page)
            self.assertIn('minlength="5"', page)
            data = {
                "csrf_token": token, "name": "홍길동", "phone": "010-1234-5678",
                "address": "서울시 마포구", "memo": "메모",
            }
            for overrides in (
                {"name": " "}, {"phone": "01012345678"}, {"phone": "011-1234-5678"},
                {"phone": "010-1234-56789"}, {"address": " 1234 "}, {"memo": "a" * 501},
            ):
                response = self.client.post("/order/checkout", data={**data, **overrides})
                self.assertEqual(response.status_code, 400)
                self.assertIn("메모", response.get_data(as_text=True))
            user_client.rpc.assert_not_called()

    def test_checkout_blocks_payment_without_separate_test_database(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        user_client.table.return_value.select.return_value.execute.return_value.data = []
        items = [{
            "name": "티셔츠", "color": "블랙", "size": "M", "price": 20000,
            "quantity": 1, "subtotal": 20000, "stock": 3,
        }]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client), \
             patch("routes.shop.get_cart_items", return_value=items):
            for test_url, production_url in (
                ("", "https://production.supabase.co"),
                ("https://example.supabase.co", "https://example.supabase.co"),
                ("https://other.supabase.co", "https://production.supabase.co"),
                ("https://example.supabase.co", ""),
            ):
                self.app.config["CHECKOUT_TEST_SUPABASE_URL"] = test_url
                self.app.config["CHECKOUT_PRODUCTION_SUPABASE_URL"] = production_url
                page = self.client.get("/order/checkout").get_data(as_text=True)
                self.assertRegex(page, r'id="checkout-submit"[^>]*disabled')
                response = self.client.post("/order/checkout", data={
                    "csrf_token": token, "name": "홍길동",
                    "phone": "010-1234-5678", "address": "서울시 마포구",
                })
                self.assertEqual(response.status_code, 403)
            self.app.config["CHECKOUT_TEST_SUPABASE_URL"] = "https://example.supabase.co"
            self.app.config["CHECKOUT_PRODUCTION_SUPABASE_URL"] = "https://production.supabase.co"
            self.app.config["CHECKOUT_TEST_SECRET_KEY"] = ""
            self.assertEqual(self.client.post("/order/checkout", data={
                "csrf_token": token, "name": "홍길동",
                "phone": "010-1234-5678", "address": "서울시 마포구",
            }).status_code, 403)
            user_client.rpc.assert_not_called()

    def test_demo_checkout_requires_enabled_flag_and_widget_test_keys(self):
        from routes.shop import demo_payment_ready

        with self.app.app_context():
            self.app.config.update(
                SUPABASE_URL="https://production.supabase.co",
                TOSS_CLIENT_KEY="test_gck_client",
                TOSS_SECRET_KEY="test_gsk_secret",
            )
            self.assertFalse(demo_payment_ready())
            self.app.config["TOSS_DEMO_CHECKOUT_ENABLED"] = "true"
            self.assertTrue(demo_payment_ready())
            for key, value in (
                ("TOSS_CLIENT_KEY", "live_gck_client"),
                ("TOSS_SECRET_KEY", "live_gsk_secret"),
                ("CHECKOUT_PRODUCTION_SUPABASE_URL", "https://example.supabase.co"),
                ("SUPABASE_URL", "https://other.supabase.co"),
            ):
                original = self.app.config[key]
                self.app.config[key] = value
                self.assertFalse(demo_payment_ready())
                self.app.config[key] = original

    def test_demo_checkout_confirms_payment_without_creating_an_order(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        self.app.config.update(
            SUPABASE_URL="https://production.supabase.co",
            TOSS_DEMO_CHECKOUT_ENABLED="true",
            TOSS_CLIENT_KEY="test_gck_client",
            TOSS_SECRET_KEY="test_gsk_secret",
        )
        user_client = MagicMock()
        items = [{
            "name": "티셔츠", "color": "블랙", "size": "M", "price": 20000,
            "quantity": 1, "subtotal": 20000, "stock": 3,
        }]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client), \
             patch("routes.shop.get_cart_items", return_value=items), \
             patch("routes.shop.create_pending_order") as create_order, \
             patch("routes.shop.finalize_toss_payment") as finalize:
            page = self.client.get("/checkout")
            self.assertIn("실제 주문이나 청구가 발생하지 않으며".encode(), page.data)
            self.assertNotRegex(page.get_data(as_text=True), r'id="checkout-submit"[^>]*disabled')
            response = self.client.post("/checkout", data={
                "csrf_token": token, "name": "테스트", "phone": "010-1234-5678",
                "address": "테스트 주소입니다",
            })
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'id="payment-method"', response.data)
            self.assertIn("실제 주문이 생성되지 않으며".encode(), response.data)
            with self.client.session_transaction() as store_session:
                order_id = store_session["toss_demo_order"]["order_id"]
            payment = {
                "paymentKey": "payment-1", "orderId": order_id,
                "totalAmount": 23000, "status": "DONE",
            }
            with patch("routes.shop.confirm_toss_payment", return_value=payment) as confirm:
                url = f"/payment/demo/success?paymentKey=payment-1&orderId={order_id}&amount=23000"
                result = self.client.get(url)
                self.assertEqual(result.status_code, 200)
                self.assertIn("테스트 결제가 완료됐어요".encode(), result.data)
                self.assertIn("실제 청구나 주문은 발생하지 않았습니다".encode(), result.data)
                self.assertEqual(self.client.get(url).status_code, 200)
                confirm.assert_called_once_with("test_gsk_secret", "payment-1", order_id, 23000)
            create_order.assert_not_called()
            finalize.assert_not_called()
            user_client.rpc.assert_not_called()
            user_client.table.return_value.update.assert_not_called()
            user_client.table.return_value.delete.assert_not_called()

    def test_demo_callback_rejects_tampered_amount_and_unverified_result(self):
        from routes.payment import TossPaymentProblem

        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
            store_session["toss_demo_order"] = {
                "order_id": "demo-order-1", "user_id": "user-1",
                "amount": 23000, "status": "ready",
            }
        self.app.config.update(
            SUPABASE_URL="https://production.supabase.co",
            TOSS_DEMO_CHECKOUT_ENABLED="true",
            TOSS_CLIENT_KEY="test_gck_client",
            TOSS_SECRET_KEY="test_gsk_secret",
        )
        with patch("routes.auth.user_supabase_client", return_value=MagicMock()), \
             patch("routes.shop.user_supabase_client", return_value=MagicMock()), \
             patch("routes.shop.confirm_toss_payment") as confirm:
            url = "/payment/demo/success?paymentKey=payment-1&orderId=demo-order-1&amount="
            self.assertEqual(self.client.get(url + "1").status_code, 400)
            confirm.assert_not_called()
            confirm.side_effect = TossPaymentProblem("확인할 수 없습니다.", 503, True)
            self.assertEqual(self.client.get(url + "23000").location, "/cart")
            self.assertEqual(self.client.get(url + "23000").status_code, 409)

    def test_toss_test_checkout_rejects_live_keys(self):
        from routes.shop import test_payment_ready

        with self.app.app_context():
            self.app.config.update(
                TOSS_CLIENT_KEY="live_ck_client",
                TOSS_SECRET_KEY="live_sk_secret",
            )
            self.assertFalse(test_payment_ready())

    def test_unpaid_checkout_requires_explicit_flag_matching_url_and_secret(self):
        from routes.shop import unpaid_checkout_ready

        with self.app.app_context():
            self.app.config.update(
                SUPABASE_URL="https://production.supabase.co",
                CHECKOUT_PRODUCTION_SUPABASE_URL="https://production.supabase.co",
                CHECKOUT_UNPAID_ENABLED="true",
                CHECKOUT_UNPAID_SECRET_KEY="unpaid-test-key",
            )
            self.assertTrue(unpaid_checkout_ready())
            for key, value in (
                ("CHECKOUT_UNPAID_ENABLED", ""),
                ("CHECKOUT_UNPAID_SECRET_KEY", ""),
                ("CHECKOUT_PRODUCTION_SUPABASE_URL", "https://other.supabase.co"),
                ("CHECKOUT_TEST_SUPABASE_URL", "https://production.supabase.co"),
            ):
                original = self.app.config[key]
                self.app.config[key] = value
                self.assertFalse(unpaid_checkout_ready())
                self.app.config[key] = original

    def test_checkout_explains_configuration_without_exposing_values(self):
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        self.app.config.update(
            SUPABASE_URL="https://production.supabase.co",
            CHECKOUT_PRODUCTION_SUPABASE_URL="",
            CHECKOUT_UNPAID_ENABLED="",
            CHECKOUT_UNPAID_SECRET_KEY="",
        )
        user_client = MagicMock()
        user_client.table.return_value.select.return_value.execute.return_value.data = []
        items = [{"name": "티셔츠", "color": "블랙", "size": "M", "price": 20000,
                  "quantity": 1, "subtotal": 20000, "stock": 3}]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client), \
             patch("routes.shop.get_cart_items", return_value=items):
            page = self.client.get("/order/checkout").get_data(as_text=True)
            for message in ("운영 주문 DB 주소가 설정되지 않았습니다.",
                            "앱의 DB 주소가 테스트 주문 DB와 다릅니다."):
                self.assertIn(message, page)
            self.app.config.update(
                CHECKOUT_PRODUCTION_SUPABASE_URL=" https://production.supabase.co/ ",
                CHECKOUT_UNPAID_SECRET_KEY="secret-not-for-page",
            )
            page = self.client.get("/order/checkout").get_data(as_text=True)
            self.assertIn("앱의 DB 주소가 테스트 주문 DB와 다릅니다.", page)
            self.assertNotIn("운영 주문 DB 주소가 설정되지 않았습니다.", page)
            self.assertNotIn("운영 주문 서버 키가 설정되지 않았습니다.", page)
            self.assertNotIn("secret-not-for-page", page)

    def test_checkout_never_marks_unpaid_production_order_as_paid(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        self.app.config.update(
            SUPABASE_URL="https://production.supabase.co",
            CHECKOUT_UNPAID_ENABLED="true",
            CHECKOUT_UNPAID_SECRET_KEY="unpaid-test-key",
        )
        user_client = MagicMock()
        user_client.table.return_value.select.return_value.execute.return_value.data = []
        items = [{"name": "티셔츠", "color": "블랙", "size": "M", "price": 20000,
                  "quantity": 1, "subtotal": 20000, "stock": 3}]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client), \
             patch("routes.shop.get_cart_items", return_value=items), \
             patch("routes.shop.finalize_toss_payment") as payment:
            page = self.client.get("/order/checkout").get_data(as_text=True)
            self.assertIn('id="checkout-submit" class="btn btn-dark w-100" type="submit" disabled', page)
            self.assertIn("앱의 DB 주소가 테스트 주문 DB와 다릅니다.", page)
            response = self.client.post("/order/checkout", data={
                "csrf_token": token, "name": "홍길동",
                "phone": "010-1234-5678", "address": "서울시 마포구",
            })
        self.assertEqual(response.status_code, 403)
        payment.assert_not_called()
        user_client.rpc.assert_not_called()

    def test_uncertain_checkout_does_not_send_user_to_placeholder_orders(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        user_client.rpc.return_value.execute.side_effect = httpx.ConnectError("offline")
        items = [{"name": "티셔츠", "quantity": 1, "subtotal": 29000, "stock": 2}]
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
        self.assertIn("중복 생성 방지".encode(), cart.data)

    def test_existing_pending_order_payment_uses_toss_ui_not_simulated_payment(self):
        token = self.csrf_token()
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        order_id = "11111111-1111-4111-8111-111111111111"
        user_client.rpc.return_value.execute.return_value.data = [{"order_id": order_id, "order_number": "order-123"}]
        user_client.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{
            "id": order_id, "order_number": "order-123", "status": "pending",
            "payment_attempt_id": None,
        }]
        items = [{"name": "티셔츠", "quantity": 1, "subtotal": 29000, "stock": 2}]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client), \
             patch("routes.shop.get_cart_items", return_value=items), \
             patch("routes.shop.toss_order_details", return_value=("티셔츠", 32000)), \
             patch("routes.shop.finalize_toss_payment") as simulated_payment:
            response = self.client.post("/order/checkout", data={
                "csrf_token": token, "name": "홍길동",
                "phone": "010-1234-5678", "address": "서울시 마포구",
            })
            self.assertEqual(response.status_code, 200)
            self.assertIn("id=\"payment-method\"".encode(), response.data)
            response = self.client.post(f"/order/{order_id}/pay", data={"csrf_token": token})
            self.assertEqual(response.status_code, 200)
            self.assertIn("id=\"payment-method\"".encode(), response.data)
            simulated_payment.assert_not_called()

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
        query.eq.return_value.limit.assert_called_once_with(1)
        user_client.reset_mock()
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            response = self.client.get("/order/complete/11111111-1111-4111-8111-111111111111")
        self.assertEqual(response.status_code, 404)
        query = user_client.table.return_value.select.return_value.eq.return_value
        query.eq.assert_called_once_with("profile_id", "user-1")
        query.eq.return_value.limit.assert_called_once_with(1)

    def test_completed_order_shows_snapshot_delivery_and_navigation(self):
        order_id = "11111111-1111-4111-8111-111111111111"
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        orders = user_client.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute
        orders.return_value.data = [{
            "order_number": "ORDER-123", "recipient_name": "홍길동", "recipient_phone": "010-1234-5678",
            "shipping_address": "서울시 마포구", "total_amount": 43000, "shipping_fee": 3000,
            "created_at": "2026-12-29", "status": "paid", "items": [
                {"product_name": "티셔츠", "color": "블랙", "size": "M", "quantity": 2, "price": 20000},
                {"product_name": "사은품", "color": "화이트", "size": "S", "quantity": 1, "price": 0},
            ],
        }]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            for path in (f"/order/complete/{order_id}", "/order/ORDER-123"):
                page = self.client.get(path)
                self.assertEqual(page.status_code, 200)
                html = page.get_data(as_text=True)
                for text in ("ORDER-123", "홍길동", "010-1234-5678", "서울시 마포구", "티셔츠",
                             "블랙 / M", "40,000원", "사은품", "0원", "3,000원", "43,000원"):
                    self.assertIn(text, html)
                self.assertIn('href="/mypage">마이페이지로</a>', html)
                self.assertIn('href="/">쇼핑 계속하기</a>', html)
                self.assertIn("실제 결제는 이루어지지 않았습니다", html)
            orders.return_value.data[0]["status"] = "unpaid"
            html = self.client.get(f"/order/complete/{order_id}").get_data(as_text=True)
            self.assertIn("주문이 접수됐어요", html)
            self.assertIn("실제 결제는 이루어지지 않았습니다", html)

    def test_order_status_badges_and_paid_notice(self):
        order_id = "11111111-1111-4111-8111-111111111111"
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        result = user_client.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute
        order = {
            "order_number": "ORDER-123", "recipient_name": "홍길동",
            "recipient_phone": "010-1234-5678", "shipping_address": "서울시 마포구",
            "total_amount": 43000, "shipping_fee": 3000, "created_at": "2026-12-29",
            "status": "paid", "payment_attempt_id": None,
            "items": [{"product_name": "티셔츠", "color": "블랙", "size": "M", "quantity": 2, "price": 20000}],
        }
        result.return_value.data = [order]
        statuses = {
            "pending": ("결제대기", "secondary"), "paid": ("결제완료", "primary"),
            "preparing": ("상품준비중", "primary"), "shipped": ("배송중", "info"),
            "delivered": ("배송완료", "success"), "refund_requested": ("환불신청됨", "warning"),
            "refunded": ("환불완료", "warning"), "cancelled": ("주문취소", "secondary"),
            "unpaid": ("미결제", "secondary"),
        }
        notice = "상품 준비가 시작되면 마이페이지에서 배송 상태를 확인하실 수 있습니다"
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client):
            for status, (label, color) in statuses.items():
                with self.subTest(status=status):
                    order["status"] = status
                    response = self.client.get(f"/order/complete/{order_id}")
                    self.assertEqual(response.status_code, 200)
                    html = response.get_data(as_text=True)
                    self.assertIn(f'<span class="badge text-bg-{color}">{label}</span>', html)
                    self.assertEqual(notice in html, status == "paid")
                    if status == "pending":
                        self.assertNotIn("주문이 완료됐어요", html)
                        self.assertIn("주문 금액을 확인 중입니다.", html)
            order["status"] = "pending"
            order["payment_attempt_id"] = "in-progress"
            html = self.client.get(f"/order/complete/{order_id}").get_data(as_text=True)
            self.assertIn("다시 시도하지 말고 관리자에게 문의해 주세요", html)
            order["status"] = "unknown"
            with self.assertLogs(self.app.logger, level="ERROR"):
                self.assertEqual(self.client.get(f"/order/complete/{order_id}").status_code, 503)

    def test_completed_order_requires_login_and_reports_missing_items(self):
        order_id = "11111111-1111-4111-8111-111111111111"
        self.assertIn("/auth/login", self.client.get(f"/order/complete/{order_id}").location)
        with self.client.session_transaction() as store_session:
            store_session["user_id"] = "user-1"
            store_session["auth_session_id"] = "valid-session"
        user_client = MagicMock()
        result = user_client.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute
        result.return_value.data = [{"items": []}]
        with patch("routes.auth.user_supabase_client", return_value=user_client), \
             patch("routes.shop.user_supabase_client", return_value=user_client), \
             self.assertLogs(self.app.logger, level="ERROR"):
            self.assertEqual(self.client.get(f"/order/complete/{order_id}").status_code, 503)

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
