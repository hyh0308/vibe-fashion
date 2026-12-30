(() => {
  const button = document.getElementById("toss-payment-button");
  const error = document.getElementById("payment-error");
  if (!button || !error) return;

  let widgets;
  let paymentReady = false;

  const showError = (message) => {
    error.textContent = message;
    error.classList.remove("d-none");
  };

  const initializePayment = async () => {
    const { clientKey, customerKey, amount } = button.dataset;
    const tossPayments = TossPayments(clientKey);
    widgets = tossPayments.widgets({ customerKey });
    await widgets.setAmount({ value: Number(amount), currency: "KRW" });
    await Promise.all([
      widgets.renderPaymentMethods({
        selector: "#payment-method",
        variantKey: "DEFAULT",
      }),
      widgets.renderAgreement({
        selector: "#payment-agreement",
        variantKey: "AGREEMENT",
      }),
    ]);
    paymentReady = true;
    button.disabled = false;
  };

  initializePayment().catch(() => {
    showError("결제수단을 불러오지 못했습니다. 잠시 후 페이지를 새로고침해 주세요.");
  });

  button.addEventListener("click", async () => {
    if (!paymentReady) return;
    button.disabled = true;
    error.classList.add("d-none");
    try {
      const {
        orderId, orderName, successUrl, failUrl,
      } = button.dataset;
      await widgets.requestPayment({
        orderId,
        orderName,
        successUrl,
        failUrl,
      });
    } catch (_error) {
      button.disabled = false;
      showError("결제 요청을 시작하지 못했습니다. 결제수단을 확인한 뒤 다시 시도해 주세요.");
    }
  });
})();
