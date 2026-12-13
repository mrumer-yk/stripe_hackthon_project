import pytest

from app import review


def fixture(name):
    return (review.FIXTURES / name).read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("pdf", [False, True])
def test_sample_classifications(monkeypatch, pdf):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    agreement = fixture("Agreement.txt")
    if pdf:
        agreement = review.extract_pdf((review.FIXTURES / "NW-104.pdf").read_bytes())

    rows, provenance = review.review(agreement, fixture("Client-request.txt"), sample=True)

    assert provenance == "Example analysis"
    assert [row["decision"] for row in rows] == ["included", "previously_paid", "extra", "extra", "extra"]
    assert [row["price"] for row in rows] == [0, 0, 30000, 50000, 40000]
    if pdf:
        assert [row["source"] for row in rows] == ["PDF page 1"] * 2 + ["PDF page 2"] * 3


def test_unrecognized_guest_input_does_not_call_openai(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-key")

    def unexpected_call(*args):
        pytest.fail("A public demo may only send the exact synthetic sample to OpenAI")

    monkeypatch.setattr(review, "_run_openai", unexpected_call)
    lines, origin = review.review(fixture("Agreement.txt"), "A non-fixture request", sample=True)
    assert origin == "Manual review"
    assert lines[0]["decision"] == "review"
    assert lines[0]["price"] == 0


def test_fabricated_evidence_and_duplicate_service(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-key")
    template = {
        "decision": "extra", "source_id": "l1", "excerpt": "WhatsApp integration is excluded.",
        "service_id": "whatsapp", "prior_ref": None, "reason": "Outside the baseline.",
    }
    mocked = [
        review.Classification(request_id="r1", deliverable="Add WhatsApp integration", **template),
        review.Classification(request_id="r2", deliverable="Include WhatsApp", **template),
        review.Classification(request_id="r3", deliverable="Fake exclusion", **(template | {"source_id": "l9"})),
    ]
    monkeypatch.setattr(review, "_run_openai", lambda *_: mocked)
    rows, _ = review.review(
        "WhatsApp integration is excluded.",
        "Add WhatsApp\nPlease include WhatsApp\nFake exclusion\nAsk about calendar",
    )
    assert [row["decision"] for row in rows] == ["extra", "review", "review"]
    assert sum(row["price"] for row in rows) == 30000
    assert "No classification" in rows[-1]["reason"]


def test_pdf_rejects_scan_and_bad_signature():
    with pytest.raises(ValueError, match="4 MiB"):
        review.extract_pdf(b"invalid")
    with review.pymupdf.open() as document:
        document.new_page()
        with pytest.raises(ValueError, match="no readable text"):
            review.extract_pdf(document.tobytes())


def test_existing_calendar_payment_cannot_cover_a_new_capability(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-key")
    item = review.Classification(
        request_id="r1", deliverable="Add recurring calendar bookings across time zones",
        decision="previously_paid", source_id="l1",
        excerpt="Calendar integration was delivered and paid in full under change order CO-08.",
        service_id=None, prior_ref="CO-08", reason="The existing integration was paid for.",
    )
    monkeypatch.setattr(review, "_run_openai", lambda *_: [item])
    rows, _ = review.review(fixture("Agreement.txt"), item.deliverable)
    assert rows[0]["decision"] == "review"

def test_exact_demo_recovers_when_openai_returns_uncertain_rows(monkeypatch):
    from app import review
    agreement = (review.FIXTURES / "Agreement.txt").read_text(encoding="utf-8-sig")
    requests = (review.FIXTURES / "Client-request.txt").read_text(encoding="utf-8-sig")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-api-key")
    monkeypatch.setattr(review, "_run_openai", lambda *_: [])
    lines, label = review.review(agreement, requests, sample=True)
    assert sum(line["price"] for line in lines) == 120000
    assert label.startswith("OpenAI responded")
