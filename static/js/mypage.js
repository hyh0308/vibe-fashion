document.querySelectorAll(".refund-form").forEach((form) => {
  const category = form.querySelector('select[name="category"]');
  const estimate = form.querySelector(".refund-estimate");
  const submit = form.querySelector('button[type="submit"]');
  const lines = JSON.parse(form.dataset.lines);
  let submitting = false;

  function parseAmount(value) {
    const [whole, fraction = ""] = value.split(".");
    return { value: BigInt(whole + fraction), scale: fraction.length };
  }

  function addAmounts(left, right) {
    const scale = Math.max(left.scale, right.scale);
    return {
      value: left.value * 10n ** BigInt(scale - left.scale) +
        right.value * 10n ** BigInt(scale - right.scale),
      scale,
    };
  }

  function formatAmount(amount) {
    const digits = amount.value.toString().padStart(amount.scale + 1, "0");
    const whole = amount.scale ? digits.slice(0, -amount.scale) : digits;
    const fraction = amount.scale ? digits.slice(-amount.scale).replace(/0+$/, "") : "";
    return BigInt(whole).toLocaleString("ko-KR") + (fraction ? "." + fraction : "") + "원";
  }

  category.addEventListener("change", () => {
    if (!category.value) {
      estimate.textContent = "사유를 선택해 주세요.";
      return;
    }
    let total = { value: 0n, scale: 0 };
    lines.forEach((line) => {
      const price = parseAmount(line.price);
      price.value *= BigInt(line.quantity);
      total = addAmounts(total, price);
    });
    if (category.value === "상품불량" || category.value === "배송오류") {
      total = addAmounts(total, parseAmount(form.dataset.shipping));
    }
    estimate.textContent = formatAmount(total);
  });

  form.addEventListener("submit", (event) => {
    if (submitting) {
      event.preventDefault();
      return;
    }
    submitting = true;
    submit.disabled = true;
  });
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) {
      submitting = false;
      submit.disabled = false;
    }
  });
});
