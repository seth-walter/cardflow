"""Real eBay completed sales, through an Apify sold-listings tool.

Apify charges per sold listing returned, not per search, so every lookup is kept small,
cached on disk, and counted against a monthly budget (APIFY_MONTHLY_BUDGET).

Two kinds of sale are left out because they would misprice a card:

- Accepted Best Offers. This tool reports the ASKING price on those, not what was paid.
- Graded copies, when the card being priced is raw. A PSA 10 can sell for many times
  what the same card does ungraded.
"""

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import requests

from config import settings
from services.soldcomps import summarise

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
CACHE_PATH = os.path.join(DATA_DIR, "apify_cache.json")
USAGE_PATH = os.path.join(DATA_DIR, "apify_usage.json")
RUN_URL = "https://api.apify.com/v2/acts/{}/run-sync-get-dataset-items"

RUN_TIMEOUT = 60            # seconds the tool may run; the request waits a little longer
PAUSE_AFTER_REFUSAL = 600   # no more calls for a while once Apify says no

STAMP = "%Y-%m-%dT%H:%M:%S"
KEPT_FIELDS = ("title", "soldPrice", "soldPriceMax", "soldCurrency", "endedAt",
               "listingType", "isBestOfferAccepted", "condition", "url")

GRADED = re.compile(
    r"\b(?:psa|bgs|bvg|sgc|cgc|csg|hga|beckett|tag)\s*(?:gem\s*(?:mint|mt)|mint|pristine|"
    r"black\s*label|authentic|auth|graded)?\s*#?\s*(?:10|[1-9](?:\.5)?)\b"
    r"|\b(?:gem\s*(?:mint|mt)|pristine)\s*10\b|\bgraded\b|\bslab(?:bed)?\b", re.I)

_lock = threading.Lock()
_problem = ""
_paused_until = 0.0


# ---------------------------------------------------------------- disk

def _load(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _save(path: str, data: Dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
    except OSError:
        pass


def _cache_key(keyword: str) -> str:
    return "{}|{}d".format(keyword.strip().lower(), settings.SOLDCOMPS_DAYS)


def _within(entry: Dict[str, Any], days: float) -> bool:
    try:
        fetched = datetime.strptime(entry["fetched_at"], STAMP)
    except (KeyError, TypeError, ValueError):
        return False
    return datetime.utcnow() - fetched < timedelta(days=days)


# ---------------------------------------------------------------- spending

def _month() -> str:
    return datetime.utcnow().strftime("%Y-%m")


def spent_this_month() -> float:
    """Estimated spend, from results received at APIFY_PRICE_PER_RESULT."""
    results = (_load(USAGE_PATH).get(_month()) or {}).get("results", 0)
    return round(results * settings.APIFY_PRICE_PER_RESULT, 2)


def _record(results: int) -> None:
    with _lock:
        usage = _load(USAGE_PATH)
        month = usage.setdefault(_month(), {"results": 0, "searches": 0})
        month["results"] += results
        month["searches"] += 1
        _save(USAGE_PATH, usage)


def _over_budget() -> bool:
    lookup = settings.APIFY_RESULTS_PER_CARD * settings.APIFY_PRICE_PER_RESULT
    return spent_this_month() + lookup > settings.APIFY_MONTHLY_BUDGET


def status() -> Dict[str, Any]:
    """For the UI: whether Apify is on, what it has cost, and why it stopped, if it did."""
    on = bool(settings.APIFY_TOKEN)
    problem = _problem if on else ""
    if on and not problem and _over_budget():
        problem = ("Apify has reached your ${:.2f} monthly budget, so eBay sold prices now "
                   "come from the backup sources.".format(settings.APIFY_MONTHLY_BUDGET))
    return {"on": on, "spent": spent_this_month(),
            "budget": settings.APIFY_MONTHLY_BUDGET, "problem": problem}


def _refused(message: str, pause: bool = True) -> None:
    global _problem, _paused_until
    _problem = message + " eBay sold prices are coming from the backup sources for now."
    if pause:
        _paused_until = time.time() + PAUSE_AFTER_REFUSAL


# ---------------------------------------------------------------- comps

def usable(items: List[Dict[str, Any]], keyword: str) -> List[Dict[str, Any]]:
    """The sales whose price can be trusted, in the shape soldcomps.summarise reads."""
    want_graded = bool(GRADED.search(keyword))
    kept = []
    for item in items:
        title = item.get("title") or ""
        if item.get("isBestOfferAccepted") or item.get("listingType") == "best_offer_accepted":
            continue
        if item.get("soldCurrency") not in (None, "", "USD"):
            continue
        # A price range means a pick-your-card listing: no telling which card sold.
        top = item.get("soldPriceMax")
        if top not in (None, "") and str(top) != str(item.get("soldPrice")):
            continue
        if bool(GRADED.search(title)) != want_graded:
            continue
        kept.append({"title": title, "soldPrice": item.get("soldPrice"),
                     "endedAt": item.get("endedAt"), "listingType": "sold",
                     "bestOfferAccepted": False, "url": item.get("url")})
    return kept


def cached_summary(keyword: str, required_terms: Optional[List[str]] = None,
                   max_age_days: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Comps already paid for. Never calls Apify."""
    entry = _load(CACHE_PATH).get(_cache_key(keyword))
    age = settings.SOLDCOMPS_CACHE_DAYS if max_age_days is None else max_age_days
    if not entry or not _within(entry, age):
        return None
    summary = summarise(usable(entry.get("items") or [], keyword), keyword, required_terms)
    if summary:
        summary["fetched_at"] = entry["fetched_at"]
    return summary


def fetch_sold(keyword: str, required_terms: Optional[List[str]] = None
               ) -> Optional[Dict[str, Any]]:
    """Completed eBay sales for a search, or None so pricing moves to the next source."""
    global _problem
    token = settings.APIFY_TOKEN
    if not token or not keyword.strip():
        return None

    entry = _load(CACHE_PATH).get(_cache_key(keyword))
    if entry and _within(entry, settings.SOLDCOMPS_CACHE_DAYS):
        return cached_summary(keyword, required_terms)
    if time.time() < _paused_until or _over_budget():
        return None

    count = settings.APIFY_RESULTS_PER_CARD
    try:
        response = requests.post(
            RUN_URL.format(settings.APIFY_ACTOR.replace("/", "~")),
            headers={"Authorization": "Bearer " + token},
            # Apify itself stops the run at this charge, whatever the tool does.
            params={"timeout": RUN_TIMEOUT,
                    "maxTotalChargeUsd": round(count * settings.APIFY_PRICE_PER_RESULT + 0.01, 3)},
            json={"keywords": [keyword], "daysToScrape": settings.SOLDCOMPS_DAYS,
                  "count": count, "sortOrder": "endedRecently", "ebaySite": "ebay.com",
                  "includeCompletedListings": True, "exactMatch": True},
            timeout=RUN_TIMEOUT + 15,
        )
    except requests.RequestException:
        _refused("Apify could not be reached.", pause=False)
        return None

    if response.status_code == 401:
        _refused("Apify did not accept APIFY_TOKEN. Check it in your .env file.")
        return None
    if response.status_code in (402, 403):
        _refused("Apify refused the search. The monthly credit is probably used up.")
        return None
    if response.status_code >= 400:
        _refused("Apify returned an error ({}).".format(response.status_code), pause=False)
        return None

    try:
        payload = response.json()
    except ValueError:
        payload = None
    if not isinstance(payload, list):
        _refused("Apify sent back something unreadable.", pause=False)
        return None

    _problem = ""
    items = [i for i in payload if isinstance(i, dict) and i.get("title")]
    _record(len(payload))
    if not items:
        return None

    with _lock:
        cache = _load(CACHE_PATH)
        cache[_cache_key(keyword)] = {
            "fetched_at": datetime.utcnow().strftime(STAMP),
            "items": [{f: i[f] for f in KEPT_FIELDS if f in i} for i in items],
        }
        _save(CACHE_PATH, cache)
    return summarise(usable(items, keyword), keyword, required_terms)
