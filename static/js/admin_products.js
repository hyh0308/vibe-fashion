(() => {
  const form = document.getElementById("create-product-form");
  const modalElement = document.getElementById("create-product-modal");
  const error = document.getElementById("create-product-error");
  const message = document.getElementById("product-list-message");
  const submit = document.getElementById("create-product-submit");
  const modal = window.bootstrap ? bootstrap.Modal.getOrCreateInstance(modalElement) : null;
  let busy = false;
  let uncertain = false;

  modalElement.addEventListener("hide.bs.modal", (event) => {
    if (busy) event.preventDefault();
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy || uncertain || !modal) return;
    busy = true;
    submit.disabled = true;
    error.classList.add("d-none");
    message.classList.add("d-none");
    try {
      const response = await fetch(form.action, { method: "POST", body: new FormData(form) });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      const result = await response.json();
      if (!response.ok || result.success !== true) {
        uncertain = response.status >= 500;
        error.textContent = result.message || "상품을 등록하지 못했습니다. 입력값을 확인해 주세요.";
        error.classList.remove("d-none");
        return;
      }
      form.reset();
      busy = false;
      modal.hide();
      const listResponse = await fetch(window.location.href, { cache: "no-store" });
      if (listResponse.redirected) {
        window.location.assign(listResponse.url);
        return;
      }
      if (!listResponse.ok) throw new Error("List refresh failed");
      const page = new DOMParser().parseFromString(await listResponse.text(), "text/html");
      const updatedList = page.getElementById("product-list");
      if (!updatedList) throw new Error("Missing product list");
      document.getElementById("product-list").replaceWith(updatedList);
      message.textContent = "상품이 등록되었습니다.";
      message.className = "alert alert-success";
    } catch {
      uncertain = true;
      error.textContent = "등록 결과를 확인하지 못했습니다. 페이지를 새로고침해 목록을 확인해 주세요.";
      error.classList.remove("d-none");
      message.textContent = "등록 결과 또는 목록을 확인하지 못했습니다. 페이지를 새로고침해 확인해 주세요.";
      message.className = "alert alert-danger";
    } finally {
      busy = false;
      submit.disabled = uncertain;
    }
  });
})();
