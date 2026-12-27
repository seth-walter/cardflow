"""Building, saving and applying the daily markdown plan (rules in core/markdowns.py).

Lookups are kept cheap on purpose, because this runs every day over every sitting
listing:

- Sold-comp value comes from your own past sales and the sold-comp DISK CACHES only.
  The free plan allows 100 requests a month; a daily job must never spend them.
- Competing live listings come from eBay's Browse API (free, generous daily limit).

Nothing here changes a live listing except apply_markdowns(), which the Markdowns page
calls when you press Approve.
"""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from config import settings
from core.listing_builder import build_comp_query
from core.markdowns import build_plan, is_candidate, row_key
from core.reprice import card_data_from_listing
from core.reprice_history import days_since, lookup as reprice_lookup, record as record_reprice

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
PLAN_PATH = os.path.join(DATA_DIR, "markdown_plan.json")
LOG_PATH = os.path.join(DATA_DIR, "markdown_log.json")
STAMP = "%Y-%m-%dT%H:%M:%S"
LOG_KEEP = 500

_lock = threading.Lock()


def rules() -> Dict[str, float]:
    return {
        "stale_days": settings.MARKDOWN_STALE_DAYS,
        "max_cut_pct": settings.MARKDOWN_MAX_CUT_PCT,
        "floor_ratio": settings.MARKDOWN_FLOOR_RATIO,
        "cooldown_days": settings.MARKDOWN_COOLDOWN_DAYS,
        "review_from": settings.MARKDOWN_REVIEW_FROM,
    }


# ---------------------------------------------------------------- inputs

def cached_sold_value(card_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Sold-comp quote from the Apify or sold-comps.com disk cache, never the API."""
    from services import apify_comps, soldcomps
    from services.price_sources import _quote, essential_name_terms

    query = build_comp_query(card_data)
    if not query.strip():
        return None
    summary = apify_comps.cached_summary(query, essential_name_terms(card_data),
                                         settings.MARKDOWN_COMP_MAX_AGE_DAYS)
    if summary:
        return _quote("apify (cached {})".format(summary["fetched_at"][:10]), "sold",
                      summary["price"], low=summary.get("low"), high=summary.get("high"),
                      count=summary.get("count"),
                      detail="{} eBay sale(s)".format(summary.get("count")))
    entry = soldcomps._load_cache().get(
        "{}|{}d".format(query.strip().lower(), settings.SOLDCOMPS_DAYS))
    if not entry:
        return None
    try:
        fetched = datetime.strptime(entry["fetched_at"], STAMP)
    except (KeyError, TypeError, ValueError):
        return None
    if datetime.utcnow() - fetched > timedelta(days=settings.MARKDOWN_COMP_MAX_AGE_DAYS):
        return None

    summary = (soldcomps.summarise(entry["items"], query, essential_name_terms(card_data))
               if entry.get("items") else entry.get("summary"))
    if not summary or not summary.get("price"):
        return None
    return _quote("soldcomps (cached {})".format(entry["fetched_at"][:10]), "sold",
                  summary["price"], low=summary.get("low"), high=summary.get("high"),
                  count=summary.get("count"),
                  detail="{} eBay sale(s)".format(summary.get("count")))


def sold_value(listing: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What the card has been selling for, from free sources only. None if unknown."""
    from services.price_sources import own_sales
    from services.pricing_service import score_quote

    card_data = card_data_from_listing(listing)
    quote = None
    for source in (own_sales, cached_sold_value):
        try:
            quote = source(card_data)
        except Exception:
            quote = None
        if quote:
            break
    if not quote:
        return None
    quote = score_quote(quote)
    return {
        "price": quote["price"],
        "source": quote["source"],
        "detail": quote.get("detail", ""),
        "count": quote.get("count"),
        "needs_review": bool(quote.get("needs_review")),
        "review_reasons": quote.get("review_reasons", []),
    }


def live_competitors(listing: Dict[str, Any], limit: int = 50) -> List[Dict[str, Any]]:
    """Fixed-price listings currently live on eBay for this card's search."""
    from services.ebay_browse import ebay_browse_search

    query = build_comp_query(card_data_from_listing(listing))
    if not query.strip():
        return []
    out = []
    for item in ebay_browse_search(query, limit=limit):
        options = item.get("buyingOptions") or []
        if options and "FIXED_PRICE" not in options:
            continue
        item_id = item.get("legacyItemId") or str(item.get("itemId", "")).split("|")[1:2]
        if isinstance(item_id, list):
            item_id = item_id[0] if item_id else ""
        out.append({
            "item_id": str(item_id),
            "title": item.get("title", ""),
            "price": (item.get("price") or {}).get("value"),
            "url": item.get("itemWebUrl", ""),
            "seller": (item.get("seller") or {}).get("username", ""),
        })
    return out


def card_listings_only(listings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    from core.batch_processor import NON_SPORT_CATEGORY, SPORTS_CATEGORY, TCG_CATEGORY
    cards = {SPORTS_CATEGORY[0], NON_SPORT_CATEGORY[0], TCG_CATEGORY[0]}
    return [row for row in listings if row.get("category_id") in cards]


# ------------------------------------------------------------------ build

def build(listings: Optional[List[Dict[str, Any]]] = None, workers: int = 6,
          on_progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """Load live listings (unless given), look up what is needed, return the plan."""
    say = on_progress or (lambda message: None)
    if listings is None:
        from services.ebay_listings import fetch_active_listings
        say("Loading live listings...")
        listings = fetch_active_listings(workers=workers)
    total_live = len(listings)
    listings = card_listings_only(listings)

    for listing in listings:
        listing["repriced_days_ago"] = days_since(row_key(listing))

    the_rules = rules()
    candidates = [l for l in listings if is_candidate(
        l, the_rules["stale_days"], the_rules["cooldown_days"])]
    say("{} card listing(s), {} sitting {}+ days. Looking up comps...".format(
        len(listings), len(candidates), the_rules["stale_days"]))

    values: Dict[str, Any] = {}
    competitors: Dict[str, Any] = {}
    errors: List[str] = []

    def look_up(listing):
        key = row_key(listing)
        try:
            found = live_competitors(listing)
        except Exception as exc:
            found = []
            errors.append("{}: {}".format(listing.get("title", "")[:40], exc))
        return key, sold_value(listing), found

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, (key, value, found) in enumerate(pool.map(look_up, candidates), start=1):
            values[key] = value
            competitors[key] = found
            if index % 10 == 0:
                say("Looked up {}/{}".format(index, len(candidates)))

    plan = build_plan(listings, values, competitors, **the_rules)
    plan.update(
        built_at=datetime.utcnow().strftime(STAMP),
        live_listings=total_live,
        card_listings=len(listings),
        candidates=len(candidates),
        rules=the_rules,
        lookup_errors=errors[:20],
    )
    return plan


def save_plan(plan: Dict[str, Any], path: Optional[str] = None) -> None:
    path = path or PLAN_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(plan, handle, indent=2)
    os.replace(temp, path)


def load_plan(path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    path = path or PLAN_PATH
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def plan_age_hours(plan: Dict[str, Any]) -> Optional[float]:
    try:
        built = datetime.strptime(plan["built_at"], STAMP)
    except (KeyError, TypeError, ValueError):
        return None
    return (datetime.utcnow() - built).total_seconds() / 3600


# ------------------------------------------------------------------ apply

def load_log(path: Optional[str] = None) -> List[Dict[str, Any]]:
    path = path or LOG_PATH
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _append_log(entries: List[Dict[str, Any]], path: Optional[str] = None) -> None:
    path = path or LOG_PATH
    with _lock:
        log = (load_log(path) + entries)[-LOG_KEEP:]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(log, handle, indent=2)


def _changed_since_plan(row: Dict[str, Any], built_at: str) -> bool:
    """True when the listing was repriced after the plan was built (stale row)."""
    entry = reprice_lookup(row["key"])
    return bool(entry and entry.get("updated_at", "") > (built_at or ""))


def _push_price(row: Dict[str, Any], new_price: float, update=None, revise=None) -> str:
    """Send one price to eBay the same way the Repricer does. Returns a note or ''."""
    if update is None or revise is None:
        from services.ebay_listings import update_offer_price
        from services.ebay_offers import suggested_min_offer
        from services.ebay_trading import revise_listing_price

        def update(offer_id, price):
            return update_offer_price(offer_id, price,
                                      min_offer_price=suggested_min_offer(price),
                                      keep_existing_ratio=False)
        revise = revise_listing_price

    if not row.get("offer_id"):
        # Listed outside CardFlow: no Inventory offer, so the legacy Trading API.
        revise(row["listing_id"], new_price)
        return ""
    try:
        update(row["offer_id"], new_price)
        return ""
    except Exception as exc:
        # Same rule as the Repricer: an eBay 5xx on the offer read can still be done
        # through Trading; a 4xx is eBay refusing the change, so it is not retried.
        if row.get("listing_id") and "Client Error" not in str(exc):
            revise(row["listing_id"], new_price)
            return "Inventory API failed ({}); updated through the legacy API".format(exc)
        raise


def apply_markdowns(plan: Dict[str, Any], keys: List[str], prices: Optional[Dict[str, float]] = None,
                    update=None, revise=None, save: bool = True) -> List[Dict[str, Any]]:
    """Apply the chosen rows of the plan. The only function here that changes eBay.

    `prices` overrides a row's target (the page lets you edit it, but never upward of
    the current price). Each applied row is recorded in reprice history (which starts
    its cooldown and sitting clock again), marked applied in the plan, and logged.
    """
    prices = prices or {}
    by_key = {row["key"]: row for row in plan.get("rows", [])}
    results, log = [], []
    now = datetime.utcnow().strftime(STAMP)

    for key in keys:
        row = by_key.get(key)
        if not row:
            continue
        old = float(row["current"])
        new = round(float(prices.get(key, row["target"])), 2)
        result = {"key": key, "title": row["title"], "old": old, "new": new,
                  "ok": False, "note": "", "error": ""}

        if row.get("applied_at"):
            result["error"] = "already applied {}".format(row["applied_at"])
        elif new >= old:
            result["error"] = "new price ${:,.2f} is not below ${:,.2f}".format(new, old)
        elif new < 0.99:
            result["error"] = "below the $0.99 minimum"
        elif _changed_since_plan(row, plan.get("built_at", "")):
            result["error"] = "repriced since this plan was built - rebuild the plan"
        else:
            try:
                result["note"] = _push_price(row, new, update, revise)
                result["ok"] = True
            except Exception as exc:
                result["error"] = str(exc)

        if result["ok"]:
            record_reprice(key, new, title=row["title"], previous_price=old)
            row["applied_at"] = now
            row["applied_price"] = new
        results.append(result)
        log.append(dict(result, at=now))

    if log and save:
        _append_log(log)
        save_plan(plan)
    return results
