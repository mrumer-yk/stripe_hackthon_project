"""Deterministic USD pricing for agency-approved scope."""

import re
from itertools import combinations


BASIS_POINTS = 10_000
MAX_CENTS = 99_999_999
_DOLLARS = re.compile(r"([0-9]{1,6})(?:\.([0-9]{1,2}))?")


def parse_dollars(raw: str) -> int:
    match = _DOLLARS.fullmatch(raw.strip()) if isinstance(raw, str) else None
    if match is None:
        raise ValueError("Enter a dollar amount with up to two decimal places.")
    whole, fraction = match.groups()
    return int(whole) * 100 + int((fraction or "").ljust(2, "0"))


def _package(ids, total, list_price, budget, deposit_bps):
    deposit = (total * deposit_bps + BASIS_POINTS // 2) // BASIS_POINTS
    return {
        "ids": list(ids),
        "total": total,
        "deposit": deposit,
        "balance": total - deposit,
        "over": max(0, total - budget),
        "discount": list_price - total,
    }


def options(lines, budget, required=(), *, discount_bps=1000, deposit_bps=3000):
    """Calculate the full package and the best authorized subset, if affordable.

    An approved line can use ``optional=False`` to keep it in all packages and
    ``requires`` to specify IDs of its dependencies. Missing fields default to
    optional with no dependencies. Pass ``None`` for the undiscounted offer.
    """
    if budget is not None and (type(budget) is not int or not 0 <= budget <= MAX_CENTS):
        raise ValueError("Budget is outside the supported USD range.")
    if any(type(rate) is not int or not 0 <= rate <= BASIS_POINTS
           for rate in (discount_bps, deposit_bps)):
        raise ValueError("Invalid quote terms.")

    eligible = {}
    for line in lines:
        if line["decision"] != "extra" or line["price"] is None:
            continue
        price = line["price"]
        if type(price) is not int or not 0 <= price <= MAX_CENTS:
            raise ValueError("Invalid approved price.")
        if price:
            if line["id"] in eligible:
                raise ValueError("Duplicate approved service.")
            eligible[line["id"]] = line

    ids = tuple(sorted(eligible))
    must_keep = set(required) | {key for key, line in eligible.items() if not line.get("optional", True)}
    dependencies = {key: set(line.get("requires", ())) for key, line in eligible.items()}
    if not must_keep <= eligible.keys() or any(not deps <= eligible.keys() for deps in dependencies.values()):
        raise ValueError("Unknown or unavailable required service.")

    list_price = sum(line["price"] for line in eligible.values())
    if list_price > MAX_CENTS:
        raise ValueError("Quote is outside the supported USD range.")
    budget = list_price if budget is None else budget
    floor = (list_price * (BASIS_POINTS - discount_bps) + BASIS_POINTS - 1) // BASIS_POINTS
    full_price = min(list_price, max(floor, budget))
    result = {"full": _package(ids, full_price, list_price, budget, deposit_bps)}
    if full_price <= budget:
        return result

    optional = tuple(key for key in ids if key not in must_keep)
    if len(optional) > 10:
        return result
    for size in range(len(optional), -1, -1):
        best = None
        for selection in combinations(optional, size):
            package_ids = must_keep.union(selection)
            if not package_ids or any(not dependencies[key] <= package_ids for key in package_ids):
                continue
            candidate = tuple(sorted(package_ids))
            value = sum(eligible[key]["price"] for key in candidate)
            if value <= budget and (best is None or value > best[0] or (value == best[0] and candidate < best[1])):
                best = value, candidate
        if best is not None:
            value, candidate = best
            result["smaller"] = _package(candidate, value, value, budget, deposit_bps)
            break
    return result
