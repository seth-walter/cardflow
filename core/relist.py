"""Putting ended auctions back up with changes that help them sell.

An auction that ended with no bids was priced or timed wrong for the people who saw
it; one whose buyer never paid had a real bidder. So by default a no-bid card opens
lower next time and an unpaid card keeps its opening bid. Either can also get a
different length, a chosen end day and time, and a rebuilt title.

Only listings this app made through the Inventory API can be relisted here. When one
ends, its offer drops back to UNPUBLISHED with the same SKU, photos and item specifics,
so relisting is update-the-offer then publish it. A listing made in Seller Hub has no
offer here and is relisted there.
"""

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytz

from config import settings
from core.reprice import card_data_from_listing
from services.ebay_auction import DURATIONS, price_point, publish_offer
from services.ebay_auth import ebay_request
from services.ebay_ended import REASON_NO_BIDS
from services.ebay_offers import get_fulfillment_policy_id

OFFER_URL = "https://api.ebay.com/sell/inventory/v1/offer"
INVENTORY_URL = "https://api.ebay.com/sell/inventory/v1/inventory_item"
EASTERN = pytz.timezone("America/New_York")
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
# eBay needs a scheduled start to be a little way off.
MIN_LEAD = timedelta(minutes=20)

# Details a rebuilt title must not lose: the print run, the card number, rookie and
# auto flags, and a grade. Item specifics can be thinner than the title the scan made.
KEEP_TOKENS = (r"/\d+\b", r"#\S+", r"\bRC\b", r"\bAuto\b", r"\b(PSA|BGS|SGC|CGC|TAG)\s*\d")

_history_lock = threading.Lock()


def _json(response) -> Dict[str, Any]:
    return response.json() if response is not None and response.text else {}


# ---------------------------------------------------------------- history

def load_history() -> Dict[str, List[Dict[str, Any]]]:
    try:
        with open(settings.RELIST_HISTORY_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def record_relist(sku: str, entry: Dict[str, Any]) -> None:
    with _history_lock:
        data = load_history()
        data.setdefault(sku, []).append(entry)
        path = Path(settings.RELIST_HISTORY_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)


def times_relisted(sku: str, history: Optional[Dict[str, Any]] = None) -> int:
    history = load_history() if history is None else history
    return len(history.get(sku) or [])


# ---------------------------------------------------------------- planning

def cut_start_price(old_start: Optional[float], cut_pct: float) -> float:
    """The next opening bid: `cut_pct` lower, on a .99 ending, never under the floor.

    Rounding to .99 can undo a small cut ($1.99 less 20% rounds back to $1.99), so the
    result is forced at least a dollar lower, or down to the floor.
    """
    floor = round(settings.AUCTION_MIN_START, 2)
    if not old_start or old_start <= floor:
        return floor
    if cut_pct <= 0:
        return round(old_start, 2)
    new = price_point(old_start * (1 - cut_pct / 100.0))
    if new >= old_start:
        new = round(old_start - 1.0, 2)
    return max(new, floor)


def duration_days(duration: str) -> int:
    return int(str(duration).replace("DAYS_", "") or 7)


def schedule_start(duration: str, weekday: int, hour: int, minute: int,
                   now: Optional[datetime] = None) -> datetime:
    """When to start an auction so it ends on `weekday` at hour:minute Eastern.

    The soonest such end whose start is still far enough ahead for eBay to schedule.
    Returned in UTC.
    """
    now = now or datetime.now(timezone.utc)
    length = timedelta(days=duration_days(duration))
    local_now = now.astimezone(EASTERN)
    for days_ahead in range(0, 21):
        day = (local_now + timedelta(days=days_ahead)).date()
        if day.weekday() != weekday:
            continue
        end = EASTERN.localize(datetime(day.year, day.month, day.day, hour, minute))
        start = end - length
        if start.astimezone(timezone.utc) >= now + MIN_LEAD:
            return start.astimezone(timezone.utc)
    raise ValueError("could not find an end time in the next three weeks")


def _words(title: str) -> set:
    return {w for w in re.findall(r"[a-z0-9/#.'-]+", (title or "").lower())}


def rebuilt_title(item: Dict[str, Any], old_title: str,
                  card_data: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """A fresh title from today's title builder, unless it loses anything.

    Returns {"title", "note"}. Built from the card's scan data when CardFlow still has
    it, otherwise from the listing's item specifics. Item specifics are thinner than
    the scan (they say "Refractor" where the title says "Gold /50", and can carry the
    wrong year), so a rebuilt title is only used when it keeps every word of the old
    one: it may add and reorder, never drop or change.
    """
    from services.openai_service import build_seo_title  # heavy import, only when used

    if not card_data:
        product = item.get("product") or {}
        listing = {"title": old_title, "aspects": product.get("aspects") or {}}
        card_data = card_data_from_listing(listing)
        card_data.pop("comp_query_override", None)
    try:
        title = build_seo_title(card_data, {}).strip()
    except Exception as exc:
        return {"title": old_title, "note": "kept: could not rebuild ({})".format(exc)}
    if not title:
        return {"title": old_title, "note": "kept: item specifics too thin"}
    lost = [pattern for pattern in KEEP_TOKENS
            if re.search(pattern, old_title, re.I) and not re.search(pattern, title, re.I)]
    if lost or not _words(old_title) <= _words(title):
        return {"title": old_title, "note": "title kept (rebuild would drop words)"}
    if title == old_title:
        return {"title": old_title, "note": "unchanged"}
    return {"title": title, "note": "rebuilt"}


def plan_relist(row: Dict[str, Any], cut_pct: float = 0.0, duration: str = "",
                end_at: Optional[Dict[str, int]] = None, refresh_title: bool = False,
                now: Optional[datetime] = None) -> Dict[str, Any]:
    """What a relist of one ended auction will change. Pure: no eBay calls.

    `row` needs "offer" (the current offer) and, for a title refresh, "item" (the
    inventory item). `end_at` is {"weekday", "hour", "minute"} in Eastern time.
    The price cut applies to no-bid auctions only; an unpaid one had a real bidder.
    """
    offer = row.get("offer") or {}
    pricing = (offer.get("pricingSummary") or {}).get("auctionStartPrice") or {}
    try:
        old_start = float(pricing.get("value"))
    except (TypeError, ValueError):
        old_start = row.get("start_price")

    no_bids = row.get("reason") == REASON_NO_BIDS
    new_start = cut_start_price(old_start, cut_pct if no_bids else 0)

    old_duration = offer.get("listingDuration") or settings.AUCTION_DURATION
    new_duration = duration if duration in DURATIONS else old_duration

    notes = []
    if no_bids and cut_pct > 0 and old_start and new_start >= old_start:
        notes.append("already at your ${:.2f} floor".format(settings.AUCTION_MIN_START))
    if not no_bids:
        notes.append("buyer didn't pay - opening bid kept")

    start_at = None
    if end_at:
        start_at = schedule_start(new_duration, end_at["weekday"], end_at["hour"],
                                  end_at["minute"], now)

    old_title = row.get("title") or ((row.get("item") or {}).get("product") or {}).get("title", "")
    title, title_note = old_title, ""
    if refresh_title and row.get("item"):
        rebuilt = rebuilt_title(row["item"], old_title, row.get("card_data"))
        title, title_note = rebuilt["title"], rebuilt["note"]

    # Shipping can only be raised before the first bid, so if the new opener alone
    # crosses the boxed line, or the card already listed boxed, it lists boxed.
    old_policy = (offer.get("listingPolicies") or {}).get("fulfillmentPolicyId", "")
    boxed_policy = settings.EBAY_FULFILLMENT_POLICY_ID_OVER_20
    if old_policy == boxed_policy:
        policy = boxed_policy
    else:
        policy = get_fulfillment_policy_id(new_start, "AUCTION") if new_start else old_policy

    return {
        "sku": row.get("sku", ""),
        "offer_id": offer.get("offerId", ""),
        "old_start": old_start,
        "new_start": new_start,
        "old_duration": old_duration,
        "duration": new_duration,
        "start_at": start_at,
        "old_title": old_title,
        "title": title,
        "title_note": title_note,
        "policy": policy,
        "boxed": policy == boxed_policy,
        "notes": notes,
    }


# ---------------------------------------------------------------- eBay reads

def fetch_offer(sku: str) -> Optional[Dict[str, Any]]:
    """The auction offer for a SKU, or None for a listing made outside this app."""
    try:
        offers = _json(ebay_request("GET", OFFER_URL, params={"sku": sku}, timeout=30)).get("offers", [])
    except Exception:
        return None
    auctions = [o for o in offers if o.get("format") == "AUCTION"]
    return (auctions or offers or [None])[0]


def fetch_item(sku: str) -> Dict[str, Any]:
    try:
        return _json(ebay_request("GET", "{}/{}".format(INVENTORY_URL, sku), timeout=30))
    except Exception:
        return {}


def is_live(offer: Optional[Dict[str, Any]]) -> bool:
    return bool(offer) and offer.get("status") == "PUBLISHED" and \
        (offer.get("listing") or {}).get("listingStatus") == "ACTIVE"


# ---------------------------------------------------------------- eBay writes

def _put_item(sku: str, item: Dict[str, Any]) -> None:
    body = {k: v for k, v in item.items() if k not in ("sku", "groupIds", "inventoryItemGroupKeys")}
    ebay_request("PUT", "{}/{}".format(INVENTORY_URL, sku),
                 headers={"Content-Type": "application/json", "Content-Language": "en-US"},
                 json=body, timeout=30)


def relist(row: Dict[str, Any], plan: Dict[str, Any]) -> Dict[str, Any]:
    """Apply a plan to eBay and publish. Reads everything fresh first.

    An ended auction's offer is UNPUBLISHED, so it is updated and published as is. A
    sold-then-unpaid one may still read PUBLISHED on an ended listing; that offer is
    deleted and created again from the same body, which keeps the SKU and its photos.
    """
    sku = plan["sku"]
    steps = []
    offer = fetch_offer(sku)
    if not offer:
        raise RuntimeError("not a CardFlow listing - relist it in Seller Hub")
    if is_live(offer):
        raise RuntimeError("already live again (listing {})".format(
            (offer.get("listing") or {}).get("listingId", "")))

    item = fetch_item(sku)
    if not item:
        raise RuntimeError("its inventory item could not be read")
    item_changed = False
    availability = item.setdefault("availability", {}).setdefault("shipToLocationAvailability", {})
    if int(availability.get("quantity") or 0) < 1:
        availability["quantity"] = 1
        item_changed = True
        steps.append("set quantity back to 1")
    if plan["title"] and plan["title"] != (item.get("product") or {}).get("title"):
        item.setdefault("product", {})["title"] = plan["title"][:80]
        item_changed = True
        steps.append("new title")
    # Calculated shipping quotes the parcel, so a boxed policy needs the box size, and
    # eBay Standard Envelope needs the envelope's LETTER package type.
    from services.ebay_inventory import get_package_details, same_package
    package = get_package_details(999 if plan["boxed"] else 0, "AUCTION")
    current = item.get("packageWeightAndSize") or {}
    ours = plan["policy"] in (settings.EBAY_FULFILLMENT_POLICY_ID_UNDER_20,
                              settings.EBAY_FULFILLMENT_POLICY_ID_OVER_20)
    if ours and not same_package(current, package):
        base = {k: v for k, v in current.items() if k != "packageType"}
        item["packageWeightAndSize"] = dict(base, **package)
        item_changed = True
    if item_changed:
        _put_item(sku, item)

    body = {k: v for k, v in offer.items() if k not in ("offerId", "listing", "status")}
    body.setdefault("pricingSummary", {})["auctionStartPrice"] = {
        "value": "{:.2f}".format(plan["new_start"]), "currency": "USD"}
    body["listingDuration"] = plan["duration"]
    body.setdefault("listingPolicies", {})["fulfillmentPolicyId"] = plan["policy"]
    body.pop("listingStartDate", None)
    if plan.get("start_at"):
        body["listingStartDate"] = plan["start_at"].strftime("%Y-%m-%dT%H:%M:%S.000Z")

    headers = {"Content-Type": "application/json", "Content-Language": "en-US"}
    offer_id = offer["offerId"]
    if offer.get("status") == "UNPUBLISHED":
        ebay_request("PUT", "{}/{}".format(OFFER_URL, offer_id), headers=headers,
                     json=body, timeout=30)
        steps.append("updated the offer")
    else:
        ebay_request("DELETE", "{}/{}".format(OFFER_URL, offer_id), timeout=30)
        created = _json(ebay_request("POST", OFFER_URL, headers=headers, json=body, timeout=30))
        if not created.get("offerId"):
            raise RuntimeError("the old offer was removed but a new one was not created: "
                               "{}".format(created))
        offer_id = created["offerId"]
        steps.append("recreated the offer")

    published = publish_offer(offer_id)
    listing_id = published.get("listingId", "")
    steps.append("published listing {}".format(listing_id))

    record_relist(sku, {
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reason": row.get("reason", ""),
        "ended_listing_id": row.get("listing_id", ""),
        "listing_id": listing_id,
        "offer_id": offer_id,
        "from_start": plan["old_start"],
        "to_start": plan["new_start"],
        "duration": plan["duration"],
        "starts": plan["start_at"].isoformat() if plan.get("start_at") else "now",
        "title_changed": plan["title"] != plan["old_title"],
    })
    return {"sku": sku, "listing_id": listing_id, "offer_id": offer_id, "steps": steps}


# ---------------------------------------------------------------- loading

def saved_card_data() -> Dict[str, Dict[str, Any]]:
    """SKU -> scan data for cards still in CardFlow's saved session."""
    try:
        with open(settings.SESSION_STATE_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    cards = data.get("cards", []) if isinstance(data, dict) else data
    return {c["sku"]: c["card_data"] for c in cards
            if isinstance(c, dict) and c.get("sku") and c.get("card_data")}


def load_candidates(days: Optional[int] = None, workers: int = 6) -> Dict[str, Any]:
    """Ended auctions worth relisting, each with its current offer and inventory item.

    Returns {"rows": relistable here, "outside": made in Seller Hub, "live_again": how
    many have already gone back up}. One row per SKU, the newest ending.
    """
    from concurrent.futures import ThreadPoolExecutor
    from services.ebay_ended import fetch_relist_candidates

    seen, unique = set(), []
    for row in fetch_relist_candidates(days):
        key = row.get("sku") or "item" + row.get("listing_id", "")
        if key not in seen:
            seen.add(key)
            unique.append(row)

    def enrich(row):
        if row.get("sku"):
            row["offer"] = fetch_offer(row["sku"])
            if row["offer"] and not is_live(row["offer"]):
                row["item"] = fetch_item(row["sku"])
        return row

    with ThreadPoolExecutor(max_workers=workers) as pool:
        enriched = list(pool.map(enrich, unique))

    history = load_history()
    scans = saved_card_data()
    rows, outside, live_again = [], [], 0
    for row in enriched:
        if not row.get("offer"):
            outside.append(row)
        elif is_live(row["offer"]):
            live_again += 1
        else:
            row["times_relisted"] = times_relisted(row["sku"], history)
            if row["sku"] in scans:
                row["card_data"] = scans[row["sku"]]
            rows.append(row)
    return {"rows": rows, "outside": outside, "live_again": live_again}


def load_ship_boxed(days: int = 14, workers: int = 6) -> List[Dict[str, Any]]:
    """Sales over the envelope limit that were listed on envelope shipping.

    The listing's own shipping policy decides it when CardFlow made the listing;
    otherwise what the buyer paid for shipping does.
    """
    from concurrent.futures import ThreadPoolExecutor
    from services.ebay_ended import fetch_sales_over_envelope, needs_boxed

    envelope_policy = settings.EBAY_FULFILLMENT_POLICY_ID_UNDER_20

    def check(row):
        offer = fetch_offer(row["sku"]) if row.get("sku") else None
        policy = ((offer or {}).get("listingPolicies") or {}).get("fulfillmentPolicyId")
        envelope = (policy == envelope_policy) if policy and envelope_policy else None
        return row if needs_boxed(row, envelope) else None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return [row for row in pool.map(check, fetch_sales_over_envelope(days)) if row]
