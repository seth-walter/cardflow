"""Real eBay completed sales from compsapi.com. The main sold-price source.

Checked on 2026-12-28 against 40 of our own sales: the exact price on all 40, including 15
accepted offers. sold-comps.com is the backup when this one is down or out of searches.

Sales come back in the SoldComps shape, so both go through the same filtering, and
replies are cached on disk because searches are limited (100 a month free, 5,000 for $9).
"""

import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import requests

from config import settings
from services import soldcomps

API_URL = "https://api.compsapi.com/v1/sold"
MAX_ROWS = 240
CACHE_PATH = os.path.join(os.path.dirname(soldcomps.CACHE_PATH), "compsapi_sales.json")
PAUSE_AFTER_REFUSAL = 600   # stop asking for a while once the service says no
LONGEST_WAIT = 30           # seconds to wait out the per-minute limit (10 on the free plan)

_cache_lock = threading.Lock()
_search_locks: Dict[str, threading.Lock] = {}
_usage: Dict[str, int] = {}
_problem = ""
_paused_until = 0.0


class CompsApiError(Exception):
    """The search was refused or failed. `stop` means the next one would be too."""

    def __init__(self, message: str, stop: bool = False, retry_after: float = 0):
        super().__init__(message)
        self.stop = stop
        self.retry_after = retry_after


def to_item(row: Dict[str, Any]) -> Dict[str, Any]:
    """One sale in the shape services.soldcomps works with."""
    offer = bool(row.get("best_offer"))
    item = {
        "title": row.get("title") or "",
        "soldPrice": row.get("price"),
        "endedAt": str(row.get("last_sold") or "")[:10],
        "listingType": "sold",
        "bestOfferAccepted": offer,
        "url": row.get("url") or "",
        "itemId": str(row.get("item_id") or ""),
    }
    if offer:
        # Their price on an accepted offer is already the amount paid.
        item["boaHydrated"] = True
        item["boaAcceptedPrice"] = row.get("price")
    return item


def _note_usage(headers) -> None:
    try:
        limit = int(headers["X-Quota-Monthly"])
        _usage.update(limit=limit, remaining=max(0, limit - int(headers["X-Quota-Used"])))
    except (KeyError, TypeError, ValueError):
        pass


def fetch_window(keyword: str, start: str, end: str) -> Dict[str, Any]:
    """Sales between two dates (YYYY-MM-DD, inclusive), newest first. One request."""
    if not settings.COMPSAPI_KEY:
        raise CompsApiError("No COMPSAPI_KEY in .env.", stop=True)
    try:
        response = requests.get(
            API_URL, headers={"X-API-Key": settings.COMPSAPI_KEY},
            params={"q": keyword[:300], "start": start, "end": end,
                    "size": MAX_ROWS, "best_offer": "1"}, timeout=60)
    except requests.RequestException as error:
        raise CompsApiError("compsapi.com could not be reached ({}).".format(
            type(error).__name__))

    headers = getattr(response, "headers", None) or {}
    _note_usage(headers)
    if response.status_code in (401, 403):
        raise CompsApiError("compsapi.com did not accept COMPSAPI_KEY. Check it in your "
                            ".env file.", stop=True)
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if response.status_code == 429:
        if isinstance(payload, dict) and payload.get("error") == "quota_reached":
            _usage["remaining"] = 0
            raise CompsApiError("compsapi.com searches have run out this month. $9 a month "
                                "gets 5,000.", stop=True)
        try:
            wait = float(headers.get("Retry-After") or 7)
        except ValueError:
            wait = 7.0
        raise CompsApiError("compsapi.com asked CardFlow to slow down.", retry_after=wait)
    if response.status_code != 200 or not isinstance(payload, dict):
        raise CompsApiError("compsapi.com returned an error ({}).".format(
            response.status_code))

    items: List[Dict[str, Any]] = [to_item(row) for row in payload.get("items") or []]
    return {"items": items, "more": bool(payload.get("next_page"))}


def cache_key(keyword: str) -> str:
    return "{}|{}d".format(keyword.strip().lower(), settings.SOLDCOMPS_DAYS)


def _saved(keyword: str) -> Optional[Dict[str, Any]]:
    with _cache_lock:
        entry = soldcomps._load_cache(CACHE_PATH).get(cache_key(keyword))
    return entry if entry and soldcomps._fresh(entry) else None


def answered(keyword: str) -> bool:
    """Whether this search got an answer, even "no sales", so the backup is not needed."""
    return bool(settings.COMPSAPI_KEY) and _saved(keyword) is not None


def status() -> Dict[str, Any]:
    """For the UI: searches left this month (None until one is made) and any problem."""
    on = bool(settings.COMPSAPI_KEY)
    return {"on": on, "remaining": _usage.get("remaining"), "limit": _usage.get("limit"),
            "problem": _problem if on else ""}


def fetch_sold(keyword: str,
               required_terms: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """Sold summary for a card. Two copies in a stack wait for, and share, one search."""
    with _cache_lock:
        lock = _search_locks.setdefault(cache_key(keyword), threading.Lock())
    with lock:
        return _fetch_sold(keyword, required_terms)


def _fetch_sold(keyword: str,
                required_terms: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """Summary of completed sales, or None when there is no usable price.

    answered() tells "looked and found nothing" apart from "could not look".
    """
    global _problem, _paused_until
    if not settings.COMPSAPI_KEY or not keyword.strip():
        return None

    entry = _saved(keyword)
    if entry:
        # Worked out again from the saved sales, so filter changes apply without a search.
        if entry.get("items"):
            return soldcomps.summarise(entry["items"], keyword, required_terms)
        return entry.get("summary")

    if time.time() < _paused_until:
        return None

    today = datetime.utcnow()
    start = (today - timedelta(days=settings.SOLDCOMPS_DAYS)).strftime("%Y-%m-%d")
    reply = None
    for attempt in range(3):
        try:
            reply = fetch_window(keyword, start, today.strftime("%Y-%m-%d"))
            break
        except CompsApiError as error:
            if error.retry_after and attempt < 2:
                time.sleep(min(error.retry_after, LONGEST_WAIT))
                continue
            _problem = str(error)
            if error.stop:
                _paused_until = time.time() + PAUSE_AFTER_REFUSAL
            return None

    _problem = ""
    summary = soldcomps.summarise(reply["items"], keyword, required_terms)
    words = soldcomps.tokens(keyword)
    with _cache_lock:
        cache = soldcomps._load_cache(CACHE_PATH)
        cache[cache_key(keyword)] = {
            "fetched_at": today.strftime("%Y-%m-%dT%H:%M:%S"),
            "summary": summary,
            "items": [soldcomps.trim_item(item) for item in reply["items"]
                      if soldcomps.relevance(words, item["title"])
                      >= settings.SOLDCOMPS_MIN_RELEVANCE][:soldcomps.KEPT_ITEMS],
        }
        soldcomps._save_cache(cache, CACHE_PATH)
    return summary
