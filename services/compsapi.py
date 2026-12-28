"""Completed eBay sales from compsapi.com, on trial next to sold-comps.com.

Nothing prices from this yet: tools/compare_comps.py uses it to check the service against
sales already saved from SoldComps. Sales come back in the SoldComps shape, so both
services go through exactly the same filtering.
"""

from typing import Any, Dict, List

import requests

from config import settings

API_URL = "https://api.compsapi.com/v1/sold"
MAX_ROWS = 240


class CompsApiError(Exception):
    """The search was refused or failed. `stop` means the next one would be too."""

    def __init__(self, message: str, stop: bool = False):
        super().__init__(message)
        self.stop = stop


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
        raise CompsApiError("could not reach compsapi.com ({})".format(
            type(error).__name__))

    if response.status_code in (401, 403):
        raise CompsApiError("compsapi.com did not accept COMPSAPI_KEY.", stop=True)
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    if response.status_code == 429 and payload.get("error") == "quota_reached":
        raise CompsApiError("compsapi.com searches have run out this month.", stop=True)
    if response.status_code != 200:
        raise CompsApiError("compsapi.com returned an error ({}).".format(
            response.status_code))

    items: List[Dict[str, Any]] = [to_item(row) for row in payload.get("items") or []]
    return {"items": items, "more": bool(payload.get("next_page"))}
