"""Offline test for ended auctions: boxed shipping, relist planning, relisting, the page.

No eBay calls: every request is stubbed.

Run: python tools/test_relist.py
"""

import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

WORK = Path(tempfile.mkdtemp(prefix="relist_test_"))
os.environ["RELIST_HISTORY_PATH"] = str(WORK / "relist_history.json")
os.environ["SESSION_STATE_PATH"] = str(WORK / "session_cards.json")
os.environ["AUCTION_BOXED_FROM"] = "15"
os.environ["AUCTION_MIN_START"] = "0.99"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import offline_env  # noqa: F401,E402  (placeholder keys; must come before settings)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings  # noqa: E402

settings.EBAY_FULFILLMENT_POLICY_ID_UNDER_20 = "ENV"
settings.EBAY_FULFILLMENT_POLICY_ID_OVER_20 = "BOX"
settings.EBAY_PAYMENT_POLICY_ID = "PAY"
settings.EBAY_RETURN_POLICY_ID = "RET"

import core.relist as relist  # noqa: E402
import services.ebay_auction as auction  # noqa: E402
import services.ebay_ended as ended  # noqa: E402
from services.ebay_inventory import build_inventory_payload  # noqa: E402
from services.ebay_offers import build_offer_payload, get_fulfillment_policy_id, ships_boxed  # noqa: E402

failures = []


def check(label, condition, detail=""):
    print(("  PASS  " if condition else "  FAIL  ") + label + (" -> " + str(detail) if detail else ""))
    if not condition:
        failures.append(label)


def test_shipping():
    print("\n1. Boxed shipping is decided when the auction is listed")
    check("$12 auction ships envelope", not ships_boxed(12, "AUCTION"))
    check("$15 auction ships boxed", ships_boxed(15, "AUCTION"))
    check("$18 Buy It Now stays envelope", not ships_boxed(18, "FIXED_PRICE"))
    check("$20 Buy It Now stays envelope", not ships_boxed(20))
    check("$20.01 Buy It Now ships boxed", ships_boxed(20.01))
    check("policy follows the rule", get_fulfillment_policy_id(16, "AUCTION") == "BOX"
          and get_fulfillment_policy_id(16) == "ENV")

    payload = build_offer_payload("s1", "261328", 18.0, listing_format="AUCTION",
                                  auction_start_price=2.99)
    check("$18 card opening at $2.99 lists boxed",
          payload["listingPolicies"]["fulfillmentPolicyId"] == "BOX", payload["listingPolicies"])
    check("its package is the box",
          build_inventory_payload("t", "d", "261328", price_value=18.0, listing_format="AUCTION")
          ["packageWeightAndSize"]["weight"]["value"] == 8)
    check("an $18 Buy It Now package stays the envelope",
          build_inventory_payload("t", "d", "261328", price_value=18.0)
          ["packageWeightAndSize"]["weight"]["value"] == 3)

    sent = {}
    auction.ebay_request = lambda method, url, **k: (
        sent.update(k.get("json") or {}) or type("R", (), {"text": "{}", "json": lambda s: {"offerId": "n1"}})())
    auction.create_auction_offer("s1", "261328", 4.99, market_price=40.0)
    check("converting a $40 card to a $4.99 auction keeps boxed",
          sent["listingPolicies"]["fulfillmentPolicyId"] == "BOX", sent.get("listingPolicies"))


UNSOLD_XML = """<Item><ItemID>111</ItemID><ListingDetails><EndTime>2026-11-18T21:40:50.000Z</EndTime>
<ViewItemURL>https://ebay/111</ViewItemURL></ListingDetails><ListingType>Chinese</ListingType>
<StartPrice currencyID="USD">5.99</StartPrice><Title>2026 Topps Chrome F1 Hamilton #96 /150</Title>
<SKU>card-a</SKU><SellerProfiles><SellerShippingProfile><ShippingProfileName>PWE shipping</ShippingProfileName>
</SellerShippingProfile></SellerProfiles></Item>
<Item><ItemID>222</ItemID><ListingType>FixedPriceItem</ListingType><Title>BIN ended by hand</Title></Item>"""

SOLD_XML = """<Transaction><CreatedDate>2026-11-10T18:00:00.000Z</CreatedDate><Item><ItemID>333</ItemID>
<ListingType>Chinese</ListingType><SellingStatus><CurrentPrice currencyID="USD">6.5</CurrentPrice></SellingStatus>
<ShippingDetails><ShippingServiceOptions><ShippingServiceCost currencyID="USD">1.86</ShippingServiceCost>
</ShippingServiceOptions></ShippingDetails><StartPrice currencyID="USD">3.99</StartPrice>
<Title>Unpaid card</Title><SKU>card-b</SKU></Item><TransactionPrice currencyID="USD">6.5</TransactionPrice>
</Transaction>
<Transaction><CreatedDate>2026-11-18T18:00:00.000Z</CreatedDate><Item><ItemID>444</ItemID>
<ListingType>Chinese</ListingType><ShippingDetails><ShippingServiceOptions>
<ShippingServiceCost currencyID="USD">1.86</ShippingServiceCost></ShippingServiceOptions></ShippingDetails>
<Title>Gasly Red /5</Title><SKU>card-c</SKU></Item><TransactionPrice currencyID="USD">31.0</TransactionPrice>
<PaidTime>2026-11-18T19:00:00.000Z</PaidTime></Transaction>
<Transaction><CreatedDate>2026-11-18T18:00:00.000Z</CreatedDate><Item><ItemID>555</ItemID>
<ListingType>FixedPriceItem</ListingType><ShippingDetails><ShippingServiceOptions>
<ShippingServiceCost currencyID="USD">0.0</ShippingServiceCost></ShippingServiceOptions></ShippingDetails>
<Title>Free shipping slab</Title></Item><TransactionPrice currencyID="USD">420.0</TransactionPrice>
<PaidTime>2026-11-18T19:00:00.000Z</PaidTime><ShippedTime>2026-11-19T19:00:00.000Z</ShippedTime></Transaction>"""

NOW = datetime(2026, 11, 19, 20, 0, tzinfo=timezone.utc)


def test_reading():
    print("\n2. Reading what ended")
    unsold = ended.parse_unsold(UNSOLD_XML)
    check("only auctions from the unsold list", len(unsold) == 1 and unsold[0]["listing_id"] == "111")
    check("start price and sku read", unsold[0]["start_price"] == 5.99 and unsold[0]["sku"] == "card-a")
    sold = ended.parse_sold(SOLD_XML)
    check("three sales parsed", len(sold) == 3, len(sold))
    check("9-day-old unpaid sale counts as unpaid", ended.is_unpaid(sold[0], NOW))
    fresh = dict(sold[0], sold_at=NOW - timedelta(days=1))
    check("1-day-old unpaid sale is still waiting", not ended.is_unpaid(fresh, NOW))
    check("paid sale is not unpaid", not ended.is_unpaid(sold[1], NOW))
    check("$31 on $1.86 shipping must ship boxed", ended.needs_boxed(sold[1]))
    check("$420 free shipping is not read as envelope", not ended.needs_boxed(sold[2]))
    check("policy lookup beats the guess", not ended.needs_boxed(sold[1], envelope=False))
    check("$6.50 sale never needs boxed", not ended.needs_boxed(sold[0]))


def offer(start="5.99", policy="ENV", status="UNPUBLISHED", listing_status="ENDED"):
    return {"offerId": "o-1", "sku": "card-a", "format": "AUCTION", "status": status,
            "listingDuration": "DAYS_7", "categoryId": "261328",
            "pricingSummary": {"auctionStartPrice": {"value": start, "currency": "USD"}},
            "listingPolicies": {"fulfillmentPolicyId": policy, "paymentPolicyId": "PAY"},
            "listing": {"listingId": "111", "listingStatus": listing_status}}


def test_planning():
    print("\n3. Planning a relist")
    check("20% off $5.99 opens at $4.99", relist.cut_start_price(5.99, 20) == 4.99)
    check("$1.99 still drops though rounding undoes 20%", relist.cut_start_price(1.99, 20) == 0.99)
    check("never under the floor", relist.cut_start_price(0.99, 20) == 0.99)
    check("0% keeps the price", relist.cut_start_price(5.99, 0) == 5.99)

    start = relist.schedule_start("DAYS_7", 6, 20, 0, NOW)   # end Sunday 8 PM Eastern
    end = (start + timedelta(days=7)).astimezone(relist.EASTERN)
    check("scheduled to end Sunday 8:00 PM Eastern",
          end.weekday() == 6 and (end.hour, end.minute) == (20, 0), end)
    check("start is in the future", start > NOW + relist.MIN_LEAD, start)

    row = {"sku": "card-a", "reason": ended.REASON_NO_BIDS, "title": "Old Title #96 /150",
           "offer": offer(), "item": {"product": {"title": "Old Title #96 /150"}}}
    plan = relist.plan_relist(row, cut_pct=20, duration="DAYS_5", now=NOW)
    check("no-bid card cut and shortened", plan["new_start"] == 4.99 and plan["duration"] == "DAYS_5")
    check("cheap opener stays envelope", plan["policy"] == "ENV" and not plan["boxed"])
    unpaid = dict(row, reason=ended.REASON_UNPAID)
    check("unpaid card keeps its opener", relist.plan_relist(unpaid, cut_pct=20)["new_start"] == 5.99)
    boxed = dict(row, offer=offer(policy="BOX"))
    check("a card that listed boxed stays boxed", relist.plan_relist(boxed, cut_pct=20)["boxed"])
    pricey = dict(row, offer=offer(start="24.99"))
    check("an opener at $15+ goes boxed", relist.plan_relist(pricey, cut_pct=20)["boxed"])

    good = {"title": "2026 Topps Chrome Hamilton #96 Blue /150"}
    relist_title = relist.rebuilt_title
    import services.openai_service as ai
    ai.build_seo_title = lambda data, extra: "2024 Topps Chrome Hamilton #96"
    check("rebuild that drops detail is refused",
          relist_title({}, good["title"])["title"] == good["title"])
    ai.build_seo_title = lambda data, extra: "2026 Topps Chrome Formula 1 Hamilton #96 Blue /150"
    out = relist_title({}, good["title"], card_data={"x": 1})
    check("rebuild that only adds words is used", out["title"].endswith("Blue /150")
          and "Formula 1" in out["title"], out)


class Resp:
    def __init__(self, data=None):
        self._data = data or {}
        self.text = json.dumps(self._data) if data else ""

    def json(self):
        return self._data


def stub_ebay(current_offer, item_qty=1):
    calls = []

    def request(method, url, **kwargs):
        calls.append((method, url.rsplit("/v1/", 1)[-1], kwargs.get("json")))
        if method == "GET" and "offer" in url:
            return Resp({"offers": [current_offer]} if current_offer else {"offers": []})
        if method == "GET" and "inventory_item" in url:
            return Resp({"sku": "card-a", "product": {"title": "Old Title #96 /150"},
                         "availability": {"shipToLocationAvailability": {"quantity": item_qty}}})
        if method == "POST" and url.endswith("/offer"):
            return Resp({"offerId": "o-new"})
        return Resp()
    relist.ebay_request = request
    relist.publish_offer = lambda offer_id: calls.append(("PUBLISH", offer_id, None)) or {"listingId": "999"}
    return calls


def test_relisting():
    print("\n4. Relisting on eBay (stubbed)")
    row = {"sku": "card-a", "reason": ended.REASON_NO_BIDS, "title": "Old Title #96 /150",
           "listing_id": "111", "offer": offer()}
    plan = relist.plan_relist(row, cut_pct=20, duration="DAYS_5",
                              end_at={"weekday": 6, "hour": 20, "minute": 0}, now=NOW)
    plan["title"] = "New Title #96 /150"

    calls = stub_ebay(offer())
    result = relist.relist(row, plan)
    puts = {c[1].split("/")[0]: c[2] for c in calls if c[0] == "PUT"}
    check("published the same offer", ("PUBLISH", "o-1", None) in calls and result["listing_id"] == "999")
    body = puts.get("offer")
    check("offer carries the new opener", body and body["pricingSummary"]["auctionStartPrice"]["value"] == "4.99")
    check("offer carries the new length", body and body["listingDuration"] == "DAYS_5")
    check("offer is scheduled", body and body.get("listingStartDate", "").endswith("Z"),
          body and body.get("listingStartDate"))
    check("read-only fields stripped", body and not {"offerId", "listing", "status"} & set(body))
    check("title written to the inventory item",
          puts.get("inventory_item") and puts["inventory_item"]["product"]["title"] == "New Title #96 /150")
    check("history recorded", relist.times_relisted("card-a") == 1)

    calls = stub_ebay(offer(status="PUBLISHED", listing_status="ENDED"), item_qty=0)
    result = relist.relist(dict(row, reason=ended.REASON_UNPAID), dict(plan, start_at=None))
    kinds = [(c[0], c[1].split("/")[0]) for c in calls]
    check("unpaid: ended-but-published offer is recreated",
          ("DELETE", "offer") in kinds and ("POST", "offer") in kinds and result["offer_id"] == "o-new")
    check("unpaid: quantity put back to 1", any(
        c[0] == "PUT" and c[2]["availability"]["shipToLocationAvailability"]["quantity"] == 1
        for c in calls if c[1].startswith("inventory_item")))

    stub_ebay(offer(status="PUBLISHED", listing_status="ACTIVE"))
    try:
        relist.relist(row, plan)
        check("a live listing is refused", False)
    except RuntimeError as exc:
        check("a live listing is refused", "already live" in str(exc))
    stub_ebay(None)
    try:
        relist.relist(row, plan)
        check("a Seller Hub listing is refused", False)
    except RuntimeError as exc:
        check("a Seller Hub listing is refused", "Seller Hub" in str(exc))


def test_page():
    print("\n5. The Ended Auctions page")
    from streamlit.testing.v1 import AppTest

    rows = [{"sku": "card-a", "reason": ended.REASON_NO_BIDS, "title": "Hamilton #96 /150",
             "listing_id": "111", "end_time": NOW, "offer": offer(), "item": {},
             "times_relisted": 1, "view_url": "https://ebay/111"}]
    boxed = [{"title": "Gasly Red /5", "sold_at": NOW, "sale_price": 31.0, "shipping_paid": 1.86,
              "shipped": False, "paid": True, "view_url": "https://ebay/444"}]
    relist.load_candidates = lambda days=None, workers=6: {"rows": rows, "outside": [], "live_again": 2}
    relist.load_ship_boxed = lambda days=14, workers=6: boxed
    relisted = []
    relist.relist = lambda row, plan: relisted.append(plan) or {"listing_id": "999", "offer_id": "o-1",
                                                               "steps": []}

    at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "pages" / "3_Ended_Auctions.py"),
                           default_timeout=60)
    at.run()
    check("page renders", not at.exception, at.exception)
    at.sidebar.button[0].click().run()
    check("loads without error", not at.exception, at.exception)
    tiles = "".join(str(m.value) for m in at.markdown if "cf-stat" in str(m.value))
    # ui.stats draws HTML tiles (older versions used st.metric): read either.
    labels = dict(re.findall(r'cf-stat-label">([^<]*)</div><div class="cf-stat-value">([^<]*)<', tiles))
    labels.update({m.label: m.value for m in at.metric})
    check("counts shown", labels.get("No bids") == "1" and labels.get("Ship boxed") == "1"
          and labels.get("Back up") == "2", labels)
    check("ship-boxed list shown", any("Gasly Red /5" in str(s.value) for s in at.markdown))
    go = [b for b in at.button if str(b.label).startswith("Relist 1")]
    check("relist button waits for confirmation", go and go[0].disabled)
    [c for c in at.checkbox if "back up on eBay" in str(c.label)][0].check().run()
    [b for b in at.button if str(b.label).startswith("Relist 1")][0].click().run()
    check("no exception relisting", not at.exception, at.exception)
    check("relisted with the cut opener", relisted and relisted[0]["new_start"] == 4.99,
          relisted and relisted[0]["new_start"])
    check("success reported", any("listing 999" in str(s.value) for s in at.success))


def main():
    test_shipping()
    test_reading()
    test_planning()
    test_relisting()
    test_page()
    print("\n{} failure(s)".format(len(failures)))
    for label in failures:
        print("  - " + label)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
