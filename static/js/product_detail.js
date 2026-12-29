(() => {
  const form = document.getElementById("product-options-form");
  const color = document.getElementById("color");
  const size = document.getElementById("size");
  const quantity = document.getElementById("quantity");
  const stockMessage = document.getElementById("stock-message");
  const optionPrice = document.getElementById("option-price");
  const error = document.getElementById("options-error");
  const button = document.getElementById("add-to-cart");
  let pendingRequest;
  let requestNumber = 0;

  function resetSize(message) {
    size.replaceChildren(new Option(message, ""));
    size.disabled = true;
    quantity.value = "1";
    quantity.disabled = true;
    quantity.max = "10";
    stockMessage.textContent = "";
    optionPrice.textContent = "";
    button.disabled = true;
  }

  color.addEventListener("change", async () => {
    // 이전 색상의 응답이 나중에 도착해 현재 선택을 덮어쓰지 못하게 합니다.
    requestNumber += 1;
    const currentRequest = requestNumber;
    if (pendingRequest) pendingRequest.abort();
    error.classList.add("d-none");
    resetSize(color.value ? "사이즈를 불러오는 중입니다" : "먼저 색상을 선택해 주세요");
    if (!color.value) return;

    pendingRequest = new AbortController();
    const url = new URL(form.dataset.optionsUrl, window.location.origin);
    url.searchParams.set("color", color.value);
    try {
      const response = await fetch(url, { signal: pendingRequest.signal });
      if (!response.ok) throw new Error("상품 옵션 조회 실패");
      const options = await response.json();
      if (currentRequest !== requestNumber) return;
      if (!Array.isArray(options)) throw new Error("상품 옵션 응답 오류");
      resetSize(options.length ? "사이즈를 선택해 주세요" : "선택할 수 있는 사이즈가 없습니다");
      for (const option of options) {
        const price = Number(option.additional_price);
        const priceLabel = price ? ` (${price > 0 ? "+" : ""}${price.toLocaleString("ko-KR")}원)` : "";
        const soldOut = option.stock <= 0;
        const item = new Option(`${option.size}${priceLabel}${soldOut ? " (품절)" : ""}`, option.id);
        item.dataset.stock = String(option.stock);
        item.dataset.unitPrice = option.unit_price;
        item.disabled = soldOut;
        size.add(item);
      }
      size.disabled = options.length === 0;
    } catch (exception) {
      if (exception.name === "AbortError" || currentRequest !== requestNumber) return;
      resetSize("사이즈를 불러오지 못했습니다");
      error.textContent = "상품 옵션을 불러오지 못했습니다. 색상을 다시 선택해 주세요.";
      error.classList.remove("d-none");
    }
  });

  size.addEventListener("change", () => {
    const selected = size.selectedOptions[0];
    const stock = selected && selected.value ? Number(selected.dataset.stock) : 0;
    const available = Number.isInteger(stock) && stock > 0 && !selected.disabled;
    quantity.disabled = !available;
    button.disabled = !available;
    quantity.max = String(available ? Math.min(stock, 10) : 10);
    quantity.value = "1";
    stockMessage.textContent = available ? `최대 ${quantity.max}개까지 선택할 수 있습니다.` : "";
    if (available) {
      const [whole, fraction] = selected.dataset.unitPrice.split(".");
      const formatted = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (fraction ? `.${fraction}` : "");
      optionPrice.textContent = `선택 옵션 판매가 (1개): ${formatted}원`;
    } else {
      optionPrice.textContent = "";
    }
  });
})();
