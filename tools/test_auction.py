"""Auction conversion and starting-price logic. Every eBay call is stubbed.

Nothing here touches a live listing.

Run: python tools/test_auction.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import services.ebay_auction as auction

failures = []


def check(label, condition, detail=""):
    print(("  PASS  " if condition else "  FAIL  ") + label + (" -> " + str(detail) if detail else ""))
    if not condition:
        failures.append(label)


def main():
    print("\n1a. Every auction opens at the default opener")
    from config import settings
    settings.AUCTION_DEFAULT_START = 1.99
    for data, price, label in (
            ({"estimated_price": 40.0, "count": 12, "basis": "sold", "needs_review": False}, 41.99, "$40 liquid card"),
            ({"estimated_price": 500.0, "count": 5, "basis": "sold", "needs_review": False}, 549.99, "$500 card"),
            ({"estimated_price": 25.0, "count": 9, "basis": "ask", "needs_review": False}, 24.99, "asking-price card")):
        advice = auction.recommend_start_price(data, price)
        check("{} opens at $1.99".format(label), advice["start_price"] == 1.99, advice)
    advice = auction.recommend_start_price(
        {"estimated_price": 40.0, "count": 12, "basis": "sold", "needs_review": False}, 41.99)
    check("reason names the default and what the comps would say",
          "$1.99 default" in advice["reason"] and "$9.99" in advice["reason"], advice["reason"])
    check("market price still reported", advice["market_price"] == 40.0, advice)
    settings.AUCTION_MIN_START = 2.50
    check("the minimum still wins over a lower default",
          auction.recommend_start_price({"estimated_price": 40.0}, 40.0)["start_price"] == 2.50)
    settings.AUCTION_MIN_START = 0.99

    print("\n1. With the default off (0), the opening bid follows how well the price is known")
    settings.AUCTION_DEFAULT_START = 0
    liquid = auction.recommend_start_price(
        {"estimated_price": 40.0, "count": 12, "basis": "sold", "needs_review": False}, 41.99)
    check("many sales opens low", liquid["start_price"] == 9.99, liquid)
    check("and says why", "12 recent sales" in liquid["reason"], liquid["reason"])

    middling = auction.recommend_start_price(
        {"estimated_price": 500.0, "count": 5, "basis": "sold", "needs_review": False}, 549.99)
    check("a few sales opens at half", middling["start_price"] == 249.99, middling)

    thin = auction.recommend_start_price(
        {"estimated_price": 200.0, "count": 2, "basis": "sold", "needs_review": True}, 199.99)
    check("thin comps open near market", thin["start_price"] == 159.99, thin)
    check("and are flagged as not confident", thin["confident"] is False)

    asks = auction.recommend_start_price(
        {"estimated_price": 25.0, "count": 9, "basis": "ask", "needs_review": False}, 24.99)
    check("asking prices open highest of all", asks["ratio"] == 0.90, asks)
    check("never below a dollar",
          auction.recommend_start_price({"estimated_price": 0.50, "basis": "ask"}, 0.50)
          ["start_price"] == 0.99)
    settings.AUCTION_DEFAULT_START = 1.99

    print("\n2. Converting ends the fixed price before creating the auction")
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append((method, url.rsplit("/", 2)[-2:], kwargs.get("json")))

        class R:
            text = "{}"
            def json(self):
                if method == "GET":
                    return {"offerId": "o1", "sku": "card-1", "categoryId": "261328",
                            "listingDescription": "<p>keep me</p>",
                            "pricingSummary": {"price": {"value": "41.99"}}}
                if url.endswith("/publish"):
                    return {"listingId": "111222333"}
                if method == "POST" and url.endswith("/offer"):
                    return {"offerId": "auction-1"}
                return {}
        return R()

    auction.ebay_request = fake_request
    result = auction.convert_to_auction("o1", 10.0, duration="DAYS_7")

    methods = [c[0] for c in calls]
    urls = [c[1] for c in calls]
    check("read the original first", methods[0] == "GET", methods)
    check("withdrew before creating",
          any("withdraw" in u[-1] for u in urls)
          and [i for i, u in enumerate(urls) if "withdraw" in u[-1]][0]
              < [i for i, m in enumerate(methods) if m == "POST" and "withdraw" not in urls[i][-1]][-1],
          urls)
    check("auction offer created", result["auction_offer_id"] == "auction-1", result)
    check("auction published", result["listing_id"] == "111222333", result)
    check("original offer kept by default", result["original_deleted"] is False)
    check("no DELETE was sent", "DELETE" not in methods, methods)

    created = [c[2] for c in calls if c[2] and c[2].get("format") == "AUCTION"]
    check("format is AUCTION", len(created) == 1, len(created))
    payload = created[0]
    check("start price carried", payload["pricingSummary"]["auctionStartPrice"]["value"] == "10.00")
    check("duration carried", payload["listingDuration"] == "DAYS_7")
    check("same sku reused", payload["sku"] == "card-1")
    check("category preserved", payload["categoryId"] == "261328")
    check("description preserved", payload["listingDescription"] == "<p>keep me</p>")
    check("no fixed price sent", "price" not in payload["pricingSummary"])
    check("cheap start uses the under-20 shipping policy",
          "fulfillmentPolicyId" in payload["listingPolicies"])

    print("\n2b. The package size follows the auction's shipping policy")
    from services.ebay_inventory import get_package_details
    boxed, envelope = get_package_details(999, "AUCTION"), get_package_details(1, "AUCTION")

    def stub_with_item(package, offer_price="41.99", item_fails=False, put_fails=False):
        log = []

        def fake(method, url, **kwargs):
            log.append((method, url, kwargs.get("json")))
            if put_fails and method == "PUT" and "/inventory_item/" in url:
                raise RuntimeError("400 Client Error: 25007 Package weight is over the "
                                   "weight limit for service 3 oz")

            class R:
                text = "{}"
                def json(self):
                    if method == "GET" and "/inventory_item/" in url:
                        if item_fails:
                            return {}
                        return {"sku": "card-1", "product": {"title": "t"},
                                "packageWeightAndSize": package}
                    if method == "GET":
                        return {"offerId": "o1", "sku": "card-1", "categoryId": "261328",
                                "pricingSummary": {"price": {"value": offer_price}}}
                    if url.endswith("/publish"):
                        return {"listingId": "L9"}
                    if method == "POST" and url.endswith("/offer"):
                        return {"offerId": "auction-9"}
                    return {}
            return R()

        auction.ebay_request = fake
        return log

    def item_puts(log):
        return [body for method, url, body in log if method == "PUT" and "/inventory_item/" in url]

    def step_index(log, test):
        return next(i for i, entry in enumerate(log) if test(entry))

    def is_item_put(entry):
        return entry[0] == "PUT" and "/inventory_item/" in entry[1]

    log = stub_with_item(envelope)
    result = auction.convert_to_auction("o1", 9.99)
    puts = item_puts(log)
    check("$41.99 card opening at $9.99 ends on the box size, bridge type dropped",
          len(puts) == 2 and puts[-1]["packageWeightAndSize"] == boxed, puts)
    check("envelope marked PACKAGE_THICK_ENVELOPE before the listing ends",
          puts and puts[0]["packageWeightAndSize"].get("packageType") == "PACKAGE_THICK_ENVELOPE"
          and step_index(log, is_item_put) < step_index(log, lambda e: e[1].endswith("/withdraw")),
          puts)
    check("read-only sku not sent on the item", puts and "sku" not in puts[0])
    last_put = max(i for i, e in enumerate(log) if is_item_put(e))
    check("box size set only after the auction is published",
          last_put > step_index(log, lambda e: e[1].endswith("/publish")),
          [(m, u.rsplit("/", 2)[-2:]) for m, u, _ in log])
    check("reported in the steps", any("box package size" in s for s in result["steps"]),
          result["steps"])
    check("no warning when it worked", result["warning"] == "", result["warning"])

    log = stub_with_item(dict(boxed, shippingIrregular=False,
                              weight={"value": 8.0, "unit": "OUNCE"},
                              dimensions={"width": 4.0, "length": 6.0, "height": 1.0, "unit": "INCH"}))
    auction.convert_to_auction("o1", 9.99)
    check("already boxed as eBay returns it (8.0 oz, extra fields): item not rewritten",
          not item_puts(log), item_puts(log))

    log = stub_with_item(envelope, put_fails=True)
    result = auction.convert_to_auction("o1", 9.99)
    check("eBay refusing the box size does not fail the conversion",
          result["listing_id"] == "L9", result)
    check("and says so", "box package size" in result["warning"], result["warning"])

    log = stub_with_item(boxed, offer_price="8.99")
    auction.convert_to_auction("o1", 4.99)
    puts = item_puts(log)
    check("$8.99 card goes back to envelope size",
          len(puts) == 1 and puts[0]["packageWeightAndSize"] == envelope, puts)
    check("envelope size set before the fixed-price listing ends",
          step_index(log, is_item_put) < step_index(log, lambda e: e[1].endswith("/withdraw")),
          [(m, u.rsplit("/", 2)[-2:]) for m, u, _ in log])
    check("eBay's extra package fields are kept", "dimensions" in puts[0]["packageWeightAndSize"])

    log = stub_with_item(boxed, offer_price="8.99", item_fails=True)
    try:
        auction.convert_to_auction("o1", 4.99)
        check("unreadable item stops an envelope conversion", False, "no exception")
    except RuntimeError:
        check("unreadable item stops an envelope conversion", True)
    check("and the fixed-price listing is left live",
          not any(u.endswith("/withdraw") for _, u, _ in log), [u for _, u, _ in log])

    log = stub_with_item(envelope)
    inner = auction.ebay_request

    def publish_refused(method, url, **kwargs):
        if url.endswith("auction-9/publish"):
            log.append((method, url, None))
            raise RuntimeError("400 Client Error: 25002 Please provide a valid Shipping Package type")
        if url.endswith("o1/publish"):
            log.append((method, url, None))

            class R:
                text = "{}"
                def json(self):
                    return {"listingId": "L-back"}
            return R()
        return inner(method, url, **kwargs)
    auction.ebay_request = publish_refused
    try:
        auction.convert_to_auction("o1", 9.99)
        check("failed auction publish raises", False, "no error")
    except RuntimeError as exc:
        check("failed auction publish puts the fixed-price listing back up",
              "L-back" in str(exc) and any(u.endswith("o1/publish") for _, u, _ in log), str(exc))
    check("and deletes the half-made auction offer",
          any(m == "DELETE" and u.endswith("auction-9") for m, u, _ in log),
          [(m, u) for m, u, _ in log])

    auction.ebay_request = fake_request

    print("\n3. Delete-and-relist removes the original")
    calls[:] = []
    auction.convert_to_auction("o1", 25.0, delete_original=True)
    check("a DELETE was sent", "DELETE" in [c[0] for c in calls], [c[0] for c in calls])

    print("\n4. A failed auction is reported loudly, not silently")
    def failing_request(method, url, **kwargs):
        class R:
            text = "{}"
            def json(self):
                if method == "GET":
                    return {"offerId": "o1", "sku": "card-1", "categoryId": "261328"}
                if method == "POST" and url.endswith("/offer"):
                    return {"errors": [{"message": "category does not allow auctions"}]}
                return {}
        return R()

    auction.ebay_request = failing_request
    try:
        auction.convert_to_auction("o1", 10.0)
        check("raises when the auction cannot be created", False, "no exception")
    except RuntimeError as exc:
        check("raises when the auction cannot be created", True)
        check("warns the card is now unlisted", "not listed right now" in str(exc), str(exc)[:90])

    print("\n5. An offer without a sku or category is refused before anything is ended")
    def bare_request(method, url, **kwargs):
        class R:
            text = "{}"
            def json(self):
                return {"offerId": "o1"} if method == "GET" else {}
        return R()

    auction.ebay_request = bare_request
    try:
        auction.convert_to_auction("o1", 10.0)
        check("refuses an offer it cannot rebuild", False, "no exception")
    except RuntimeError as exc:
        check("refuses an offer it cannot rebuild", "no sku or category" in str(exc), str(exc))

    print("\n" + ("ALL CHECKS PASSED" if not failures else "FAILED: " + ", ".join(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
