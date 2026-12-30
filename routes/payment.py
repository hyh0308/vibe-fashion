from collections.abc import Mapping
import base64
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re
from uuid import uuid4
from urllib.parse import quote

import httpx
from flask import current_app
from postgrest.exceptions import APIError


class PaymentProblem(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.message = message
        self.status = status


class TossPaymentProblem(PaymentProblem):
    def __init__(self, message, status=502, uncertain=False):
        super().__init__(message, status)
        self.uncertain = uncertain


def _toss_headers(secret_key):
    token = base64.b64encode(f"{secret_key}:".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}", "Content-Type": "application/json"}


def confirm_toss_payment(secret_key, payment_key, order_id, amount):
    headers = _toss_headers(secret_key)
    payload = {"paymentKey": payment_key, "orderId": order_id, "amount": amount}
    try:
        response = httpx.post(
            "https://api.tosspayments.com/v1/payments/confirm",
            headers=headers, json=payload, timeout=10,
        )
    except httpx.HTTPError:
        current_app.logger.error("토스페이먼츠 승인 결과를 확인하지 못했습니다.")
        raise TossPaymentProblem("결제 승인 결과를 확인하지 못했습니다. 다시 결제하지 말고 주문 상태를 확인해 주세요.", 503, True)

    if response.status_code >= 500:
        try:
            response = httpx.get(
                f"https://api.tosspayments.com/v1/payments/{quote(payment_key, safe='')}",
                headers=headers, timeout=10,
            )
        except httpx.HTTPError:
            current_app.logger.error("토스페이먼츠 승인 결과를 확인하지 못했습니다.")
            raise TossPaymentProblem("결제 승인 결과를 확인하지 못했습니다. 다시 결제하지 말고 주문 상태를 확인해 주세요.", 503, True)

    if response.status_code != 200:
        if response.status_code >= 500:
            current_app.logger.error("토스페이먼츠 승인 결과를 확인하지 못했습니다.")
            raise TossPaymentProblem("결제 승인 결과를 확인하지 못했습니다. 다시 결제하지 말고 주문 상태를 확인해 주세요.", 503, True)
        current_app.logger.warning("토스페이먼츠 결제 승인이 거절되었습니다.")
        raise TossPaymentProblem("결제를 승인하지 못했습니다. 결제 정보를 확인한 뒤 다시 시도해 주세요.", 409)
    try:
        result = response.json()
    except ValueError:
        current_app.logger.error("토스페이먼츠 승인 응답을 확인하지 못했습니다.")
        raise TossPaymentProblem("결제 승인 결과를 확인하지 못했습니다. 다시 결제하지 말고 주문 상태를 확인해 주세요.", 503, True)
    if not isinstance(result, Mapping):
        current_app.logger.error("토스페이먼츠 승인 응답이 유효하지 않습니다.")
        raise TossPaymentProblem("결제 승인 결과를 확인하지 못했습니다. 다시 결제하지 말고 주문 상태를 확인해 주세요.", 503, True)
    return result


def cancel_toss_payment(secret_key, payment_key, reason):
    try:
        response = httpx.post(
            f"https://api.tosspayments.com/v1/payments/{quote(payment_key, safe='')}/cancel",
            headers=_toss_headers(secret_key), json={"cancelReason": reason}, timeout=10,
        )
    except httpx.HTTPError:
        current_app.logger.error("토스페이먼츠 결제 취소 결과를 확인하지 못했습니다.")
        raise PaymentProblem("결제 취소 결과를 확인하지 못했습니다.", 503)
    if response.status_code != 200:
        current_app.logger.error("토스페이먼츠 결제를 취소하지 못했습니다.")
        raise PaymentProblem("결제 취소 결과를 확인하지 못했습니다.", 503)


def finalize_toss_payment(service, order_id, profile_id, payment_key, amount, memo):
    try:
        result = service.rpc("finalize_toss_payment", {
            "p_order_id": order_id,
            "p_profile_id": profile_id,
            "p_payment_key": payment_key,
            "p_amount": amount,
            "p_shipping_memo": memo or None,
        }).execute().data
    except (APIError, httpx.HTTPError):
        current_app.logger.error("결제 승인 후 주문 처리를 확인하지 못했습니다.")
        raise PaymentProblem("주문 처리 결과를 확인하지 못했습니다.", 503)
    if (
        not isinstance(result, list) or len(result) != 1
        or not isinstance(result[0], Mapping)
        or result[0].get("order_id") != order_id
        or result[0].get("order_status") != "paid"
    ):
        current_app.logger.error("결제 승인 후 주문 처리 결과가 유효하지 않습니다.")
        raise PaymentProblem("주문 처리 결과를 확인하지 못했습니다.", 503)


def _price(value):
    try:
        price = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise PaymentProblem("상품 가격을 확인할 수 없습니다.")
    if not price.is_finite() or price < 0:
        raise PaymentProblem("상품 가격을 확인할 수 없습니다.")
    return price


def _snapshot(client, order_id, user_id, expected_attempt):
    orders = client.table("orders").select(
        "id,profile_id,status,payment_attempt_id,total_amount,shipping_fee,"
        "recipient_name,recipient_phone,shipping_address"
    ).eq("id", order_id).eq("profile_id", user_id).eq("status", "pending").execute().data
    if not orders:
        raise PaymentProblem("본인의 결제 대기 주문을 찾을 수 없습니다.", 404)
    order = orders[0]
    if order["payment_attempt_id"] != expected_attempt:
        raise PaymentProblem("이미 처리 중인 주문입니다. 관리자에게 문의해 주세요.")
    if _price(order["total_amount"]) != 0 or _price(order["shipping_fee"]) != 0:
        raise PaymentProblem("주문 금액을 확인할 수 없습니다. 관리자에게 문의해 주세요.")
    name, phone, address = order["recipient_name"], order["recipient_phone"], order["shipping_address"]
    if (
        not isinstance(name, str) or not 1 <= len(name.strip()) <= 200
        or not isinstance(phone, str) or not re.fullmatch(r"010-[0-9]{4}-[0-9]{4}", phone)
        or not isinstance(address, str) or not 5 <= len(address.strip()) <= 2000
    ):
        raise PaymentProblem("주문 배송 정보를 확인할 수 없습니다. 관리자에게 문의해 주세요.")

    items = client.table("order_items").select(
        "id,product_id,option_id,product_name,color,size,quantity,price,"
        "product:products!order_items_product_id_fkey(id,name,is_active,price,sale_price),"
        "option:product_options!order_items_option_id_fkey(id,product_id,color,size,stock,additional_price)"
    ).eq("order_id", order_id).order("id").execute().data
    carts = client.table("carts").select(
        "id,product_id,option_id,quantity"
    ).eq("profile_id", user_id).execute().data
    if not items or len(items) > 100:
        raise PaymentProblem("주문 상품을 확인할 수 없습니다.")
    cart_by_option = {cart["option_id"]: cart for cart in carts}
    if len(cart_by_option) != len(carts):
        raise PaymentProblem("장바구니를 확인할 수 없습니다.")

    result = []
    seen = set()
    for item in items:
        product, option = item["product"], item["option"]
        if not product or not option or not product["is_active"]:
            raise PaymentProblem("판매 중지된 상품이 있습니다.")
        option_id = item["option_id"]
        if option_id in seen:
            raise PaymentProblem("주문 상품을 확인할 수 없습니다.")
        seen.add(option_id)
        cart = cart_by_option.get(option_id)
        quantity, stock = item["quantity"], option["stock"]
        if (
            not isinstance(quantity, int) or isinstance(quantity, bool) or not 1 <= quantity <= 99
            or not isinstance(stock, int) or isinstance(stock, bool) or stock < quantity
            or not cart or cart["quantity"] != quantity or cart["product_id"] != item["product_id"]
            or option["id"] != option_id or option["product_id"] != item["product_id"]
            or product["id"] != item["product_id"] or product["name"] != item["product_name"]
            or option["color"] != item["color"] or option["size"] != item["size"]
        ):
            raise PaymentProblem("주문 상품, 수량 또는 재고가 변경되었습니다. 관리자에게 문의해 주세요.")
        base = product["sale_price"] if product["sale_price"] is not None else product["price"]
        price = _price(base) + _price(option["additional_price"])
        if price != _price(item["price"]):
            raise PaymentProblem("상품 가격이 변경되었습니다. 관리자에게 문의해 주세요.")
        result.append({
            "item_id": item["id"], "product_id": product["id"], "option_id": option_id,
            "cart_id": cart["id"], "quantity": quantity, "stock": stock, "price": price,
            "additional_price": _price(option["additional_price"]),
        })
    return result


def _one(rows, expected_id):
    if (
        not isinstance(rows, list) or len(rows) != 1
        or not isinstance(rows[0], Mapping) or rows[0].get("id") != expected_id
    ):
        raise PaymentProblem("처리 결과를 확인할 수 없습니다.")


def _verify_prices(client, items):
    for item in items:
        products = client.table("products").select(
            "id,is_active,price,sale_price"
        ).eq("id", item["product_id"]).execute().data
        options = client.table("product_options").select(
            "id,product_id,additional_price"
        ).eq("id", item["option_id"]).execute().data
        if not products or not options or not products[0]["is_active"]:
            raise PaymentProblem("상품 정보를 확인할 수 없습니다.")
        product, option = products[0], options[0]
        base = product["sale_price"] if product["sale_price"] is not None else product["price"]
        if (
            option["product_id"] != item["product_id"]
            or _price(base) + _price(option["additional_price"]) != item["price"]
        ):
            raise PaymentProblem("상품 가격이 변경되었습니다.")


def process_test_payment(
    user_client, service_factory, order_id, user_id, memo, unpaid_order=False, toss_payment_key=None
):
    try:
        before = _snapshot(user_client, order_id, user_id, None)
    except (APIError, httpx.HTTPError, KeyError, TypeError, IndexError):
        current_app.logger.error("결제 전 주문 검증에 실패했습니다.")
        raise PaymentProblem("주문 정보를 확인하지 못했습니다. 다시 확인해 주세요.", 503)

    service = service_factory()
    attempt = str(uuid4())
    try:
        claim = {"payment_attempt_id": attempt}
        if toss_payment_key:
            claim["toss_payment_key"] = toss_payment_key
        claimed = service.table("orders").update(claim).eq(
            "id", order_id
        ).eq("profile_id", user_id).eq("status", "pending").is_(
            "payment_attempt_id", "null"
        ).execute().data
        _one(claimed, order_id)

        current = _snapshot(user_client, order_id, user_id, attempt)
        if current != before:
            raise PaymentProblem("주문 정보가 변경되었습니다.")
        subtotal = sum((item["price"] * item["quantity"] for item in current), Decimal(0))
        shipping = Decimal(0) if subtotal >= 50000 else Decimal(3000)
        total = subtotal + shipping

        for item in current:
            changed = service.table("product_options").update({
                "stock": item["stock"] - item["quantity"],
            }).eq("id", item["option_id"]).eq("product_id", item["product_id"]).eq(
                "stock", item["stock"]
            ).eq("additional_price", str(item["additional_price"])).execute().data
            _one(changed, item["option_id"])

        _verify_prices(user_client, current)

        changed = service.table("orders").update({
            "total_amount": str(total), "shipping_fee": str(shipping), "shipping_memo": memo or None,
        }).eq("id", order_id).eq("profile_id", user_id).eq("status", "pending").eq(
            "payment_attempt_id", attempt
        ).eq("total_amount", 0).eq("shipping_fee", 0).execute().data
        _one(changed, order_id)

        for item in current:
            deleted = service.table("carts").delete().eq("id", item["cart_id"]).eq(
                "profile_id", user_id
            ).eq("option_id", item["option_id"]).eq("quantity", item["quantity"]).execute().data
            _one(deleted, item["cart_id"])

        completion = {"status": "paid"}
        if not unpaid_order:
            completion["paid_at"] = datetime.now(timezone.utc).isoformat()
        paid = service.table("orders").update(completion).eq(
            "id", order_id
        ).eq("profile_id", user_id).eq("status", "pending").eq(
            "payment_attempt_id", attempt
        ).eq("total_amount", str(total)).eq("shipping_fee", str(shipping)).execute().data
        _one(paid, order_id)
    except (APIError, httpx.HTTPError, PaymentProblem, KeyError, TypeError, IndexError):
        current_app.logger.error("주문이 부분 처리되었거나 처리 결과를 확인할 수 없습니다.")
        raise PaymentProblem(
            "주문이 부분 처리되었을 수 있습니다. 다시 시도하지 말고 관리자에게 문의해 주세요.", 503
        )
