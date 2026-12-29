(() => {
  const form = document.getElementById("checkout-form");
  const button = document.getElementById("checkout-submit");
  if (!form || !button) return;
  const initiallyDisabled = button.disabled;
  const initialText = button.textContent;
  let submitting = false;

  form.addEventListener("submit", (event) => {
    if (submitting || initiallyDisabled) {
      event.preventDefault();
      return;
    }
    submitting = true;
    button.disabled = true;
    button.textContent = "처리 중...";
  });

  window.addEventListener("pageshow", (event) => {
    if (event.persisted) {
      submitting = false;
      button.disabled = initiallyDisabled;
      button.textContent = initialText;
    }
  });
})();
