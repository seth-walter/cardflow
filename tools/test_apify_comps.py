"""Apify sold-comps tests. Every HTTP call is stubbed: no token or credit is used.

Run: python tools/test_apify_comps.py
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings
import services.apify_comps as ac
import services.price_sources as sources
import services.soldcomps as sc

failures = []


def check(name, ok, detail=""):
    print("  {}  {}{}".format("ok  " if ok else "FAIL", name, "" if ok else " -> {}".format(detail)))
    if not ok:
        failures.append(name)


TITLE = "2025 Donruss Travis Hunter Downtown"


def sale(price, title=TITLE, **extra):
    return dict({"title": title, "soldPrice": str(price), "soldCurrency": "USD",
                 "endedAt": "2026-12-20", "listingType": "buy_it_now",
                 "isBestOfferAccepted": False, "itemId": "1"}, **extra)


class Response:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def json(self):
        if self.payload is None:
            raise ValueError("not json")
        return self.payload


def reset(payload, status=200):
    folder = Path(tempfile.mkdtemp())
    ac.CACHE_PATH, ac.USAGE_PATH = str(folder / "c.json"), str(folder / "u.json")
    ac._problem, ac._paused_until = "", 0.0
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        if isinstance(payload, Exception):
            raise payload
        return Response(payload, status)
    ac.requests.post = post
    return calls


def main():
    settings.APIFY_TOKEN = "test-token"
    settings.APIFY_ACTOR = "caffein.dev/ebay-sold-listings"
    settings.APIFY_RESULTS_PER_CARD, settings.APIFY_PRICE_PER_RESULT = 20, 0.004
    settings.APIFY_MONTHLY_BUDGET = 5.0
    settings.SOLDCOMPS_MIN_COMPS, settings.SOLDCOMPS_OFFER_MODE = 2, "include"
    settings.SOLDCOMPS_API_KEY = ""

    print("\n1. Only trustworthy sales set the price")
    mixed = [sale(200), sale(210), sale(220),
             sale(900, isBestOfferAccepted=True, listingType="best_offer_accepted"),
             sale(950, title=TITLE + " PSA 10"), sale(940, title=TITLE + " Gem Mint 10"),
             sale(930, title=TITLE + " BGS 9.5"),
             sale(5, soldPriceMax="400"), sale(1, soldCurrency="GBP")]
    calls = reset(mixed)
    quote = sources.apify_sold({"comp_query_override": TITLE})
    check("median of the three clean sales", quote and quote["price"] == 210.0, quote)
    check("three comps counted", quote["count"] == 3, quote)
    check("labelled as sold", quote["basis"] == "sold" and quote["source"] == "apify", quote)
    check("a graded card uses only graded sales",
          [i["soldPrice"] for i in ac.usable(mixed, TITLE + " PSA 10")] == ["950", "940", "930"])
    check("PSA in a raw title without a grade is kept", not ac.GRADED.search("Hunter PSA ready"))
    check("a card number is not a grade", not ac.GRADED.search("2025 Topps Chrome #10 Hunter /99"))

    print("\n2. The request")
    url, sent = calls[0]
    check("tool address", "caffein.dev~ebay-sold-listings/run-sync" in url, url)
    check("token is in the header, not the address",
          sent["headers"]["Authorization"] == "Bearer test-token"
          and "test-token" not in url + str(sent["params"]))
    check("charge capped", sent["params"]["maxTotalChargeUsd"] == 0.09, sent["params"])
    check("asks for 20 results over 90 days",
          sent["json"]["count"] == 20 and sent["json"]["daysToScrape"] == settings.SOLDCOMPS_DAYS)

    print("\n3. Cached and counted")
    sources.apify_sold({"comp_query_override": TITLE})
    check("second look is free", len(calls) == 1, len(calls))
    check("spend counts every result billed", ac.spent_this_month() == round(9 * 0.004, 2))
    check("markdowns can read the cache", ac.cached_summary(TITLE)["price"] == 210.0)

    print("\n4. The budget stops it, out loud")
    calls = reset([sale(10), sale(11)])
    settings.APIFY_MONTHLY_BUDGET = 0.05
    check("no lookup past the budget", ac.fetch_sold(TITLE) is None and not calls)
    check("the page is told", "budget" in ac.status()["problem"], ac.status())
    settings.APIFY_MONTHLY_BUDGET = 5.0

    print("\n5. Failures fall through, out loud")
    for status, word in ((401, "APIFY_TOKEN"), (402, "credit"), (403, "credit")):
        calls = reset({"error": {}}, status)
        check("{} gives no price".format(status), ac.fetch_sold(TITLE) is None)
        check("{} explained".format(status), word in ac.status()["problem"], ac.status())
        ac.fetch_sold("another card")
        check("{} pauses further calls".format(status), len(calls) == 1, len(calls))
    for payload, status in ((None, 200), ({}, 200), ({}, 500),
                            (ac.requests.ConnectionError("down"), 200)):
        reset(payload, status)
        check("bad reply is safe and explained",
              ac.fetch_sold(TITLE) is None and ac.status()["problem"], (payload, status))
    calls = reset([])
    check("no sales found is not an error",
          ac.fetch_sold(TITLE) is None and not ac.status()["problem"])

    print("\n6. Off without a token, and in the right place")
    settings.APIFY_TOKEN = ""
    calls = reset(mixed)
    check("no token, no call", ac.fetch_sold(TITLE) is None and not calls)
    check("no token, no warning", ac.status()["problem"] == "" and not ac.status()["on"])
    order = [s.__name__ for s in sources.SOLD_SOURCES]
    check("tried before SoldComps", order.index("apify_sold") < order.index("soldcomps"), order)
    check("after free sources", order.index("own_sales") < order.index("apify_sold"), order)

    print("\n" + ("ALL CHECKS PASSED" if not failures else "FAILED: " + ", ".join(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
