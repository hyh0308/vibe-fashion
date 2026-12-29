(() => {
  const content = document.getElementById("cart-content");
  const modalElement = document.getElementById("remove-cart-modal");
  if (!content || !modalElement) return;

  const modal = window.bootstrap ? bootstrap.Modal.getOrCreateInstance(modalElement) : null;
  const confirmButton = document.getElementById("confirm-cart-remove");
  const error = document.getElementById("remove-cart-error");
  const csrfToken = content.querySelector('input[name="csrf_token"]').value;
  let selectedButton;
  let busy = false;
  let pendingChanges = 0;
  const format = (amount) => `${amount.toLocaleString("ko-KR")}원`;

  function updateButtons(item, pending = false) {
    const quantity = Number(item.dataset.quantity);
    const stock = Number(item.dataset.stock);
    const blocked = pending || item.dataset.uncertain === "true" || item.dataset.unavailable === "true" || stock === 0;
    item.querySelector(".cart-decrease").disabled = blocked || quantity <= 1;
    item.querySelector(".cart-increase").disabled = blocked || quantity >= Math.min(stock, 99);
    item.querySelector(".cart-remove").disabled = pending;
  }

  function updateSummary() {
    const items = [...content.querySelectorAll(".cart-item")];
    const subtotal = items.reduce((sum, item) => sum + Number(item.dataset.subtotal), 0);
    const quantity = items.reduce((sum, item) => sum + Number(item.dataset.quantity), 0);
    const shipping = subtotal >= Number(content.dataset.freeShippingThreshold)
      ? 0 : Number(content.dataset.shippingFee);
    document.getElementById("cart-subtotal").textContent = format(subtotal);
    document.getElementById("cart-shipping").textContent = shipping ? format(shipping) : "무료";
    document.getElementById("cart-total").textContent = format(subtotal + shipping);
    const count = document.getElementById("cart-count");
    if (count) count.textContent = quantity;
    const blocked = items.some((item) => item.dataset.unavailable === "true" || Number(item.dataset.stock) === 0);
    const uncertain = items.some((item) => item.dataset.uncertain === "true");
    document.getElementById("cart-checkout").disabled = blocked || uncertain || pendingChanges > 0;
    const warning = document.getElementById("cart-checkout-warning");
    warning.hidden = !blocked && !uncertain;
    warning.textContent = uncertain
      ? "장바구니를 새로고침해 변경 결과를 확인해 주세요."
      : "품절 또는 판매 중지 상품을 삭제한 후 주문해 주세요.";
    if (!items.length) {
      content.classList.add("d-none");
      document.getElementById("empty-cart").hidden = false;
    }
  }

  content.addEventListener("click", (event) => {
    const button = event.target.closest(".cart-remove");
    if (!button || !modal) return;
    event.preventDefault();
    selectedButton = button;
    error.hidden = true;
    modal.show();
  });

  content.addEventListener("click", async (event) => {
    const button = event.target.closest(".cart-decrease, .cart-increase");
    if (!button || button.disabled) return;
    const item = button.closest(".cart-item");
    const error = item.querySelector(".cart-item-error");
    const quantity = Number(item.dataset.quantity) + (button.classList.contains("cart-increase") ? 1 : -1);
    error.hidden = true;
    pendingChanges += 1;
    updateButtons(item, true);
    updateSummary();
    try {
      const response = await fetch(item.dataset.updateUrl, {
        method: "PATCH",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
        body: JSON.stringify({ quantity }),
      });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      const result = await response.json();
      if (!response.ok || !result.success) {
        if (Number.isInteger(result.stock) && result.stock >= 0) {
          item.dataset.stock = String(result.stock);
          item.querySelector(".cart-sold-out").classList.toggle("d-none", result.stock !== 0);
        }
        if (response.status >= 500) item.dataset.uncertain = "true";
        error.textContent = result.message || "수량을 변경하지 못했습니다. 다시 시도해 주세요.";
        error.hidden = false;
        return;
      }
      if (typeof result.subtotal !== "number" || !Number.isFinite(result.subtotal)) {
        throw new Error("Invalid subtotal");
      }
      item.dataset.quantity = String(quantity);
      item.dataset.subtotal = String(result.subtotal);
      item.querySelector(".cart-quantity").textContent = quantity;
      item.querySelector(".cart-unit-price").textContent = format(result.subtotal / quantity);
      item.querySelector(".cart-item-subtotal").textContent = format(result.subtotal);
    } catch {
      item.dataset.uncertain = "true";
      error.textContent = "수량 변경 결과를 확인하지 못했습니다. 장바구니를 새로고침해 확인해 주세요.";
      error.hidden = false;
    } finally {
      pendingChanges -= 1;
      updateButtons(item);
      updateSummary();
    }
  });

  modalElement.addEventListener("hide.bs.modal", (event) => {
    if (busy) event.preventDefault();
  });

  confirmButton.addEventListener("click", async () => {
    if (busy || !selectedButton) return;
    busy = true;
    confirmButton.disabled = true;
    error.hidden = true;
    try {
      const response = await fetch(selectedButton.dataset.deleteUrl, {
        method: "DELETE",
        headers: { "X-CSRF-Token": csrfToken },
      });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      const result = await response.json();
      if (!response.ok || !result.success) {
        error.textContent = result.message || "상품을 삭제하지 못했습니다. 다시 시도해 주세요.";
        error.hidden = false;
        return;
      }
      document.getElementById(selectedButton.getAttribute("form")).remove();
      selectedButton.closest(".cart-item").remove();
      updateSummary();
      busy = false;
      modal.hide();
    } catch {
      error.textContent = "삭제 결과를 확인하지 못했습니다. 장바구니를 새로고침해 확인해 주세요.";
      error.hidden = false;
    } finally {
      busy = false;
      confirmButton.disabled = false;
    }
  });
})();
