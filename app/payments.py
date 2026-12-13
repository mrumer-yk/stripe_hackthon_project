"""Stripe sandbox deposit gateway. No payment state is inferred from navigation."""

import hashlib
import hmac
import json
import os
import time
from urllib.parse import urlsplit

import httpx


STRIPE_VERSION = "2026-11-18.endive"
DEFAULT_ACCOUNT = "acct_1UkzcDSWpiWQnRzI"
SIGNATURE_TOLERANCE_SECONDS = 300
SYNTHETIC_BILLING = {
    "name": "Northwind Demo Buyer",
    "address[line1]": "100 Demo Avenue",
    "address[city]": "New York",
    "address[state]": "NY",
    "address[postal_code]": "10001",
    "address[country]": "US",
}


class PaymentError(RuntimeError):
    """Configuration, validation or provider error safe to display to a buyer."""


class InvalidEvent(ValueError):
    """Malformed, expired, unsigned or unexpected Stripe event."""


def _account_id():
    return os.environ.get("STRIPE_SANDBOX_ACCOUNT_ID") or DEFAULT_ACCOUNT


def _request(method, path, *, data=None, params=None, idempotency_key=None):
    key = os.environ.get("STRIPE_SECRET_KEY", "")
    if not key.startswith(("sk_test_", "rk_test_")):
        raise PaymentError("A Stripe sandbox key is required.")
    headers = {"Stripe-Version": STRIPE_VERSION}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    try:
        response = httpx.request(
            method, f"https://api.stripe.com/v1/{path}", auth=(key, ""),
            headers=headers, data=data, params=params, timeout=12.0,
        )
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        raise PaymentError("Stripe could not confirm this operation. Try again shortly.") from None


def verify_sandbox():
    """Read-only check for the designated Stripe account in sandbox mode."""
    account = _request("GET", "account")
    balance = _request("GET", "balance")
    if account.get("id") != _account_id() or balance.get("livemode") is not False:
        raise PaymentError("The Stripe key does not match the designated sandbox account.")
    return True


def _metadata(attempt):
    metadata = {"scopepay_attempt": str(attempt["id"])}
    for field in ("change_id", "revision"):
        if attempt.get(field) is not None:
            metadata[f"scopepay_{field}"] = str(attempt[field])
    return metadata


def invoice_matches(invoice, attempt):
    return (
        invoice.get("object") == "invoice"
        and invoice.get("livemode") is False
        and bool(attempt.get("invoice"))
        and invoice.get("id") == attempt["invoice"]
        and bool(attempt.get("customer"))
        and invoice.get("customer") == attempt["customer"]
        and invoice.get("currency") == "usd"
        and invoice.get("amount_due") == attempt["deposit"]
        and all(invoice.get("metadata", {}).get(key) == value for key, value in _metadata(attempt).items())
    )


def _valid_deposit_line(invoice, deposit):
    lines = invoice.get("lines", {})
    items = lines.get("data", [])
    return (
        not lines.get("has_more")
        and len(items) == 1
        and items[0].get("amount") == deposit
        and items[0].get("currency") == "usd"
        and invoice.get("total") == deposit
    )


def create_invoice(*, attempt, email, deposit, title, checkpoint):
    """Return the one hosted deposit URL associated with a reserved attempt."""
    if os.environ.get("STRIPE_SANDBOX_APPROVED", "").lower() != "true":
        raise PaymentError("Sandbox payment is disabled until the event sandbox is confirmed.")
    if type(deposit) is not int or not 50 <= deposit <= 99_999_999:
        raise PaymentError("The deposit is outside Stripe’s supported USD range.")
    verify_sandbox()
    attempt = dict(attempt, deposit=deposit)
    metadata = _metadata(attempt)
    prefix = f"scopepay:{attempt['id']}"
    customer_id = attempt.get("customer")
    reused_customer = bool(customer_id)
    if not customer_id:
        # Never pass a buyer-provided deliverable email to the sandbox. ScopePay sends no invoices by email.
        synthetic_address = f"buyer+{attempt['id']}@example.com"
        customer = _request(
            "POST", "customers", data={"email": synthetic_address, **SYNTHETIC_BILLING},
            idempotency_key=f"{prefix}:customer:export-v1",
        )
        if customer.get("livemode") is not False or not customer.get("id"):
            raise PaymentError("Stripe returned an unexpected customer.")
        customer_id = customer["id"]
        checkpoint(customer=customer_id)
    attempt["customer"] = customer_id

    if attempt.get("invoice"):
        invoice = _request("GET", f"invoices/{attempt['invoice']}")
    else:
        invoice = _request(
            "POST", "invoices",
            data={
                "customer": customer_id, "collection_method": "send_invoice", "days_until_due": 7,
                "auto_advance": "false", "pending_invoice_items_behavior": "exclude", "currency": "usd",
                "payment_settings[payment_method_types][]": "card",
                **{f"metadata[{key}]": value for key, value in metadata.items()},
            },
            idempotency_key=f"{prefix}:invoice",
        )
        if invoice.get("livemode") is not False or not invoice.get("id"):
            raise PaymentError("Stripe returned an unexpected invoice.")
        attempt["invoice"] = invoice["id"]
        checkpoint(invoice=invoice["id"])
        # Stripe may return the original draft snapshot for an idempotent create replay.
        invoice = _request("GET", f"invoices/{attempt['invoice']}")

    invoice_id = attempt["invoice"]
    if invoice.get("status") == "draft":
        # Confirm ownership using the eventual deposit amount before attaching the line.
        if not invoice_matches(dict(invoice, amount_due=deposit), attempt):
            raise PaymentError("Stripe invoice does not match the accepted quotation.")
        if reused_customer and not (invoice.get("customer_name") and invoice.get("customer_address")):
            customer = _request("POST", f"customers/{customer_id}", data=SYNTHETIC_BILLING,
                                idempotency_key=f"{prefix}:customer-address")
            if customer.get("id") != customer_id or customer.get("livemode") is not False:
                raise PaymentError("Stripe returned an unexpected customer update.")
        existing_lines = invoice.get("lines", {}).get("data", [])
        if not existing_lines:
            item = _request(
                "POST", "invoiceitems",
                data={
                    "invoice": invoice_id, "customer": customer_id, "amount": deposit,
                    "currency": "usd", "discountable": "false", "description": "Deposit for website development services",
                },
                idempotency_key=f"{prefix}:item",
            )
            if item.get("livemode") is not False or not item.get("id"):
                raise PaymentError("Stripe returned an unexpected invoice item.")
            checkpoint(item=item["id"])
            invoice = _request("GET", f"invoices/{invoice_id}")
        if not invoice_matches(invoice, attempt) or not _valid_deposit_line(invoice, deposit):
            raise PaymentError("Stripe invoice totals do not match the approved deposit.")
        invoice = _request(
            "POST", f"invoices/{invoice_id}/finalize", data={"auto_advance": "false"},
            idempotency_key=f"{prefix}:finalize:export-v1",
        )

    if not invoice_matches(invoice, attempt) or not _valid_deposit_line(invoice, deposit):
        raise PaymentError("Stripe invoice totals do not match the approved deposit.")
    url = invoice.get("hosted_invoice_url") or ""
    address = urlsplit(url)
    if invoice.get("status") not in {"open", "paid"} or address.scheme != "https" or address.netloc not in {
        "invoice.stripe.com", "pay.stripe.com",
    }:
        raise PaymentError("The Stripe invoice has no usable hosted payment page.")
    return url


def parse_event(raw, signature):
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
    if not secret.startswith("whsec_") or not signature:
        raise InvalidEvent("Stripe webhook signature is required.")
    parts = [part.strip().split("=", 1) for part in signature.split(",")]
    timestamps = [value for name, value in parts if name == "t"] if all(len(part) == 2 for part in parts) else []
    if len(timestamps) != 1 or not timestamps[0].isascii() or not timestamps[0].isdigit() or len(timestamps[0]) > 12:
        raise InvalidEvent("Invalid Stripe webhook signature.")
    timestamp = timestamps[0]
    if abs(time.time() - int(timestamp)) > SIGNATURE_TOLERANCE_SECONDS:
        raise InvalidEvent("Stripe webhook signature expired.")
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    if not any(name == "v1" and value.isascii() and hmac.compare_digest(value, digest) for name, value in parts):
        raise InvalidEvent("Invalid Stripe webhook signature.")
    try:
        event = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        raise InvalidEvent("Invalid Stripe event payload.") from None
    if (
        not isinstance(event, dict) or not isinstance(event.get("id"), str) or not event["id"]
        or not isinstance(event.get("type"), str)
        or not isinstance(event.get("data"), dict) or not isinstance(event["data"].get("object"), dict)
        or event.get("livemode") is not False or event.get("account") not in (None, _account_id())
    ):
        raise InvalidEvent("Unexpected Stripe event.")
    if event["type"].startswith("invoice.") and not isinstance(event["data"]["object"].get("id"), str):
        raise InvalidEvent("Stripe invoice event is missing the invoice ID.")
    return event


def verify_paid(invoice, attempt):
    """Match the signed snapshot and recheck the paid invoice and captured charge."""
    if not invoice_matches(invoice, attempt) or invoice.get("status") != "paid":
        return False
    verify_sandbox()
    invoice_id = attempt["invoice"]
    deposit = attempt["deposit"]
    current = _request("GET", f"invoices/{invoice_id}")
    if not invoice_matches(current, attempt) or not _valid_deposit_line(current, deposit):
        return False
    for snapshot in (invoice, current):
        if snapshot.get("status") != "paid" or snapshot.get("amount_paid") != deposit or snapshot.get("amount_remaining") != 0:
            return False

    payments = _request("GET", "invoice_payments", params={"invoice": invoice_id, "limit": 10})
    if payments.get("has_more"):
        return False
    for payment in payments.get("data", []):
        link = payment.get("payment", {})
        if (
            payment.get("livemode") is not False or payment.get("invoice") != invoice_id
            or payment.get("status") != "paid" or payment.get("amount_paid") != deposit
            or payment.get("currency") != "usd" or link.get("type") != "payment_intent"
            or not isinstance(link.get("payment_intent"), str)
        ):
            continue
        intent = _request("GET", f"payment_intents/{link['payment_intent']}", params={"expand[]": "latest_charge"})
        charge = intent.get("latest_charge")
        if (
            intent.get("livemode") is False and intent.get("status") == "succeeded"
            and intent.get("currency") == "usd" and intent.get("amount_received") == deposit
            and intent.get("customer") == attempt["customer"] and isinstance(charge, dict)
            and charge.get("livemode") is False and charge.get("paid") is True and charge.get("captured") is True
            and charge.get("currency") == "usd" and charge.get("amount_captured") == deposit
            and charge.get("amount_refunded") == 0 and charge.get("disputed") is False
        ):
            return True
    return False
