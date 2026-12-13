document.querySelectorAll("form[data-busy]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    const button = event.submitter;
    if (!button) return;
    button.disabled = true;
    button.textContent = form.dataset.busy;
  });
});

window.addEventListener("pageshow", (event) => {
  if (event.persisted) window.location.reload();
});

const share = document.querySelector("[data-share]");
const copyButton = document.querySelector("[data-copy]");
if (share && copyButton) {
  copyButton.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(share.value);
      copyButton.textContent = "Copied";
    } catch {
      share.focus();
      share.select();
      copyButton.textContent = "Link selected";
    }
  });
}

const review = document.querySelector("[data-review]");
const subtotal = document.querySelector("[data-subtotal]");
if (review && subtotal) {
  const formatter = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
  review.addEventListener("input", (event) => {
    if (!event.target.matches("[data-price]")) return;
    const cents = [...review.querySelectorAll("[data-price]")].reduce((sum, input) => {
      const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(input.value);
      if (!match) return sum;
      return sum + Number(match[1]) * 100 + Number((match[2] || "").padEnd(2, "0"));
    }, 0);
    subtotal.textContent = formatter.format(cents / 100);
  });
}

document.querySelector("[data-print]")?.addEventListener("click", () => window.print());

const quoteChat = document.querySelector("[data-quote-chat]");
if (quoteChat) {
  const answer = document.querySelector("[data-quote-answer]");
  const button = quoteChat.querySelector("button");
  const budgetForm = document.querySelector(".negotiate form");
  quoteChat.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (button.disabled) return;
    button.disabled = true;
    answer.textContent = "Checking the approved quote…";
    try {
      const data = new URLSearchParams(new FormData(quoteChat));
      const budget = new FormData(budgetForm);
      data.set("budget", budget.get("budget") || "");
      budget.getAll("required").forEach((item) => data.append("required", item));
      const response = await fetch(quoteChat.action, { method: "POST", body: data });
      const result = await response.json();
      answer.textContent = response.ok ? result.answer : result.detail;
    } catch {
      answer.textContent = "The quote assistant is unavailable. Try again or ask the agency.";
    } finally {
      button.disabled = false;
    }
  });
}

const paymentNotice = document.querySelector("[data-poll]");
if (paymentNotice) {
  let checks = 0;
  const stopStates = ["paid", "deposit_paid", "failed", "voided", "review"];
  const poll = async () => {
    checks += 1;
    try {
      const response = await fetch(paymentNotice.dataset.poll, { cache: "no-store" });
      if (response.ok) {
        const status = await response.json();
        const state = status.payment_state || status.payment_status || status.status || status.state;
        // A declined card can be retried from the same hosted invoice.
        if (stopStates.includes(state) && state !== "failed") {
          window.location.reload();
          return;
        }
        if (state === "failed") paymentNotice.textContent = "The latest payment failed. Retry from the Stripe invoice.";
      }
    } catch {
      // The manual refresh remains available when polling is interrupted.
    }
    if (checks < 30) window.setTimeout(poll, 2000);
  };
  window.setTimeout(poll, 2000);
}
