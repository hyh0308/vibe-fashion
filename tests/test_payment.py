import copy
import unittest
from unittest.mock import MagicMock, patch

import httpx
from flask import Flask

from routes.payment import (
    PaymentProblem,
    TossPaymentProblem,
    cancel_toss_payment,
    confirm_toss_payment,
    finalize_toss_payment,
    process_test_payment,
)


class FakeQuery:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.operation = "select"
        self.values = {}
        self.filters = []

    def select(self, _columns):
        return self

    def update(self, values):
        self.operation = "update"
        self.values = values
        return self

    def delete(self):
        self.operation = "delete"
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def is_(self, key, value):
        self.filters.append((key, None if value == "null" else value))
        return self

    def order(self, _key):
        return self

    def execute(self):
        rows = [
            row for row in self.client.data[self.table]
            if all(str(row.get(key)) == str(value) for key, value in self.filters)
        ]
        if self.operation == "select":
            result = copy.deepcopy(rows)
            if self.table == "order_items":
                for row in result:
                    row["product"] = copy.deepcopy(self.client.data["products"][0])
                    row["option"] = copy.deepcopy(self.client.data["product_options"][0])
            return MagicMock(data=result)

        if self.table == "orders" and "payment_attempt_id" in self.values:
            action = "claim"
        elif self.table == "orders" and self.values.get("status") in ("paid", "unpaid"):
            action = "paid"
        elif self.table == "orders":
            action = "amount"
        elif self.table == "product_options":
            action = "stock"
        else:
            action = "delete"
        self.client.actions.append(action)
        if self.client.empty_at == action:
            return MagicMock(data=[])
        if self.client.fail_at == action and not self.client.fail_after_write:
            raise httpx.ConnectError("test-secret")
        for row in rows:
            if self.operation == "update":
                row.update(self.values)
            else:
                self.client.data[self.table].remove(row)
        if action == "stock" and self.client.change_price_after_stock:
            self.client.data["products"][0]["sale_price"] = 100
        if self.client.fail_at == action and self.client.fail_after_write:
            raise httpx.ConnectError("test-secret")
        return MagicMock(data=copy.deepcopy(rows))


class FakeClient:
    def __init__(self):
        self.data = {
            "orders": [{
                "id": "order-1", "profile_id": "user-1", "status": "pending",
                "payment_attempt_id": None, "total_amount": 0, "shipping_fee": 0,
                "recipient_name": "홍길동", "recipient_phone": "010-1234-5678",
                "shipping_address": "서울시 마포구",
            }],
            "order_items": [{
                "id": "item-1", "order_id": "order-1", "product_id": "product-1",
                "option_id": "option-1", "product_name": "상품", "color": "블랙",
                "size": "M", "quantity": 3, "price": 500,
            }],
            "products": [{
                "id": "product-1", "name": "상품", "is_active": True,
                "price": 10000, "sale_price": 0,
            }],
            "product_options": [{
                "id": "option-1", "product_id": "product-1", "color": "블랙",
                "size": "M", "stock": 5, "additional_price": 500,
            }],
            "carts": [
                {"id": "cart-1", "profile_id": "user-1", "product_id": "product-1",
                 "option_id": "option-1", "quantity": 3},
                {"id": "cart-2", "profile_id": "user-1", "product_id": "other",
                 "option_id": "other", "quantity": 1},
            ],
        }
        self.actions = []
        self.fail_at = None
        self.empty_at = None
        self.fail_after_write = False
        self.change_price_after_stock = False

    def table(self, name):
        return FakeQuery(self, name)


class TestPayment(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.client = FakeClient()
        self.factory = MagicMock(return_value=self.client)

    def pay(self, user_id="user-1"):
        process_test_payment(self.client, self.factory, "order-1", user_id, "문 앞")

    def test_toss_confirmation_uses_server_credentials_and_checks_api_result(self):
        response = MagicMock(status_code=200)
        response.json.return_value = {
            "paymentKey": "payment-1", "orderId": "order-1",
            "totalAmount": 4500, "status": "DONE",
        }
        with patch("routes.payment.httpx.post", return_value=response) as post:
            result = confirm_toss_payment("test_secret", "payment-1", "order-1", 4500)
        self.assertEqual(result["status"], "DONE")
        self.assertEqual(
            post.call_args.kwargs["json"],
            {"paymentKey": "payment-1", "orderId": "order-1", "amount": 4500},
        )
        self.assertTrue(post.call_args.kwargs["headers"]["Authorization"].startswith("Basic "))

    def test_toss_confirmation_marks_transport_failure_as_uncertain(self):
        with patch("routes.payment.httpx.post", side_effect=httpx.ConnectError("private")):
            with self.assertLogs(self.app.logger, level="ERROR"):
                with self.assertRaises(TossPaymentProblem) as failure:
                    confirm_toss_payment("test_secret", "payment-1", "order-1", 4500)
        self.assertTrue(failure.exception.uncertain)
        self.assertNotIn("private", failure.exception.message)

    def test_toss_cancellation_reports_non_success(self):
        with patch("routes.payment.httpx.post", return_value=MagicMock(status_code=400)):
            with self.assertLogs(self.app.logger, level="ERROR"):
                with self.assertRaises(PaymentProblem):
                    cancel_toss_payment("test_secret", "payment-1", "order error")

    def test_toss_finalization_uses_atomic_order_rpc_and_checks_result(self):
        service = MagicMock()
        service.rpc.return_value.execute.return_value.data = [{
            "order_id": "order-1", "order_status": "paid",
        }]
        finalize_toss_payment(
            service, "order-1", "user-1", "payment-1", 4500, "문 앞",
        )
        service.rpc.assert_called_once_with("finalize_toss_payment", {
            "p_order_id": "order-1",
            "p_profile_id": "user-1",
            "p_payment_key": "payment-1",
            "p_amount": 4500,
            "p_shipping_memo": "문 앞",
        })

    def test_toss_finalization_rejects_unknown_or_invalid_rpc_result(self):
        service = MagicMock()
        service.rpc.return_value.execute.return_value.data = []
        with self.assertLogs(self.app.logger, level="ERROR"):
            with self.assertRaises(PaymentProblem):
                finalize_toss_payment(service, "order-1", "user-1", "payment-1", 4500, "")

    def test_toss_finalization_reports_rpc_transport_failure(self):
        service = MagicMock()
        service.rpc.return_value.execute.side_effect = httpx.ConnectError("private")
        with self.assertLogs(self.app.logger, level="ERROR") as logs:
            with self.assertRaises(PaymentProblem) as failure:
                finalize_toss_payment(service, "order-1", "user-1", "payment-1", 4500, "")
        self.assertNotIn("private", failure.exception.message)
        self.assertNotIn("private", str(logs.output))

    def test_success_updates_in_order_and_leaves_other_cart(self):
        self.pay()
        self.assertEqual(self.client.actions, ["claim", "stock", "amount", "delete", "paid"])
        order = self.client.data["orders"][0]
        self.assertEqual(order["status"], "paid")
        self.assertTrue(order["paid_at"])
        self.assertEqual(order["total_amount"], "4500")
        self.assertEqual(order["shipping_fee"], "3000")
        self.assertEqual(order["shipping_memo"], "문 앞")
        self.assertEqual(self.client.data["product_options"][0]["stock"], 2)
        self.assertEqual([cart["id"] for cart in self.client.data["carts"]], ["cart-2"])

    def test_production_simulation_records_paid_without_payment_timestamp(self):
        process_test_payment(self.client, self.factory, "order-1", "user-1", "", unpaid_order=True)
        order = self.client.data["orders"][0]
        self.assertEqual(order["status"], "paid")
        self.assertNotIn("paid_at", order)
        self.assertEqual(self.client.actions, ["claim", "stock", "amount", "delete", "paid"])

    def test_foreign_order_and_price_change_never_use_privileged_client(self):
        with self.assertRaises(PaymentProblem):
            self.pay("other-user")
        self.client.data["products"][0]["sale_price"] = 200
        with self.assertRaises(PaymentProblem):
            self.pay()
        self.factory.assert_not_called()
        self.assertEqual(self.client.actions, [])

    def test_invalid_delivery_or_insufficient_stock_does_not_use_privileged_client(self):
        self.client.data["orders"][0]["recipient_phone"] = "invalid"
        with self.assertRaises(PaymentProblem):
            self.pay()
        self.client.data["orders"][0]["recipient_phone"] = "010-1234-5678"
        self.client.data["product_options"][0]["stock"] = 2
        with self.assertRaises(PaymentProblem):
            self.pay()
        self.factory.assert_not_called()

    def test_free_shipping_threshold(self):
        self.client.data["order_items"][0]["quantity"] = 1
        self.client.data["carts"][0]["quantity"] = 1
        self.client.data["products"][0]["sale_price"] = 49500
        self.client.data["order_items"][0]["price"] = 50000
        self.pay()
        order = self.client.data["orders"][0]
        self.assertEqual(order["shipping_fee"], "0")
        self.assertEqual(order["total_amount"], "50000")

    def test_empty_write_results_stop_all_following_operations(self):
        stages = ["claim", "stock", "amount", "delete", "paid"]
        for index, stage in enumerate(stages):
            with self.subTest(stage=stage):
                self.client = FakeClient()
                self.factory = MagicMock(return_value=self.client)
                self.client.empty_at = stage
                with self.assertLogs(self.app.logger, level="ERROR"):
                    with self.assertRaises(PaymentProblem):
                        self.pay()
                self.assertEqual(self.client.actions, stages[:index + 1])

    def test_partial_failures_lock_order_and_prevent_retry(self):
        for stage in ("stock", "amount", "delete", "paid"):
            with self.subTest(stage=stage):
                self.client = FakeClient()
                self.factory = MagicMock(return_value=self.client)
                self.client.fail_at = stage
                with self.assertLogs(self.app.logger, level="ERROR") as logs:
                    with self.assertRaises(PaymentProblem) as failure:
                        self.pay()
                self.assertIn("다시 시도하지 말고", failure.exception.message)
                self.assertNotIn("test-secret", str(logs.output))
                self.assertIsNotNone(self.client.data["orders"][0]["payment_attempt_id"])
                self.assertEqual(self.client.data["orders"][0]["status"], "pending")
                previous_actions = list(self.client.actions)
                with self.assertRaises(PaymentProblem):
                    self.pay()
                self.assertEqual(self.client.actions, previous_actions)

    def test_uncertain_paid_response_is_not_reported_as_success(self):
        self.client.fail_at = "paid"
        self.client.fail_after_write = True
        with self.assertLogs(self.app.logger, level="ERROR"):
            with self.assertRaises(PaymentProblem):
                self.pay()
        self.assertEqual(self.client.data["orders"][0]["status"], "paid")

    def test_price_change_after_stock_deduction_keeps_order_locked(self):
        self.client.change_price_after_stock = True
        with self.assertLogs(self.app.logger, level="ERROR"):
            with self.assertRaises(PaymentProblem):
                self.pay()
        self.assertEqual(self.client.actions, ["claim", "stock"])
        self.assertEqual(self.client.data["orders"][0]["status"], "pending")
        self.assertEqual(self.client.data["product_options"][0]["stock"], 2)


if __name__ == "__main__":
    unittest.main()
