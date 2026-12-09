"""Offline test: repricing across $20 switches the shipping policy and package size.

No eBay calls: every request is stubbed.

Run: python tools/test_reprice_shipping.py
"""

import copy
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import offline_env  # noqa: F401,E402  (placeholder keys; must come before settings)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings  # noqa: E402

settings.EBAY_FULFILLMENT_POLICY_ID_UNDER_20 = "ENV"
settings.EBAY_FULFILLMENT_POLICY_ID_OVER_20 = "BOX"

import services.ebay_listings as listings  # noqa: E402
import services.ebay_trading as trading  # noqa: E402
from services.ebay_inventory import get_package_details  # noqa: E402

failures = []


def check(label, condition, detail=""):
    print(("  PASS  " if condition else "  FAIL  ") + label + (" -> " + str(detail) if detail else ""))
    if not condition:
        failures.append(label)


ENVELOPE = get_package_details(10)
BOXED = get_package_details(50)


def stub_inventory(offer, item):
    """Fake ebay_request for one offer + its inventory item; records every PUT."""
    puts = []

    def fake_request(method, url, **kwargs):
        if method != "GET":
            puts.append((url, kwargs.get("json")))

        class R:
            text = "{}"

            def json(self):
                if method == "GET":
                    return copy.deepcopy(item if "/inventory_item/" in url else offer)
                return {}
        return R()

    listings.ebay_request = fake_request
    return puts


def offer_on(policy, price, fmt="FIXED_PRICE"):
    terms = {"paymentPolicyId": "PAY"}
    if policy is not None:
        terms["fulfillmentPolicyId"] = policy
    return {"offerId": "o1", "sku": "card-1", "status": "PUBLISHED", "format": fmt,
            "listing": {"listingId": "1"}, "availableQuantity": 1,
            "listingPolicies": terms,
            "pricingSummary": {"price": {"value": "{:.2f}".format(price), "currency": "USD"}}}


def item_with(package):
    return {"sku": "card-1", "product": {"title": "t"}, "packageWeightAndSize": package}


def offer_put(puts):
    return next((body for url, body in puts if "/offer/" in url), None)


def item_put(puts):
    return next((body for url, body in puts if "/inventory_item/" in url), None)


def test_rule():
    print("\n1. Which listings switch")
    f = listings.shipping_policy_for
    check("envelope -> boxed above $20", f("ENV", 25) == "BOX")
    check("boxed -> envelope at $20 and under", f("BOX", 15) == "ENV" and f("BOX", 20) == "ENV")
    check("$20.00 stays envelope", f("ENV", 20) is None)
    check("no change when already right", f("ENV", 12) is None and f("BOX", 30) is None)
    check("hand-picked policy left alone", f("CUSTOM", 50) is None)
    check("no policy left alone", f("", 50) is None and f(None, 50) is None)


def test_inventory_path():
    print("\n2. Inventory API reprice")
    puts = stub_inventory(offer_on("ENV", 18), item_with(ENVELOPE))
    listings.update_offer_price("o1", 25.0)
    body = offer_put(puts)
    check("$18 -> $25 moves to boxed policy",
          body["listingPolicies"]["fulfillmentPolicyId"] == "BOX", body["listingPolicies"])
    check("other policies kept", body["listingPolicies"]["paymentPolicyId"] == "PAY")
    check("price sent", body["pricingSummary"]["price"]["value"] == "25.00")
    item = item_put(puts)
    check("package switched to box size", item and item["packageWeightAndSize"] == BOXED, item)
    check("box size sent only after the boxed policy is on",
          "/offer/" in puts[0][0] and "/inventory_item/" in puts[1][0], [u for u, _ in puts])
    check("read-only sku not sent on item", item and "sku" not in item)

    puts = stub_inventory(offer_on("BOX", 30), item_with(dict(BOXED, shippingIrregular=False)))
    listings.update_offer_price("o1", 15.0)
    check("$30 -> $15 moves to envelope",
          offer_put(puts)["listingPolicies"]["fulfillmentPolicyId"] == "ENV")
    package = item_put(puts)["packageWeightAndSize"]
    check("package switched to envelope size",
          {k: v for k, v in package.items() if k != "shippingIrregular"} == ENVELOPE, package)
    check("eBay's own package fields kept", package.get("shippingIrregular") is False, package)
    check("envelope size sent before the envelope policy",
          "/inventory_item/" in puts[0][0] and "/offer/" in puts[1][0], [u for u, _ in puts])

    puts = stub_inventory(offer_on("ENV", 18), item_with(
        {"weight": {"value": 8.0, "unit": "OUNCE"}, "shippingIrregular": False,
         "dimensions": {"width": 4.0, "length": 6.0, "height": 1.0, "unit": "INCH"}}))
    listings.update_offer_price("o1", 25.0)
    check("already box size as eBay returns it (8.0, extra fields): item not rewritten",
          item_put(puts) is None, item_put(puts))

    def refusing(method, url, **kwargs):
        if method == "PUT" and "/inventory_item/" in url:
            raise RuntimeError("25007 Package weight is over the weight limit for service 3 oz")
        return base(method, url, **kwargs)

    puts = stub_inventory(offer_on("ENV", 18), item_with(ENVELOPE))
    base = listings.ebay_request
    listings.ebay_request = refusing
    result = listings.update_offer_price("o1", 25.0)
    check("eBay refusing the box size still reprices onto boxed",
          offer_put(puts)["listingPolicies"]["fulfillmentPolicyId"] == "BOX")
    check("and reports it", "25007" in result.get("package_warning", ""), result)

    puts = stub_inventory(offer_on("ENV", 10), item_with(ENVELOPE))
    listings.update_offer_price("o1", 14.0)
    check("same side of $20: policy unchanged",
          offer_put(puts)["listingPolicies"]["fulfillmentPolicyId"] == "ENV")
    check("same side of $20: item not touched", item_put(puts) is None)

    puts = stub_inventory(offer_on("CUSTOM", 10), item_with(ENVELOPE))
    listings.update_offer_price("o1", 40.0)
    check("custom policy kept", offer_put(puts)["listingPolicies"]["fulfillmentPolicyId"] == "CUSTOM")
    check("custom policy: item not touched", item_put(puts) is None)

    puts = stub_inventory(offer_on(None, 10), item_with(ENVELOPE))
    listings.update_offer_price("o1", 40.0)
    check("no policy: none added", "fulfillmentPolicyId" not in offer_put(puts)["listingPolicies"])

    puts = stub_inventory(offer_on("ENV", 18), item_with(BOXED))
    listings.update_offer_price("o1", 25.0)
    check("package already right: item not rewritten", item_put(puts) is None)


def stub_trading(profile_id):
    sent = []

    def fake_call(name, body, token=None):
        sent.append((name, body))
        if name == "GetItem":
            if profile_id is None:
                return "<GetItemResponse><Ack>Success</Ack><Item></Item></GetItemResponse>"
            return ("<GetItemResponse><Ack>Success</Ack><Item><SellerProfiles>"
                    "<SellerShippingProfile><ShippingProfileID>{}</ShippingProfileID>"
                    "<ShippingProfileName>x</ShippingProfileName></SellerShippingProfile>"
                    "<SellerPaymentProfile><PaymentProfileID>PAY</PaymentProfileID>"
                    "</SellerPaymentProfile></SellerProfiles></Item></GetItemResponse>"
                    ).format(profile_id)
        return "<ReviseFixedPriceItemResponse><Ack>Success</Ack></ReviseFixedPriceItemResponse>"

    trading._call = fake_call
    return sent


def revise_body(sent):
    return next(body for name, body in sent if name == "ReviseFixedPriceItem")


def test_trading_path():
    print("\n3. Listings made outside CardFlow (Trading API)")
    sent = stub_trading("ENV")
    result = trading.revise_listing_price("111", 25.0)
    body = revise_body(sent)
    check("envelope -> boxed profile sent",
          "<ShippingProfileID>BOX</ShippingProfileID>" in body, body)
    check("box package sent", '<PackageDepth unit="in">1</PackageDepth>' in body
          and '<WeightMinor unit="oz">8</WeightMinor>' in body, body)
    check("result names the new policy", result["shipping_policy"] == "BOX")

    sent = stub_trading("BOX")
    body = revise_body(sent) if trading.revise_listing_price("111", 12.0) else ""
    check("boxed -> envelope profile sent", "<ShippingProfileID>ENV</ShippingProfileID>" in body)
    check("envelope package sent", '<PackageDepth unit="in">0.2</PackageDepth>' in body
          and '<WeightMinor unit="oz">3</WeightMinor>' in body, body)

    for profile, price, label in (("ENV", 15.0, "same side of $20"),
                                  ("CUSTOM", 40.0, "custom profile"),
                                  (None, 40.0, "no business policy")):
        sent = stub_trading(profile)
        trading.revise_listing_price("111", price)
        body = revise_body(sent)
        check("{}: price only".format(label),
              "SellerProfiles" not in body and "ShippingPackageDetails" not in body
              and "{:.2f}".format(price) in body, body)


def main():
    test_rule()
    test_inventory_path()
    test_trading_path()
    print("\n{} failure(s)".format(len(failures)))
    for label in failures:
        print("  - " + label)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
