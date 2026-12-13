import hashlib
import hmac
import json
import time

import pytest

from app import payments


ATTEMPT = {"id": "attempt-1", "customer": "cus_demo", "invoice": "in_demo", "deposit": 32400}


def demo_invoice(**overrides):
    invoice = {
        "id": "in_demo", "customer": "cus_demo", "livemode": False, "object": "invoice",
        "currency": "usd", "metadata": {"scopepay_attempt": "attempt-1"}, "status": "paid",
        "amount_paid": 32400, "amount_remaining": 0, "amount_due": 32400, "total": 32400,
        "lines": {"data": [{"amount": 32400, "currency": "usd"}], "has_more": False},
        "hosted_invoice_url": "https://invoice.stripe.com/i/sandbox-test",
    }
    return dict(invoice, **overrides)


def sign(payload, *, now=None):
    timestamp = str(int(time.time()) if now is None else now)
    digest = hmac.new(b"whsec_test_fixture", timestamp.encode() + b"." + payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def test_webhook_validates_exact_bytes_and_timestamp(monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_fixture")
    event = {"type": "invoice.paid", "id": "evt_example", "livemode": False, "data": {"object": demo_invoice()}}
    payload = json.dumps(event).encode()
    assert payments.parse_event(payload, sign(payload)) == event
    with pytest.raises(payments.InvalidEvent):
        payments.parse_event(payload + b" ", sign(payload))
    with pytest.raises(payments.InvalidEvent):
        payments.parse_event(payload, sign(payload, now=int(time.time()) - 301))
    with pytest.raises(payments.InvalidEvent):
        payments.parse_event(payload, "t=oops,v1=abc")


@pytest.mark.parametrize("context", [{"livemode": True}, {"account": "acct_other"}])
def test_webhook_rejects_wrong_mode_or_account(monkeypatch, context):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_fixture")
    event = {"type": "invoice.paid", "id": "evt_example", "livemode": False, "data": {"object": demo_invoice()}}
    event.update(context)
    payload = json.dumps(event).encode()
    with pytest.raises(payments.InvalidEvent):
        payments.parse_event(payload, sign(payload))


def test_rejects_live_key_before_http(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_fixture")
    with pytest.raises(payments.PaymentError, match="sandbox key"):
        payments.verify_sandbox()


def test_invoice_creation_is_gated(monkeypatch):
    monkeypatch.delenv("STRIPE_SANDBOX_APPROVED", raising=False)
    with pytest.raises(payments.PaymentError, match="disabled"):
        payments.create_invoice(attempt=ATTEMPT, email="buyer@example.com", deposit=32400, title="NW-104", checkpoint=dict)


def test_retries_reopen_existing_invoice_without_posting(monkeypatch):
    monkeypatch.setenv("STRIPE_SANDBOX_APPROVED", "true")
    monkeypatch.setattr(payments, "verify_sandbox", lambda: True)
    calls = []

    def provider(method, path, **kwargs):
        calls.append((method, path))
        return demo_invoice(status="open", amount_paid=0, amount_remaining=32400)

    monkeypatch.setattr(payments, "_request", provider)
    for _ in range(2):
        url = payments.create_invoice(attempt=ATTEMPT, email="buyer@example.com", deposit=32400, title="NW-104", checkpoint=dict)
        assert url == "https://invoice.stripe.com/i/sandbox-test"
    assert calls == [("GET", "invoices/in_demo"), ("GET", "invoices/in_demo")]


def test_creates_and_attaches_only_one_exact_deposit_line(monkeypatch):
    monkeypatch.setenv("STRIPE_SANDBOX_APPROVED", "true")
    monkeypatch.setattr(payments, "verify_sandbox", lambda: True)
    checkpoints = {}
    calls = []

    def provider(method, path, **kwargs):
        calls.append((method, path, kwargs))
        if path == "customers":
            return {"id": "cus_demo", "livemode": False}
        if path == "invoices":
            assert kwargs["data"]["pending_invoice_items_behavior"] == "exclude"
            return demo_invoice(status="draft")
        if path == "invoiceitems":
            assert kwargs["data"]["invoice"] == "in_demo"
            assert kwargs["data"]["amount"] == 32400
            return {"id": "ii_demo", "livemode": False}
        if path.endswith("/finalize"):
            return demo_invoice(status="open", amount_paid=0, amount_remaining=32400)
        if "item" not in checkpoints:
            return demo_invoice(status="draft", amount_due=0, total=0, lines={"data": []})
        return demo_invoice(status="draft")

    monkeypatch.setattr(payments, "_request", provider)
    initial = {"id": "attempt-1", "customer": None, "invoice": None}
    assert payments.create_invoice(
        attempt=initial, email="buyer@example.com", deposit=32400, title="NW-104", checkpoint=checkpoints.update,
    ) == "https://invoice.stripe.com/i/sandbox-test"
    assert checkpoints == {"customer": "cus_demo", "invoice": "in_demo", "item": "ii_demo"}
    assert [options["idempotency_key"] for method, _, options in calls if method == "POST"] == [
        "scopepay:attempt-1:customer", "scopepay:attempt-1:invoice", "scopepay:attempt-1:item", "scopepay:attempt-1:finalize",
    ]


@pytest.mark.parametrize("refund, includes_payment, expected", [(0, True, True), (0, False, False), (100, True, False)])
def test_verified_payment_requires_a_matching_captured_charge(monkeypatch, refund, includes_payment, expected):
    monkeypatch.setattr(payments, "verify_sandbox", lambda: True)
    invoice_payment = {
        "livemode": False, "invoice": "in_demo", "status": "paid", "amount_paid": 32400, "currency": "usd",
        "payment": {"type": "payment_intent", "payment_intent": "pi_demo"},
    }
    charge = {
        "livemode": False, "paid": True, "captured": True, "currency": "usd", "amount_captured": 32400,
        "amount_refunded": refund, "disputed": False,
    }
    provider = {
        "invoices/in_demo": demo_invoice(),
        "invoice_payments": {"data": [invoice_payment] if includes_payment else [], "has_more": False},
        "payment_intents/pi_demo": {
            "livemode": False, "status": "succeeded", "currency": "usd", "amount_received": 32400,
            "customer": "cus_demo", "latest_charge": charge,
        },
    }
    monkeypatch.setattr(payments, "_request", lambda method, path, **kwargs: provider[path])
    assert payments.verify_paid(demo_invoice(), ATTEMPT) is expected
    assert not payments.verify_paid(demo_invoice(currency="gbp"), ATTEMPT)
    assert not payments.verify_paid(demo_invoice(amount_due=32399), ATTEMPT)


def test_webhook_persists_one_credit_and_ignores_late_failure(monkeypatch, tmp_path):
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_fixture")
    from app import main

    engine = create_engine(f"sqlite:///{tmp_path / 'payments.db'}")
    session = sessionmaker(engine)
    monkeypatch.setattr(main, "Session", session)
    main.Base.metadata.create_all(engine)
    with session.begin() as db:
        db.add(main.Agency(id="agency-1", name="Cedar Studio"))
        db.add(main.Project(id="project-1", owner="agency-1", name="NW-104", client="Northwind", email="buyer@example.com"))
        db.add(main.Change(
            id="change-1", project_id="project-1", agreement="Agreed scope", new_request="Add upgrades",
            lines=[], label="Sample", state="accepted", acceptance={"deposit": 32400},
            attempt_id="attempt-1", customer="cus_demo", invoice="in_demo", payment_state="pending",
        ))
    verified = []

    def provider_checks(invoice, attempt):
        verified.append(invoice["id"])
        return attempt["deposit"] == 32400

    monkeypatch.setattr(payments, "verify_paid", provider_checks)
    metadata = {"scopepay_attempt": "attempt-1", "scopepay_change_id": "change-1", "scopepay_revision": "change-1"}
    invoice = demo_invoice(metadata=metadata)

    def deliver(event_id, kind, signed_invoice, *, forged=False):
        payload = json.dumps({"type": kind, "id": event_id, "livemode": False, "data": {"object": signed_invoice}}).encode()
        signature = sign(payload + b" ") if forged else sign(payload)
        main.apply_event(payments.parse_event(payload, signature))

    with pytest.raises(payments.InvalidEvent):
        deliver("evt_forged", "invoice.paid", invoice, forged=True)
    deliver("evt_failed", "invoice.payment_failed", dict(invoice, status="open"))
    with session() as db:
        assert db.get(main.Change, "change-1").payment_state == "failed"
    deliver("evt_wrong_amount", "invoice.paid", dict(invoice, amount_due=1))
    with session() as db:
        assert db.get(main.Change, "change-1").payment_state == "review"
    deliver("evt_paid", "invoice.paid", invoice)
    deliver("evt_paid", "invoice.paid", invoice)
    deliver("evt_late_failure", "invoice.payment_failed", dict(invoice, status="open"))
    with session() as db:
        assert db.get(main.Change, "change-1").payment_state == "paid"
        assert len(db.scalars(select(main.Event)).all()) == 4
    assert verified == ["in_demo"]
    engine.dispose()
