"""Where a price can come from, in order of how much it can be trusted.

Every source returns the same shape so the pricing service can compare them:

    {"source", "basis", "price", "low", "high", "count", "detail", "url"}

`basis` is the field that matters. "sold" means the number came from completed sales.
"ask" means it came from what sellers are currently asking, which runs high and is
labelled as an estimate everywhere it is shown.
"""

import json
import os
import re
import time
from datetime import datetime, timedelta
from statistics import median
from typing import Any, Dict, List, Optional

import requests

from config import settings
from core.listing_builder import build_comp_query, is_tcg_card
from services import compsapi as compsapi_service, soldcomps as soldcomps_service
from services.card_aspects import clean_text, is_non_sport_card
from services.ebay_browse import ebay_browse_search, summarize_comps
from services.soldcomps import GRADED, fetch_sold, percentile, tokens
from services.value_signals import value_signals

OWN_SALES_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "own_sales.json"
)

PRICECHARTING_HOST = "https://www.pricecharting.com"
SPORTSCARDSPRO_HOST = "https://www.sportscardspro.com"

# PriceCharting / SportsCardsPro return integer cents, one field per grade.
# Verify this mapping against a known card with tools/check_pricecharting.py.
GRADE_FIELDS = [
    ("10", "manual-only-price"),
    ("9.5", "box-only-price"),
    ("9", "graded-price"),
    ("8", "new-price"),
    ("7", "cib-price"),
]
UNGRADED_FIELD = "loose-price"


def _quote(source, basis, price, low=None, high=None, count=None, detail="", url=""):
    """Normalised result, or None when the source has nothing usable to say."""
    try:
        value = float(price)
    except (TypeError, ValueError):
        return None

    if value <= 0:
        return None

    return {
        "source": source,
        "basis": basis,
        "price": round(value, 2),
        "low": round(float(low), 2) if low else None,
        "high": round(float(high), 2) if high else None,
        "count": count,
        "detail": detail,
        "url": url,
    }


# ----------------------------------------------------------------- sold sources

def own_sales(card_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What this exact card actually sold for on your own account.

    The strongest comp available: same market, same photos, same seller, same shipping.
    Populated by tools/backfill_sales.py; unavailable until that has been run.
    """
    sales = _load_own_sales()
    if not sales:
        return None

    terms = [term for term in build_comp_query(card_data).lower().split() if len(term) > 2]
    if len(terms) < 3:
        return None

    needed = max(3, int(len(terms) * 0.7))
    matches = []

    for sale in sales:
        title = clean_text(sale.get("title")).lower()
        if not title:
            continue
        if sum(1 for term in terms if term in title) < needed:
            continue
        try:
            matches.append(float(sale.get("price")))
        except (TypeError, ValueError):
            continue

    if not matches:
        return None

    return _quote(
        "own_sales", "sold", median(matches),
        low=min(matches), high=max(matches), count=len(matches),
        detail="{} of your own past sale(s)".format(len(matches)),
    )


def tcgplayer_market(card_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """TCGplayer market price, which is computed from completed TCGplayer sales.

    Free: these values arrive with the PokemonTCG lookup the app already performs.
    """
    prices = card_data.get("tcgplayer_prices")
    if not isinstance(prices, dict) or not prices:
        return None

    wanted = clean_text(card_data.get("finish") or card_data.get("variant")).lower()
    wanted = wanted.replace(" ", "")

    def preference(item):
        name = item[0].lower()
        return (0 if wanted and wanted in name else 1, name)

    for variant, values in sorted(prices.items(), key=preference):
        if not isinstance(values, dict):
            continue

        market = values.get("market") or values.get("mid")
        quote = _quote(
            "tcgplayer_market", "sold", market,
            low=values.get("low"), high=values.get("high"),
            detail="TCGplayer market price ({})".format(variant),
            url=clean_text(card_data.get("tcgplayer_url")),
        )
        if quote:
            return quote

    return None




def essential_name_terms(card_data: Dict[str, Any]) -> List[str]:
    """The one word a comp must contain to be about this card.

    Sellers write names every which way - "James Harden", "Harden", "J. Harden" - so
    requiring the whole name throws away real sales. The longest word in it is the
    surname or the character, which survives nearly every spelling, and it is enough to
    keep a different player out of the comps when there are too few results to tell
    common words from distinguishing ones.
    """
    for field in ("player_athlete", "name", "card_name", "character"):
        value = clean_text(card_data.get(field))
        if not value:
            continue

        words = [word for word in re.split(r"[^A-Za-z0-9]+", value) if len(word) > 2]
        if words:
            return [max(words, key=len)]

    return []


ASKS_KEPT_SECONDS = 600
_asks_kept: Dict[str, Any] = {}   # query -> (when, prices); one card asks twice in a row


def matching_asks(query: str) -> List[float]:
    """Live asking prices whose title has every word of the search, cheapest first.

    Free. Every word is required because one missing word ("Gold", "Refractor") is the
    difference between a parallel and its base card.
    """
    kept = _asks_kept.get(query)
    if kept and time.time() - kept[0] < ASKS_KEPT_SECONDS:
        return kept[1]
    wanted = set(tokens(query))
    want_graded = bool(GRADED.search(query))
    prices = []
    for item in ebay_browse_search(query, limit=50):
        title = item.get("title") or ""
        if not wanted <= set(tokens(title)) or bool(GRADED.search(title)) != want_graded:
            continue
        try:
            prices.append(float((item.get("price") or {}).get("value")))
        except (TypeError, ValueError):
            continue
    if len(_asks_kept) > 500:
        _asks_kept.clear()
    _asks_kept[query] = (time.time(), sorted(prices))
    return sorted(prices)


def cheap_asks(card_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Settles an obviously cheap card for free, saving the paid sold search.

    Sellers ask more than cards sell for, so when nearly every live copy asks under
    CHEAP_ASKS_UNDER the card is cheap whatever the sales say, and it auctions at the
    minimum anyway. Anything that might be a hit, or might not be the card we think it
    is, always gets the full lookup. So does the Repricer, which needs a real price.
    """
    if card_data.get("existing_listing"):
        return None
    limit = settings.CHEAP_ASKS_UNDER
    query = build_comp_query(card_data)
    if (limit <= 0 or not query.strip() or card_data.get("identity_review")
            or value_signals(card_data, query)):
        return None
    prices = matching_asks(query)
    if len(prices) < settings.CHEAP_ASKS_MIN or percentile(prices, 0.75) >= limit:
        return None
    return _quote("cheap_asks", "ask", median(prices), low=percentile(prices, 0.25),
                  high=percentile(prices, 0.75), count=len(prices),
                  detail="{} live copies, most asking under ${:.0f}".format(
                      len(prices), limit))


def wants_real_offers(card_data: Dict[str, Any], query: str) -> bool:
    """Whether knowing what accepted offers really paid is worth a second search."""
    if settings.SOLDCOMPS_REAL_OFFERS_FROM <= 0:
        return False
    if value_signals(card_data, query):
        return True
    try:
        prices = matching_asks(query)
    except Exception:
        return True
    return not prices or median(prices) >= settings.SOLDCOMPS_REAL_OFFERS_FROM


def may_search(card_data: Dict[str, Any]) -> bool:
    """Whether this card may use a paid search: new cards always, live listings if asked."""
    return not card_data.get("existing_listing") or bool(card_data.get("paid_search"))


def saved_sales(card_data: Dict[str, Any],
                max_age_days: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Sold price from an earlier CompsAPI or SoldComps search. Never makes a new one.

    As a pricing source it only serves live listings: a new card gets a fresh search.
    """
    if max_age_days is None:
        if may_search(card_data):
            return None
        max_age_days = settings.SAVED_SALES_MAX_AGE_DAYS
    query = build_comp_query(card_data)
    if not query.strip():
        return None
    for name, service in (("compsapi", compsapi_service), ("soldcomps", soldcomps_service)):
        entry = soldcomps_service._load_cache(service.CACHE_PATH).get(
            compsapi_service.cache_key(query))
        try:
            fetched = datetime.strptime(entry["fetched_at"], "%Y-%m-%dT%H:%M:%S")
        except (KeyError, TypeError, ValueError):
            continue
        if datetime.utcnow() - fetched > timedelta(days=max_age_days):
            continue
        summary = (soldcomps_service.summarise(entry["items"], query,
                                               essential_name_terms(card_data))
                   if entry.get("items") else entry.get("summary"))
        if summary and summary.get("price"):
            day = entry["fetched_at"][:10]
            return _quote("{} (cached {})".format(name, day), "sold", summary["price"],
                          low=summary.get("low"), high=summary.get("high"),
                          count=summary.get("count"),
                          detail="{} eBay sale(s), looked up {}".format(
                              summary.get("count"), day))
    return None


def compsapi(card_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Median of real eBay completed sales for this card, from compsapi.com.

    It reports individual sales, so the confidence gate gets a genuine comp count and
    spread instead of having to trust a single aggregated number.
    """
    query = build_comp_query(card_data)
    if not query.strip() or not settings.COMPSAPI_KEY or not may_search(card_data):
        return None
    return _sales_quote("compsapi", compsapi_service.fetch_sold(
        query, required_terms=essential_name_terms(card_data)))


def soldcomps(card_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The same from sold-comps.com, only when CompsAPI could not answer."""
    query = build_comp_query(card_data)
    if (not query.strip() or not settings.SOLDCOMPS_API_KEY
            or not may_search(card_data) or compsapi_service.answered(query)):
        return None
    return _sales_quote("soldcomps", fetch_sold(
        query, required_terms=essential_name_terms(card_data),
        real_offers=wants_real_offers(card_data, query)))


def sold_search_status() -> Dict[str, Any]:
    """One line for the main page about the paid sold searches, and whether to warn."""
    main, backup = compsapi_service.status(), soldcomps_service.status()
    if main["on"]:
        if not main["problem"]:
            text = ""
            if main["remaining"] is not None:
                text = "eBay sold searches left this month: {:,} of {:,}.".format(
                    main["remaining"], main["limit"] or 0)
            return {"warn": False, "text": text}
        if backup["on"] and not backup["problem"]:
            return {"warn": True, "text": main["problem"]
                    + " Prices are coming from the backup, sold-comps.com."}
        return {"warn": True, "text": main["problem"] + " " + (
            backup["problem"] or "Until that clears, prices come from other sources and "
            "more cards will need your review.")}
    if backup["problem"]:
        return {"warn": True, "text": backup["problem"]}
    text = ""
    if backup["remaining"] is not None:
        text = ("eBay sold searches left this month: {:,} of {:,}, not counting any credits "
                "you bought.".format(backup["remaining"], backup["limit"] or 0))
    return {"warn": False, "text": text}


def _sales_quote(source: str, summary: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not summary:
        return None

    detail = "{} eBay sale(s) in the last {} days".format(
        summary["count"], settings.SOLDCOMPS_DAYS)

    offers = summary.get("offer_sales") or 0
    if offers:
        detail += ", {} via accepted offers".format(offers)
    if summary.get("latest_sale"):
        detail += ", latest {}".format(summary["latest_sale"])

    quote = _quote(
        source, "sold", summary["price"],
        low=summary["low"], high=summary["high"], count=summary["count"],
        detail=detail,
    )

    if quote:
        # Only offers whose real accepted amount is known are counted. Carried through so
        # the UI can show how negotiable a card is.
        quote["offers"] = {
            "offer_sales": offers,
            "bin_sales": summary.get("bin_sales") or 0,
            "offer_share": summary.get("offer_share") or 0.0,
            "offer_median": summary.get("offer_median"),
            "bin_median": summary.get("bin_median"),
            "mode": summary.get("offer_mode", "include"),
        }

    return quote



def onepiece_market(card_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Market price from the One Piece catalogue, captured during identification.

    Free, and no request quota: it arrives with the set lookup the app already performs.
    """
    price = card_data.get("onepiece_market_price")
    if not price:
        return None

    return _quote(
        "onepiece_market", "sold", price,
        detail="One Piece catalogue market price ({})".format(
            clean_text(card_data.get("card_number")) or "matched card"),
    )


def _pricecharting_field(card_data: Dict[str, Any]) -> str:
    """Which price field matches this card's graded state."""
    if not card_data.get("is_graded"):
        return UNGRADED_FIELD

    grade = clean_text(card_data.get("grade")).upper().replace("PSA", "").strip()
    for value, field in GRADE_FIELDS:
        if grade.startswith(value):
            return field

    return "graded-price"


def pricecharting(card_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Sold-based prices from PriceCharting / SportsCardsPro (one token covers both).

    Sports cards live on sportscardspro.com, TCG and entertainment on pricecharting.com.
    Returns None when no token is configured, so the app still runs without a
    subscription - it just falls back to asking prices.
    """
    token = settings.PRICECHARTING_TOKEN
    if not token:
        return None

    query = build_comp_query(card_data)
    if not query.strip():
        return None

    sports = not (is_tcg_card(card_data) or is_non_sport_card(card_data))
    host = SPORTSCARDSPRO_HOST if sports else PRICECHARTING_HOST

    try:
        response = requests.get(
            host + "/api/product", params={"t": token, "q": query}, timeout=20
        )
        if response.status_code >= 400:
            return None
        payload = response.json()
    except Exception:
        return None

    if not isinstance(payload, dict) or "id" not in payload:
        return None

    field = _pricecharting_field(card_data)
    cents = payload.get(field) or payload.get(UNGRADED_FIELD)
    if not cents:
        return None

    matched = " ".join(part for part in [
        clean_text(payload.get("product-name")),
        clean_text(payload.get("console-name")),
    ] if part)

    return _quote(
        "sportscardspro" if sports else "pricecharting",
        "sold",
        float(cents) / 100.0,
        detail="{} [{}]".format(matched or "matched product", field.replace("-", " ")),
        url="{}/game/{}".format(host, payload.get("id")),
    )


# ------------------------------------------------------------------ ask source

def loosen_query(card_data: Dict[str, Any]) -> str:
    """The query rebuilt from the card's fields, ignoring any listing-title override.

    A full listing title is the right search for completed sales, where the relevance
    filter needs every distinguishing word. It is too specific for active listings: a
    card with no copy currently listed under that exact wording returns nothing.
    """
    without_override = {key: value for key, value in card_data.items()
                        if key != "comp_query_override"}
    return build_comp_query(without_override)


def ebay_active(card_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Median of current asking prices. Not a comp: sellers ask what they hope for."""
    query = build_comp_query(card_data)
    if not query.strip():
        return None

    summary = summarize_comps(ebay_browse_search(query, limit=12))

    if summary["median"] is None:
        # Nothing is listed under that exact wording. Fall back to the looser query
        # rather than dropping the card to the default price.
        looser = loosen_query(card_data)
        if looser.strip() and looser.strip().lower() != query.strip().lower():
            summary = summarize_comps(ebay_browse_search(looser, limit=12))
            query = looser

    if summary["median"] is None:
        return None

    detail = "median of {} active listing(s)".format(summary["count"])
    if settings.ASK_TO_SOLD_FACTOR != 1.0:
        detail += ", x{} calibration".format(settings.ASK_TO_SOLD_FACTOR)

    return _quote(
        "ebay_active", "ask", summary["median"] * settings.ASK_TO_SOLD_FACTOR,
        low=summary["low"], high=summary["high"], count=summary["count"],
        detail=detail,
    )


def _load_own_sales() -> List[Dict[str, Any]]:
    try:
        with open(OWN_SALES_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []

    return data.get("sales", []) if isinstance(data, dict) else []


# Highest trust first: the first source that answers with a price wins.
# cheap_asks is not a sold price: it stops an obviously cheap card using a paid search.
SOLD_SOURCES = [own_sales, tcgplayer_market, onepiece_market, saved_sales, cheap_asks,
                compsapi, soldcomps, pricecharting]
