"""Suggesting a fresh price for a listing that is already live.

The listing's own item specifics are turned back into the card data the pricing layer
expects, so a live listing is priced exactly the way a freshly scanned card is - same
sources, same confidence rules, same review flag.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from statistics import median
from typing import Any, Dict, List, Optional

from config import settings
from core.listing_builder import build_comp_query
from core.reprice_history import days_since
from services import compsapi, price_sources, soldcomps
from services.pricing_service import get_price_estimate

# eBay aspect -> the card_data field the pricing layer reads.
ASPECT_MAP = {
    "Player/Athlete": "player_athlete",
    "Character": "character",
    "Franchise": "franchise",
    "Card Name": "card_name",
    "Set": "set",
    "Card Number": "card_number",
    "Manufacturer": "brand",
    "Year Manufactured": "year",
    "Season": "season",
    "Sport": "sport",
    "League": "league",
    "Team": "team",
    "Parallel/Variety": "variant",
    "Features": "features",
    "Rarity": "rarity",
    "Finish": "finish",
    "Grade": "grade",
    "Professional Grader": "grader",
    "Card Condition": "condition_estimate",
    "Game": "game",
}

TYPE_TO_CATEGORY = {
    "sports trading card": "sports",
    "non-sport trading card": "other",
    "collectible card game": "pokemon",
}

MIN_USEFUL_FIELDS = 3


def first(values) -> str:
    if isinstance(values, list):
        return str(values[0]).strip() if values else ""
    return str(values or "").strip()


def card_data_from_listing(listing: Dict[str, Any]) -> Dict[str, Any]:
    """Rebuild pricing input from a live listing's item specifics.

    Falls back to the listing title as the comp query when the specifics are too thin
    to build a sensible search from.
    """
    aspects = listing.get("aspects") or {}
    card_data: Dict[str, Any] = {}

    for aspect, field in ASPECT_MAP.items():
        value = first(aspects.get(aspect))
        if value:
            card_data[field] = value

    card_type = first(aspects.get("Type")).lower()
    card_data["card_category"] = TYPE_TO_CATEGORY.get(card_type, "")

    if card_data["card_category"] == "pokemon" and not card_data.get("game"):
        card_data["game"] = "Pokemon TCG"

    card_data["is_graded"] = first(aspects.get("Graded")).lower() == "yes"

    if card_data.get("season") and not card_data.get("year"):
        card_data["year"] = card_data["season"]

    # Always search on the listing title. Item specifics record "Refractor" where the
    # title says "True Gold /50", and that one phrase is the difference between a $500
    # card and a $12 one.
    card_data["comp_query_override"] = listing.get("title", "")

    card_data["existing_listing"] = True

    return card_data


def pick_paid_searches(listings: List[Dict[str, Any]], min_price: float,
                       cooldown_days: float = 0) -> Dict[str, Any]:
    """Which live listings get a paid sold search, and how many searches that takes.

    Skips cards under `min_price` and ones repriced within `cooldown_days` (the Repricer
    hides those anyway). Ones searched in the last week are picked but cost nothing.
    """
    keys, searches = set(), set()
    for listing in listings:
        if float(listing.get("price") or 0) < min_price:
            continue
        key = listing_key(listing)
        repriced = days_since(key)
        if cooldown_days and repriced is not None and repriced < cooldown_days:
            continue
        keys.add(key)
        query = build_comp_query(card_data_from_listing(listing))
        searched = compsapi.answered if settings.COMPSAPI_KEY else soldcomps.saved
        if not searched(query):
            searches.add(query.strip().lower())
    return {"keys": keys, "searches": len(searches)}


def listing_key(listing: Dict[str, Any]) -> str:
    return listing.get("offer_id") or "item" + str(listing.get("listing_id", ""))


def _exact_or_keep(price_data: Dict[str, Any], card_data: Dict[str, Any],
                   current) -> Dict[str, Any]:
    """With no sold price, only live copies of this exact card may move a live listing.

    The general asking-price search loosens until something matches, which for a
    numbered card is usually a cheaper version. Without a real match the price stays.
    """
    if price_data.get("basis") == "sold" or not current:
        return price_data
    try:
        asks = price_sources.matching_asks(build_comp_query(card_data))
    except Exception:
        asks = []
    if len(asks) >= settings.CHEAP_ASKS_MIN:
        return dict(price_data, estimated_price=round(
                        median(asks) * settings.ASK_TO_SOLD_FACTOR, 2),
                    low=min(asks), high=max(asks), count=len(asks),
                    detail="{} live copies of this card".format(len(asks)))
    return dict(price_data, source="kept", basis="none", estimated_price=float(current),
                low=None, high=None, count=0, needs_review=True,
                review_reasons=["no saved sales, and too few live copies of this exact card"],
                detail="current price kept: nothing to compare with")


def suggest_for_listing(listing: Dict[str, Any], paid: bool = False) -> Dict[str, Any]:
    """Current price against a newly computed one, with the reasoning attached.

    Uses saved sales and free asking prices only, unless `paid`.
    """
    card_data = card_data_from_listing(listing)
    card_data["paid_search"] = paid

    try:
        price_data = _exact_or_keep(get_price_estimate(card_data), card_data,
                                    listing.get("price"))
    except Exception as exc:
        return dict(listing, error=str(exc), suggested=None, delta=None, delta_pct=None)

    suggested = float(price_data["estimated_price"])
    current = listing.get("price")

    delta = delta_pct = None
    if current:
        delta = round(suggested - float(current), 2)
        delta_pct = round((suggested / float(current) - 1) * 100, 1)

    return dict(
        listing,
        repriced_days_ago=days_since(listing_key(listing)),
        card_data=card_data,
        price_data=price_data,
        suggested=suggested,
        delta=delta,
        delta_pct=delta_pct,
        basis=price_data.get("basis"),
        confidence=price_data.get("confidence"),
        needs_review=bool(price_data.get("needs_review")),
        review_reasons=price_data.get("review_reasons", []),
        detail=price_data.get("detail", ""),
        error="",
    )


def suggest_for_listings(listings: List[Dict[str, Any]], workers: int = 6,
                         on_progress=None, paid_keys=()) -> List[Dict[str, Any]]:
    """Price a batch of listings in parallel. Only `paid_keys` may use paid searches."""
    results: List[Dict[str, Any]] = []
    total = len(listings)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, row in enumerate(pool.map(
                lambda row: suggest_for_listing(row, listing_key(row) in paid_keys),
                listings), start=1):
            results.append(row)
            if on_progress:
                on_progress(index, total)

    return results


def _parse_time(text: str) -> Optional[datetime]:
    try:
        return datetime.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def days_listed(row: Dict[str, Any], now: Optional[datetime] = None) -> Optional[float]:
    """Days since the listing went live, or None when eBay did not say."""
    started = _parse_time(row.get("start_time") or "")
    if not started:
        return None
    now = now or datetime.now(timezone.utc)
    return max(0.0, (now - started).total_seconds() / 86400)


def days_at_price(row: Dict[str, Any], now: Optional[datetime] = None) -> Optional[float]:
    """How long the card has sat unsold at its CURRENT price.

    A reprice restarts the clock: the new price deserves its own chance to sell.
    """
    listed = days_listed(row, now)
    repriced = row.get("repriced_days_ago")
    if listed is None:
        return repriced
    if repriced is None:
        return listed
    return min(listed, repriced)


def stale_cut_price(current: float, cut_pct: float) -> float:
    """`cut_pct` off the current price, on a .99 ending, and always actually lower."""
    target = float(current) * (1 - float(cut_pct) / 100)
    whole = int(target + 0.5)
    price = round(whole - 0.01, 2) if whole >= 2 else round(target, 2)
    if price >= current:
        price = round(target, 2)
    return max(0.99, price)


def apply_staleness(rows: List[Dict[str, Any]], stale_days: float, cut_pct: float,
                    auction_after_days: float,
                    now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Re-decide each suggestion with how long the card has gone unsold in mind.

    Comps describe the market in general; a listing that has sat for weeks describes the
    market for THIS card at THIS price, and that wins. So:

    - Sitting (unsold `stale_days`+ at this price): never raised. Cut by `cut_pct`, or
      to the comp price when comps say go lower still. Past `auction_after_days` it is
      also flagged as an auction candidate.
    - Not sitting yet: a raise is only suggested when it is backed by completed sales.
      Asking prices are what other sellers hope for, not what buyers pay, so they can
      justify a cut but never a raise.

    Returns new dicts; the comp suggestion is kept as `comp_suggested`.
    """
    out = []
    for row in rows:
        row = dict(row)
        if row.get("error") or not row.get("price") or row.get("suggested") is None:
            out.append(row)
            continue

        current = float(row["price"])
        comp = float(row.get("comp_suggested", row["suggested"]))
        sitting = days_at_price(row, now)
        listed = days_listed(row, now)
        suggested, note = comp, ""

        row.update(comp_suggested=comp, days_sitting=sitting, days_listed=listed,
                   stale=False, auction_pick=False, raise_held=False)

        if sitting is not None and sitting >= stale_days:
            row["stale"] = True
            cut = stale_cut_price(current, cut_pct)
            suggested = min(comp, cut)
            if comp > current:
                row["raise_held"] = True
                note = ("unsold {:.0f} days at ${:,.2f} - comps say ${:,.2f}, but nobody "
                        "has paid this price, so cut instead of raise").format(
                            sitting, current, comp)
            elif comp < cut:
                note = "unsold {:.0f} days and comps say ${:,.2f}".format(sitting, comp)
            else:
                note = "unsold {:.0f} days at ${:,.2f} - cut {:.0f}%".format(
                    sitting, current, cut_pct)
            if sitting >= auction_after_days:
                row["auction_pick"] = True
                note += "; {:.0f}+ days - consider an auction".format(auction_after_days)
        elif comp > current and row.get("basis") != "sold":
            row["raise_held"] = True
            suggested = current
            note = "comps from asking prices only - not enough to justify a raise"

        row["suggested"] = round(suggested, 2)
        row["delta"] = round(suggested - current, 2)
        row["delta_pct"] = round((suggested / current - 1) * 100, 1)
        row["stale_note"] = note
        out.append(row)
    return out


def movers(rows: List[Dict[str, Any]], min_change_pct: float = 10.0,
           sold_only: bool = False, cooldown_days: float = 0.0) -> List[Dict[str, Any]]:
    """Listings whose suggested price differs enough to be worth acting on.

    `cooldown_days` hides listings repriced recently. Comps move a little every week, so
    without it the same cards resurface every run and get churned for pennies. A
    sitting listing always shows (its cut may be smaller than `min_change_pct`), and
    the sold-only filter does not hide it: the cut comes from it not selling, not comps.
    """
    picked = []

    for row in rows:
        if row.get("error") or row.get("delta_pct") is None:
            continue
        stale = bool(row.get("stale"))
        if sold_only and row.get("basis") != "sold" and not stale:
            continue
        if row["delta_pct"] == 0:
            continue
        if abs(row["delta_pct"]) < min_change_pct and not stale:
            continue

        age = row.get("repriced_days_ago")
        if cooldown_days and age is not None and age < cooldown_days:
            continue

        picked.append(row)

    return sorted(picked, key=lambda r: abs(r["delta_pct"]), reverse=True)
