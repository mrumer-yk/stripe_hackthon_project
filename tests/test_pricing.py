import pytest

from app.pricing import options, parse_dollars


LINES = [
    {"id": "whatsapp", "price": 30_000, "decision": "extra"},
    {"id": "chatbot", "price": 50_000, "decision": "extra"},
    {"id": "multilingual", "price": 40_000, "decision": "extra"},
    {"id": "mobile", "price": 999_999, "decision": "included"},
    {"id": "calendar", "price": 999_999, "decision": "previously_paid"},
    {"id": "new", "price": None, "decision": "extra"},
]


def test_handoff_hero_packages():
    packages = options(LINES, 90_000, ["whatsapp", "chatbot"])
    assert packages["full"] == {
        "ids": ["chatbot", "multilingual", "whatsapp"], "total": 108_000,
        "deposit": 32_400, "balance": 75_600, "over": 18_000, "discount": 12_000,
    }
    assert packages["smaller"] == {
        "ids": ["chatbot", "whatsapp"], "total": 80_000,
        "deposit": 24_000, "balance": 56_000, "over": 0, "discount": 0,
    }


@pytest.mark.parametrize(("budget", "total", "deposit"), [
    (None, 120_000, 36_000), (130_000, 120_000, 36_000), (110_000, 110_000, 33_000),
    (10_000, 108_000, 32_400),
])
def test_full_price_is_bounded_by_list_and_floor(budget, total, deposit):
    packages = options(LINES, budget, ["whatsapp", "chatbot"])
    assert set(packages) == {"full"}
    assert (packages["full"]["total"], packages["full"]["deposit"]) == (total, deposit)


def test_smaller_package_honors_dependencies_and_required_lines():
    lines = [dict(LINES[0], optional=False), dict(LINES[1], requires=["multilingual"]), LINES[2]]
    assert options(lines, 80_000)["smaller"]["ids"] == ["multilingual", "whatsapp"]
    assert "smaller" not in options(lines, 80_000, ["chatbot"])


def test_tie_break_is_stable():
    lines = [{"id": key, "price": 100, "decision": "extra"} for key in "cba"]
    assert options(lines, 200)["smaller"]["ids"] == ["a", "b"]


def test_floor_rounds_up_and_deposit_rounds_half_up():
    line = {"id": "extra", "price": 105, "decision": "extra"}
    assert options([line], 0)["full"]["total"] == 95
    assert options([line], None)["full"]["deposit"] == 32


@pytest.mark.parametrize("raw", ["-5", "1.234", "2e2", "NaN", "", "1,200", "1000000"])
def test_invalid_budget(raw):
    with pytest.raises(ValueError):
        parse_dollars(raw)


def test_money_parser_returns_integer_cents():
    assert parse_dollars(" 900.2 ") == 90_020
    assert parse_dollars("0.01") == 1
