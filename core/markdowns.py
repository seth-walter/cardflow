"""The daily markdown plan: which sitting listings to cut, and to what.

Pure: everything here works on plain dicts handed in by the caller (live listings, the
sold-comp value of each card, the competing live listings found for each), so the
rules can be tested without eBay. Fetching those inputs and applying the plan lives in
services/markdown_service.py.

The rules, in order:

1. Only a fixed-price listing unsold MARKDOWN_STALE_DAYS+ at its current price is a
   candidate. Auctions are skipped; so is anything repriced inside the cooldown.
2. Target = just under the cheapest comparable LIVE listing of the same card (never our
   own listing, never one that looks like a different version: other print run, auto vs
   not, graded vs raw or another grade, other parallel, a lot). No comparable -> the
   standard stale cut.
3. A cut is never deeper than MARKDOWN_MAX_CUT_PCT in one go.
4. Never below MARKDOWN_FLOOR_RATIO of the sold-comp value (or of the current price
   when there is no sold-comp value) and never below $0.99.
5. Never a raise. If the rules leave nothing to cut, the listing is not in the plan.
6. $100+ listings and cards whose pricing needs review are listed but left unticked.
"""

import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from core.reprice import days_at_price, stale_cut_price

MIN_PRICE = 0.99

GRADERS = ("psa", "bgs", "sgc", "cgc", "csg", "hga", "tag", "beckett", "isa", "gma")

# Words that name a parallel / finish. A comparable must agree with us on all of them:
# a base copy is not a comparable for a Gold Refractor, nor the other way round.
PARALLEL_WORDS = {
    "refractor", "xfractor", "prizm", "holo", "reverse", "foil", "shimmer", "wave",
    "mojo", "sapphire", "atomic", "cracked", "ice", "hyper", "disco", "scope", "pulsar",
    "velocity", "lazer", "laser", "camo", "tiger", "zebra", "snakeskin", "mosaic",
    "silver", "gold", "red", "blue", "green", "orange", "purple", "pink", "black",
    "white", "yellow", "aqua", "teal", "bronze", "platinum", "rainbow", "superfractor",
    "ssp", "sp", "variation", "image", "printing", "plate", "1st", "first", "edition",
    "shadowless", "stamped", "promo", "patch", "relic", "jersey", "memorabilia",
    "checker", "glitter", "sand", "raywave", "lava", "geometric", "speckle", "sparkle",
    "foilboard", "nebula", "galactic", "sepia", "negative", "logofractor", "diecut",
    "jumbo", "oversized", "mini",
}

LOT_PATTERNS = [
    r"\blots?\b", r"\bbundle\b", r"\bset of\b", r"\bx\s?\d+\b", r"\b\d+\s?x\b",
    r"\(\d+\)", r"\b\d+\s+cards\b", r"\bpick\b", r"\byou pick\b", r"\bchoose\b",
    r"\bcomplete set\b", r"\bteam set\b",
]

AUTO_PATTERN = r"\b(auto|autos|autograph|autographed|signed|signature)\b"


def _words(title: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", str(title or "").lower())


def serial_runs(title: str) -> set:
    """Print runs written into a title: "12/99", "#/99", "/99" -> {"99"}."""
    return set(re.findall(r"(?:\d+|#)?\s?/\s?(\d{1,4})\b", str(title or "")))


def is_auto(title: str) -> bool:
    return bool(re.search(AUTO_PATTERN, str(title or "").lower()))


def grading(title: str) -> Optional[tuple]:
    """(grader, grade) for a slabbed card, ("graded", "") when only "graded" is said."""
    text = str(title or "").lower()
    for grader in GRADERS:
        match = re.search(r"\b{}\b\s*(?:gem\s*mint|gem|mint|nm-mt|nm)?\s*(\d+(?:\.\d)?)?"
                          .format(grader), text)
        if match:
            return grader, match.group(1) or ""
    if re.search(r"\bgraded\b", text):
        return "graded", ""
    return None


def is_lot(title: str) -> bool:
    text = str(title or "").lower()
    return any(re.search(pattern, text) for pattern in LOT_PATTERNS)


# Team names that contain a colour word; without this a Red Sox card would never match
# a listing that leaves the team out.
TEAM_PHRASES = r"\b(red sox|white sox|blue jays|red wings|blue jackets|golden state|" \
               r"golden knights|black hawks|blackhawks|orange county|green bay)\b"


def parallel_words(title: str) -> set:
    text = re.sub(TEAM_PHRASES, " ", str(title or "").lower())
    return set(_words(text)) & PARALLEL_WORDS


def years(title: str) -> set:
    return set(re.findall(r"\b(19[5-9]\d|20[0-4]\d)\b", str(title or "")))


def card_numbers(title: str) -> set:
    """Card numbers: "#139", "# 139", "#HC-6", and set codes like "OP16-063"."""
    text = str(title or "").upper()
    found = set(re.findall(r"#\s?([A-Z0-9]+(?:-[A-Z0-9]+)?)", text))
    found |= set(re.findall(r"\b([A-Z]{2,4}\d{1,3}-\d{2,4})\b", text))
    return {n.lstrip("0") or "0" for n in found}


def same_version(ours: str, theirs: str) -> Optional[str]:
    """None when `theirs` looks like the same version of the card as `ours`.

    Otherwise a short reason it was ignored. Deliberately strict: a competitor wrongly
    counted is how a card gets marked down to the price of a different, cheaper card.
    """
    if is_lot(theirs) and not is_lot(ours):
        return "lot"
    our_years, their_years = years(ours), years(theirs)
    if our_years and their_years and not our_years & their_years:
        return "different year"
    our_numbers, their_numbers = card_numbers(ours), card_numbers(theirs)
    if our_numbers and their_numbers and not our_numbers & their_numbers:
        return "different card number"
    if serial_runs(ours) != serial_runs(theirs):
        return "different print run"
    if is_auto(ours) != is_auto(theirs):
        return "auto vs non-auto"
    our_grade, their_grade = grading(ours), grading(theirs)
    if bool(our_grade) != bool(their_grade):
        return "graded vs raw"
    if our_grade and our_grade != their_grade:
        return "different grade"
    if parallel_words(ours) != parallel_words(theirs):
        return "different parallel"
    return None


def comparables(listing: Dict[str, Any], competitors: Iterable[Dict[str, Any]]
                ) -> List[Dict[str, Any]]:
    """Competing live listings that are the same card, cheapest first."""
    own_id = str(listing.get("listing_id") or "")
    picked = []
    for item in competitors or []:
        if own_id and str(item.get("item_id") or "") == own_id:
            continue
        try:
            price = float(item.get("price"))
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue
        if same_version(listing.get("title", ""), item.get("title", "")):
            continue
        picked.append(dict(item, price=round(price, 2)))
    return sorted(picked, key=lambda item: item["price"])


def just_under(price: float) -> float:
    """A cent under a competitor's price."""
    return round(float(price) - 0.01, 2)


def row_key(listing: Dict[str, Any]) -> str:
    """Same key the Repricer and reprice history use."""
    return listing.get("offer_id") or "item" + str(listing.get("listing_id", ""))


def _is_auction(listing: Dict[str, Any]) -> bool:
    return str(listing.get("listing_type", "")).lower() in {"chinese", "auction"}


def plan_row(listing: Dict[str, Any], value: Optional[Dict[str, Any]],
             competitors: Optional[List[Dict[str, Any]]], *, stale_days: float = 14,
             max_cut_pct: float = 10, floor_ratio: float = 0.80,
             cooldown_days: float = 7, review_from: float = 100,
             now: Optional[datetime] = None) -> Dict[str, Any]:
    """Decide one listing. Always returns a row; `action` says what happened.

    action: "markdown" (a cut is proposed) or "skip" (with `reason`).
    `value` is the sold-comp valuation: {"price", "needs_review", "review_reasons",
    "source", "detail"} or None when there is no sold-comp value.
    """
    current = listing.get("price")
    row = {
        "key": row_key(listing),
        "offer_id": listing.get("offer_id") or "",
        "listing_id": str(listing.get("listing_id") or ""),
        "title": listing.get("title", ""),
        "image": listing.get("image", ""),
        "view_url": listing.get("view_url", ""),
        "current": float(current) if current else None,
        "target": None,
        "floor": None,
        "cut": None,
        "cut_pct": None,
        "days_at_price": None,
        "comp_value": (value or {}).get("price"),
        "comp_source": (value or {}).get("source", ""),
        "cheapest_comparable": None,
        "comparable_url": "",
        "comparable_title": "",
        "comparables": 0,
        "basis": "",
        "action": "skip",
        "reason": "",
        "ticked": False,
        "untick_reason": "",
    }

    def skip(reason, kind=None):
        row["reason"] = reason
        row["skip_kind"] = kind or reason
        return row

    if _is_auction(listing):
        return skip("auction")
    if not current or float(current) <= MIN_PRICE:
        return skip("already at the minimum price", "at the $0.99 minimum")
    current = float(current)

    sitting = days_at_price(listing, now)
    row["days_at_price"] = round(sitting, 1) if sitting is not None else None
    if sitting is None:
        return skip("listing date unknown", "listing date unknown")
    if sitting < stale_days:
        return skip("unsold {:.0f} days - not sitting yet".format(sitting), "not sitting yet")

    repriced = listing.get("repriced_days_ago")
    if repriced is not None and repriced < cooldown_days:
        return skip("repriced {:.0f} day(s) ago".format(repriced), "repriced recently")

    comp_value = (value or {}).get("price")
    if comp_value:
        floor = float(comp_value) * floor_ratio
        floor_note = "{:.0f}% of sold comps ${:,.2f}".format(floor_ratio * 100, comp_value)
    else:
        floor = current * floor_ratio
        floor_note = "{:.0f}% of current price (no sold comps)".format(floor_ratio * 100)
    floor = round(max(floor, MIN_PRICE), 2)
    row["floor"] = floor

    found = comparables(listing, competitors or [])
    row["comparables"] = len(found)
    if found:
        cheapest = found[0]
        row["cheapest_comparable"] = cheapest["price"]
        row["comparable_url"] = cheapest.get("url", "")
        row["comparable_title"] = cheapest.get("title", "")
        if cheapest["price"] > current:
            return skip("already the cheapest live copy (next ${:,.2f})".format(
                cheapest["price"]), "already the cheapest live copy")
        target = just_under(cheapest["price"])
        row["basis"] = "competitor"
        why = "cheapest comparable live listing is ${:,.2f}".format(cheapest["price"])
    else:
        target = stale_cut_price(current, max_cut_pct)
        row["basis"] = "stale cut"
        why = "no comparable live listing - standard {:.0f}% stale cut".format(max_cut_pct)

    capped_at = round(current * (1 - max_cut_pct / 100.0), 2)
    if target < capped_at:
        target = capped_at
        why += "; capped at {:.0f}% this week".format(max_cut_pct)
    if target < floor:
        target = floor
        why += "; held at floor ({})".format(floor_note)
    target = round(max(target, MIN_PRICE), 2)

    if target >= current:
        return skip("floor ${:,.2f} ({}) leaves no room to cut".format(floor, floor_note)
                    if floor >= current else "no cut needed", "floor leaves no room to cut")

    row.update(
        action="markdown",
        target=target,
        cut=round(current - target, 2),
        cut_pct=round((1 - target / current) * 100, 1),
        reason="unsold {:.0f} days at ${:,.2f}: {}".format(sitting, current, why),
        ticked=True,
    )

    holds = []
    if current >= review_from:
        holds.append("priced ${:,.0f}+ - check before cutting".format(review_from))
    if (value or {}).get("needs_review"):
        reasons = "; ".join((value or {}).get("review_reasons") or []) or "low confidence"
        holds.append("pricing needs review: " + reasons)
    if holds:
        row["ticked"] = False
        row["untick_reason"] = "; ".join(holds)
    return row


def build_plan(listings: List[Dict[str, Any]], values: Dict[str, Optional[Dict[str, Any]]],
               competitors: Dict[str, List[Dict[str, Any]]], **rules) -> Dict[str, Any]:
    """The whole plan: markdown rows (biggest cut first) plus skip counts by reason.

    `values` and `competitors` are keyed by row_key(listing).
    """
    rows, skipped = [], {}
    for listing in listings:
        key = row_key(listing)
        row = plan_row(listing, values.get(key), competitors.get(key), **rules)
        if row["action"] == "markdown":
            rows.append(row)
        else:
            label = row.get("skip_kind") or row["reason"]
            skipped[label] = skipped.get(label, 0) + 1
    rows.sort(key=lambda r: (not r["ticked"], -r["cut"]))
    return {
        "rows": rows,
        "skipped": skipped,
        "total_cut": round(sum(r["cut"] for r in rows), 2),
        "ticked_cut": round(sum(r["cut"] for r in rows if r["ticked"]), 2),
    }


def is_candidate(listing: Dict[str, Any], stale_days: float = 14, cooldown_days: float = 7,
                 now: Optional[datetime] = None) -> bool:
    """Cheap pre-check so the slow lookups only run for listings that could be cut."""
    if _is_auction(listing) or not listing.get("price"):
        return False
    if float(listing["price"]) <= MIN_PRICE:
        return False
    sitting = days_at_price(listing, now)
    if sitting is None or sitting < stale_days:
        return False
    repriced = listing.get("repriced_days_ago")
    return repriced is None or repriced >= cooldown_days


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
