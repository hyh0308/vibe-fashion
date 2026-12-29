(() => {
  const content = document.getElementById("cart-content");
  const modalElement = document.getElementById("remove-cart-modal");
  if (!content || !modalElement || !window.bootstrap) return;

  const modal = bootstrap.Modal.getOrCreateInstance(modalElement);
  const confirmButton = document.getElementById("confirm-cart-remove");
  const error = document.getElementById("remove-cart-error");
  const csrfToken = content.querySelector('input[name="csrf_token"]').value;
  let selectedButton;
  let busy = false;

  function updateSummary() {
    const items = [...content.querySelectorAll(".cart-item")];
    const subtotal = items.reduce((sum, item) => sum + Number(item.dataset.subtotal), 0);
    const quantity = items.reduce((sum, item) => sum + Number(item.dataset.quantity), 0);
    const shipping = subtotal >= Number(content.dataset.freeShippingThreshold)
      ? 0 : Number(content.dataset.shippingFee);
    const format = (amount) => `${amount.toLocaleString("ko-KR")}원`;
    document.getElementById("cart-subtotal").textContent = format(subtotal);
    document.getElementById("cart-shipping").textContent = shipping ? format(shipping) : "무료";
    document.getElementById("cart-total").textContent = format(subtotal + shipping);
    const count = document.getElementById("cart-count");
    if (count) count.textContent = quantity;
    if (!items.length) {
      content.classList.add("d-none");
      document.getElementById("empty-cart").hidden = false;
    }
  }

  content.addEventListener("click", (event) => {
    const button = event.target.closest(".cart-remove");
    if (!button) return;
    event.preventDefault();
    selectedButton = button;
    error.hidden = true;
    modal.show();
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
