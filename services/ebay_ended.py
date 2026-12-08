"""Auctions that have ended: the ones to relist, and the ones that must ship boxed.

Both come from Trading's GetMyeBaySelling, which sees every listing however it was made:

- UnsoldList: auctions that ended with no winning bid.
- SoldList: sales. A sale with no payment after UNPAID_AFTER_DAYS is one eBay cancels
  for non-payment, so the card is back to relist. A sale above ENVELOPE_MAX_SALE that
  was listed on envelope shipping has to go out boxed and tracked anyway.

GetMyeBaySelling carries no cancellation status, so "buyer didn't pay" is read as
"no PaidTime, and eBay's payment window has passed".
"""

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from config import settings
from services.ebay_trading import _ack_ok, _blocks, _call, _error, _tag

REASON_NO_BIDS = "no bids"
REASON_UNPAID = "buyer didn't pay"
MAX_DAYS = 60          # the furthest back GetMyeBaySelling reaches
PAGE_SIZE = 200
# Under this, what the buyer paid for shipping can only be an envelope.
ENVELOPE_SHIPPING_UNDER = 3.00


def _when(text: str) -> Optional[datetime]:
    try:
        return datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _money(block: str, tag: str) -> Optional[float]:
    match = re.search(r"<{}[^>]*>([\d.]+)</{}>".format(tag, tag), block)
    return float(match.group(1)) if match else None


def _is_auction(block: str) -> bool:
    return _tag(block, "ListingType") == "Chinese"


def _list_pages(list_name: str, days: int) -> List[str]:
    """Every page of one GetMyeBaySelling list, as raw XML of that list."""
    days = max(1, min(int(days), MAX_DAYS))
    pages, page = [], 1
    while True:
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<GetMyeBaySellingRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
            "<{0}><Include>true</Include><DurationInDays>{1}</DurationInDays>"
            "<Pagination><EntriesPerPage>{2}</EntriesPerPage><PageNumber>{3}</PageNumber>"
            "</Pagination></{0}></GetMyeBaySellingRequest>"
        ).format(list_name, days, PAGE_SIZE, page)
        xml = _call("GetMyeBaySelling", body)
        if not _ack_ok(xml):
            raise RuntimeError("GetMyeBaySelling ({}) failed: {}".format(list_name, _error(xml)))
        section = re.search(r"<{0}>(.*?)</{0}>".format(list_name), xml, re.S)
        pages.append(section.group(1) if section else "")
        try:
            total = int(_tag(section.group(1), "TotalNumberOfPages") or 1) if section else 1
        except ValueError:
            total = 1
        if page >= total:
            return pages
        page += 1


def _row(item: str) -> Dict[str, Any]:
    """The fields of one listing that both lists share."""
    return {
        "listing_id": _tag(item, "ItemID"),
        "sku": _tag(item, "SKU"),
        "title": _tag(item, "Title"),
        "listing_type": _tag(item, "ListingType"),
        "start_price": _money(item, "StartPrice"),
        "end_time": _when(_tag(item, "EndTime")),
        "watchers": int(_tag(item, "WatchCount") or 0),
        "view_url": _tag(item, "ViewItemURL"),
        "image": _tag(item, "GalleryURL"),
        "shipping_profile": _tag(item, "ShippingProfileName"),
    }


def parse_unsold(section: str) -> List[Dict[str, Any]]:
    """Auctions in an UnsoldList section. Fixed-price items there were ended by hand."""
    rows = []
    for item in _blocks(section, "Item"):
        if not _is_auction(item):
            continue
        row = _row(item)
        row["reason"] = REASON_NO_BIDS
        rows.append(row)
    return rows


def parse_sold(section: str) -> List[Dict[str, Any]]:
    """Every auction or fixed-price sale in a SoldList section, one row per sale."""
    rows = []
    for transaction in _blocks(section, "Transaction"):
        item = (_blocks(transaction, "Item") or [""])[0]
        row = _row(item)
        row.update({
            "sale_price": _money(transaction, "TransactionPrice"),
            "shipping_paid": _money(transaction, "ShippingServiceCost"),
            "sold_at": _when(_tag(transaction, "CreatedDate")),
            "paid": "<PaidTime>" in transaction,
            "shipped": "<ShippedTime>" in transaction,
            "order_line": _tag(transaction, "OrderLineItemID"),
        })
        rows.append(row)
    return rows


def is_unpaid(row: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """No payment and eBay's window to pay has run out."""
    if row.get("paid") or not row.get("sold_at"):
        return False
    now = now or datetime.now(timezone.utc)
    return now - row["sold_at"] >= timedelta(days=settings.UNPAID_AFTER_DAYS)


def fetch_relist_candidates(days: Optional[int] = None,
                            now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Auctions that ended with no bids, or whose buyer never paid, newest first.

    A card that has since been listed again (relisted here or in Seller Hub) is dropped
    by the caller, which knows what is live.
    """
    days = days or settings.RELIST_LOOKBACK_DAYS
    rows = []
    for section in _list_pages("UnsoldList", days):
        rows += parse_unsold(section)
    for section in _list_pages("SoldList", days):
        for row in parse_sold(section):
            if row["listing_type"] == "Chinese" and is_unpaid(row, now):
                row["reason"] = REASON_UNPAID
                rows.append(row)
    rows.sort(key=lambda r: r.get("end_time") or datetime.min.replace(tzinfo=timezone.utc),
              reverse=True)
    return rows


def needs_boxed(row: Dict[str, Any], envelope: Optional[bool] = None) -> bool:
    """A sale over the envelope limit that went out (or would go out) on envelope rates.

    `envelope` is what the listing's shipping policy says when the caller looked it up;
    without it, a shipping charge under ENVELOPE_SHIPPING_UNDER gives it away. Free
    shipping says nothing (it is usually a boxed policy that builds postage into the
    price), so $0.00 is not read as an envelope.
    """
    price = row.get("sale_price") or 0
    if price <= settings.ENVELOPE_MAX_SALE:
        return False
    if envelope is not None:
        return envelope
    paid = row.get("shipping_paid")
    return paid is not None and 0 < paid < ENVELOPE_SHIPPING_UNDER


def fetch_sales_over_envelope(days: int = 14) -> List[Dict[str, Any]]:
    """Sales above the envelope limit, unshipped first, for the ship-boxed check."""
    rows = []
    for section in _list_pages("SoldList", days):
        rows += [row for row in parse_sold(section)
                 if (row.get("sale_price") or 0) > settings.ENVELOPE_MAX_SALE]
    rows.sort(key=lambda r: (r["shipped"], -(r["sold_at"].timestamp() if r["sold_at"] else 0)))
    return rows
