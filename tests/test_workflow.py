from html.parser import HTMLParser
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.datastructures import FormData
from starlette.requests import Request

from app import main


class FormFields(HTMLParser):
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name") == "csrf":
            self.csrf = attrs["value"]


def csrf(response):
    parser = FormFields()
    parser.feed(response.body.decode())
    return parser.csrf


def run(coroutine):
    # The route's fake transport and inline worker complete without an OS socket.
    with pytest.raises(StopIteration) as complete:
        coroutine.send(None)
    return complete.value.value


def request(cookie="", fields=None, raw=b"", stripe_signature=""):
    async def receive():
        return {"type": "http.request", "body": raw}
    req = Request({"type": "http", "method": "POST" if fields else "GET", "path": "/", "root_path": "",
                   "headers": [(b"cookie", f"scopepay_csrf=nonce; {cookie}".encode()),
                               (b"stripe-signature", stripe_signature.encode())], "app": main.app}, receive)
    if fields is not None:
        req._form = FormData(fields)
    return req


def cookie_for(response):
    return response.headers["set-cookie"].split(";", 1)[0]


@pytest.fixture(autouse=True)
def local_db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    main.Base.metadata.create_all(engine)
    monkeypatch.setattr(main, "Session", sessionmaker(engine, expire_on_commit=False))
    monkeypatch.setattr(main, "DEMO", True)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    async def inline(fn, *args):
        return fn(*args)
    monkeypatch.setattr(main, "run_in_threadpool", inline)
    yield
    engine.dispose()


def sample():
    landing = main.landing(request())
    start = run(main.start_demo(request(fields={"csrf": csrf(landing)})))
    cookie = cookie_for(start)
    project_id = start.headers["location"].split("/")[-1]
    project = main.project_page(request(cookie), project_id)
    fixtures = Path("fixtures")
    async def read(_limit):
        return (fixtures / "NW-104.pdf").read_bytes()
    data = {"csrf": csrf(project), "confirmed": "on", "new_request": (fixtures / "Client-request.txt").read_text(),
            "agreement": "", "pdf": SimpleNamespace(filename="NW-104.pdf", read=read)}
    analyzed = run(main.analyze(request(cookie, data), project_id))
    assert analyzed.status_code == 303
    change_id = analyzed.headers["location"].split("/")[-1]
    change = main.change_page(request(cookie), change_id)
    with main.Session() as db:
        item = db.get(main.Change, change_id)
        assert sorted(line["decision"] for line in item.lines) == ["extra", "extra", "extra", "included", "previously_paid"]
        values = {f"price_{line['id']}": str(line["price"] // 100) for line in item.lines if line["decision"] == "extra"}
        token = main.share_token(item)
    published = run(main.publish(request(cookie, {"csrf": csrf(change), **values}), change_id))
    assert published.status_code == 303
    priorities = [line["id"] for line in item.lines if any(term in line["deliverable"] for term in ("WhatsApp", "chatbot"))]
    return project_id, change_id, token, priorities


@pytest.mark.parametrize(("choice", "expected"), [("full", 32400), ("smaller", 24000)])
def test_public_quote_and_payment_state(monkeypatch, choice, expected):
    project_id, change_id, token, priorities = sample()
    for route, identifier in [(main.project_page, project_id), (main.change_page, change_id)]:
        with pytest.raises(main.HTTPException) as denied:
            route(request(), identifier)
        assert denied.value.status_code == 401
    offer = main.buyer(request(), token)
    menu = run(main.counter(request(fields=[("csrf", csrf(offer)), ("budget", "900"), *(("required", priority) for priority in priorities)]), token))
    assert b"$1,080" in menu.body and b"$800" in menu.body
    agreed = {"csrf": csrf(menu), "choice": choice, "budget": "900", "agree": "on",
              "name": "Maya", "email": "buyer@example.com", "total": "1"}
    submission = list(agreed.items()) + [("required", priority) for priority in priorities]
    assert run(main.accept(request(fields=submission), token)).status_code == 303
    with pytest.raises(main.HTTPException) as stale:
        run(main.accept(request(fields=submission), token))
    assert stale.value.status_code == 409
    assert main.status(token)["deposit"] == expected

    calls = []
    def provider(**values):
        calls.append(values)
        values["checkpoint"](customer="cus_example", invoice="in_example", item="ii_example")
        return "https://invoice.stripe.com/example"
    monkeypatch.setattr(main.payments, "create_invoice", provider)
    for _ in range(2):
        assert run(main.pay(request(fields={"csrf": csrf(menu)}), token)).status_code == 303
    assert len(calls) == 1
    assert main.status(token)["status"] == "pending"

    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_example")
    with pytest.raises(main.HTTPException) as forged:
        run(main.stripe_webhook(request(raw=b"{}")))
    assert forged.value.status_code == 400
    attempt = calls[0]["attempt"]
    invoice = {"id": "in_example", "customer": "cus_example", "currency": "usd", "livemode": False,
               "object": "invoice", "amount_due": expected, "metadata": {
                   "scopepay_attempt": attempt["id"], "scopepay_change_id": attempt["change_id"],
                   "scopepay_revision": attempt["revision"]}}
    monkeypatch.setattr(main.payments, "verify_paid", lambda invoice, attempt: True)
    event = {"id": "evt_demo_payment", "type": "invoice.paid", "livemode": False,
             "data": {"object": invoice}}
    raw = json.dumps(event).encode()
    timestamp = int(time.time())
    signature = main.hmac.new(b"whsec_example", str(timestamp).encode() + b"." + raw, "sha256").hexdigest()
    for _ in range(2):
        req = request(raw=raw, stripe_signature=f"t={timestamp},v1={signature}")
        assert run(main.stripe_webhook(req)) == {"received": True}
    assert main.status(token)["status"] == "paid"
    assert main.status(token)["balance"] == (75600 if choice == "full" else 56000)
    assert main.receipt(request(), token).status_code == 200
    with main.Session() as db:
        assert len(list(db.scalars(main.select(main.Event)))) == 1


def test_signup_login_logout():
    signup = main.signup(request())
    fields = {"csrf": csrf(signup), "name": "Cedar", "email": "owner@example.com", "password": "long sample password"}
    registered = run(main.register(request(fields=fields)))
    assert registered.status_code == 303
    cookie = cookie_for(registered)
    workspace = main.workspace(request(cookie))
    assert workspace.status_code == 200
    assert run(main.logout(request(cookie, {"csrf": csrf(workspace)}))).status_code == 303
    with pytest.raises(main.HTTPException):
        main.workspace(request(cookie))
    fields["csrf"] = csrf(main.login(request()))
    assert run(main.authenticate(request(fields=fields))).status_code == 303

def test_manual_resolution_requires_verbatim_evidence():
    landing = main.landing(request())
    start = run(main.start_demo(request(fields={"csrf": csrf(landing)})))
    cookie = cookie_for(start)
    project_id = start.headers["location"].split("/")[-1]
    with main.Session() as db:
        change = main.Change(project_id=project_id, agreement="The extra banner requires a separate quote.",
                             new_request="Add a banner.", label="Manual review",
                             lines=[{"id": "banner", "decision": "review", "deliverable": "Add banner", "price": 0}])
        db.add(change)
        db.commit()
        change_id = change.id
    draft = main.change_page(request(cookie), change_id)
    data = {"csrf": csrf(draft), "decision_banner": "extra", "price_banner": "250",
            "excerpt_banner": "A fabricated clause.", "reason_banner": "Outside the agreed work"}
    with pytest.raises(main.HTTPException) as invalid:
        run(main.publish(request(cookie, data), change_id))
    assert invalid.value.status_code == 422
    data["excerpt_banner"] = "The extra banner requires a separate quote."
    assert run(main.publish(request(cookie, data), change_id)).status_code == 303
    with main.Session() as db:
        row = db.get(main.Change, change_id).lines[0]
        assert row["price"] == 25000 and row["original_decision"] == "review"


def test_buyer_chat_is_read_only(monkeypatch):
    from app import buyer_chat
    _, change_id, token, _ = sample()
    offer = main.buyer(request(), token)
    assert b"Ask about this quote" in offer.body

    def match(question, visible):
        assert all("id" not in line for line in visible)
        indices = [index for index, line in enumerate(visible, 1)
                   if "WhatsApp" in line["deliverable"] and "WhatsApp" in question]
        return buyer_chat.QuoteMatch(line_numbers=indices)

    monkeypatch.setattr(buyer_chat, "_match_lines", match)
    monkeypatch.setattr(main.payments, "create_invoice", lambda **_: pytest.fail("Chat called Stripe"))

    def ask(question, budget=""):
        return run(main.buyer_chat(request(fields={"csrf": csrf(offer), "question": question,
                                                  "budget": budget}), token))["answer"]

    explanation = ask("Why does WhatsApp cost $300?")
    assert "$300.00" in explanation
    assert "Approved evidence:" in explanation
    with main.Session() as db:
        whatsapp = next(line for line in db.get(main.Change, change_id).lines
                        if "WhatsApp" in line["deliverable"])
        assert whatsapp["excerpt"] in explanation
    assert "does not contain enough information" in ask("Why does Google login cost $300?")
    affordable = ask("What can I get for $700?")
    assert all(word in affordable for word in ("WhatsApp", "multilingual", "$700.00", "$210.00"))
    assert "No approved package fits" in ask("What can I get for $100?")
    assert "What is your total budget" in ask("Can you reduce the price?")
    reduction = ask("Can you reduce the price?", "1100")
    assert "requires agency approval" in reduction and "$1,100.00" in reduction
    assert "$900.00" in reduction and "$1,080.00" not in reduction

    with pytest.raises(main.HTTPException) as denied:
        run(main.buyer_chat(request(fields={"csrf": "invalid", "question": "Hello"}), token))
    assert denied.value.status_code == 403
    with main.Session() as db:
        change = db.get(main.Change, change_id)
        assert change.state == "published" and change.acceptance is None and change.invoice is None
        assert sorted(line["price"] for line in change.lines if line["decision"] == "extra") == [30000, 40000, 50000]

    terms = {"csrf": csrf(offer), "choice": "smaller", "budget": "700", "agree": "on",
             "name": "Maya", "email": "buyer@example.com"}
    assert run(main.accept(request(fields=terms), token)).status_code == 303
    assert main.status(token)["deposit"] == 21000
    assert main.status(token)["balance"] == 70000
    with main.Session() as db:
        assert db.get(main.Change, change_id).acceptance["balance"] == 49000


def test_chat_uses_only_existing_demo_packages():
    from app.buyer_chat import answer
    lines = [
        {"id": "analytics", "deliverable": "Analytics", "decision": "extra", "price": 60000},
        {"id": "login", "deliverable": "Google login", "decision": "extra", "price": 30000},
        {"id": "theme", "deliverable": "Dark mode", "decision": "extra", "price": 18000},
    ]
    assert "Google login, Dark mode for $480.00" in answer("What can I get for $700?", lines, "", ())
    assert "Analytics for $600.00" in answer("Can you reduce the price to $700?", lines, "", ("analytics",))
