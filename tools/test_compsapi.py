"""CompsAPI tests. Every HTTP call is stubbed - no key or quota needed.

Run: python tools/test_compsapi.py
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings
from services import compsapi, price_sources, soldcomps
from tools import compare_comps as cc

failures = []


def check(label, condition, detail=""):
    print(("  PASS  " if condition else "  FAIL  ") + label + (" -> " + str(detail) if detail else ""))
    if not condition:
        failures.append(label)


class Reply:
    def __init__(self, payload, status=200, headers=None):
        self.payload, self.status_code = payload, status
        self.headers = headers or {}

    def json(self):
        return self.payload


def row(number, price, offer=False, sold="2026-12-05T10:00:00Z", title="topps card"):
    return {"item_id": str(number), "title": title, "price": price, "last_sold": sold,
            "best_offer": offer, "url": "https://www.ebay.com/itm/{}?nordt=true".format(number)}


def saved(number, price, offer=False, ended="2026-12-05"):
    return {"title": "topps card", "soldPrice": str(price), "endedAt": ended,
            "listingType": "sold", "bestOfferAccepted": offer,
            "url": "https://www.ebay.com/itm/{}?nordt=true".format(number)}


def refused(reply):
    compsapi.requests.get = lambda *a, **k: reply
    try:
        compsapi.fetch_window("x", "2026-12-01", "2026-12-08")
    except compsapi.CompsApiError as error:
        return error
    return None


def main():
    settings.COMPSAPI_KEY = "test"
    seen = {}

    def fake_get(url, headers=None, params=None, timeout=None):
        seen.update(url=url, headers=headers, params=params)
        return Reply({"items": [row(1, 10.0), row(2, 7.5, offer=True)], "next_page": False})

    compsapi.requests.get = fake_get
    reply = compsapi.fetch_window("topps card", "2026-12-01", "2026-12-08")
    check("key sent in the header, not the address",
          seen["headers"] == {"X-API-Key": "test"} and "test" not in str(seen["params"]))
    check("fixed dates and offers requested", seen["params"]["start"] == "2026-12-01"
          and seen["params"]["end"] == "2026-12-08" and seen["params"]["best_offer"] == "1")
    check("offer counts at the price paid", reply["items"][1]["boaAcceptedPrice"] == 7.5)
    check("dates are plain days", reply["items"][0]["endedAt"] == "2026-12-05")

    check("bad key stops the run", refused(Reply({}, 401)).stop)
    check("empty quota stops the run", refused(Reply({"error": "quota_reached"}, 429)).stop)
    check("one failed search does not", refused(Reply({}, 503)).stop is False)

    result = cc.compare("topps card", [saved(1, "10.00"), saved(2, 9, offer=True),
                                       saved(3, 12)], reply)
    check("matched on item number", (result["found"], result["saved"]) == (2, 3), result)
    check("asking-price offer not held against it",
          (result["same_price"], result["priced"]) == (1, 1))
    check("real offer price recognised",
          result["offers_seen"] == 1 and result["offers_below_ask"] == 1)
    cut = cc.compare("topps card", [saved(1, 10), saved(9, 10, ended="2026-11-01")],
                     {"items": reply["items"] + [compsapi.to_item(
                         row(5, 4, sold="2026-12-02T00:00:00Z"))], "more": True})
    check("sales older than the reply reached are left out", cut["saved"] == 1, cut)

    print("\nPricing: CompsAPI first, SoldComps only when it cannot answer")
    compsapi.CACHE_PATH = str(Path(tempfile.mkdtemp()) / "ca.json")
    soldcomps.CACHE_PATH = str(Path(tempfile.mkdtemp()) / "sc.json")
    settings.SOLDCOMPS_API_KEY = "sc"
    price_sources.ebay_browse_search = lambda *a, **k: []
    calls, waits, state = [], [], {"reply": None}
    compsapi.time.sleep = waits.append

    def serve(url, headers=None, params=None, timeout=None):
        if "compsapi" in url:
            calls.append("main")
            reply = state["reply"]
            return reply.pop(0) if isinstance(reply, list) else reply
        calls.append("backup")
        return Reply({"items": [dict(saved(n, 30), title=params["keyword"])
                                for n in range(3)]})

    compsapi.requests.get = serve     # the same requests module both services use

    def price(title):
        del calls[:]
        for source in (price_sources.compsapi, price_sources.soldcomps):
            quote = source({"comp_query_override": title})
            if quote:
                return quote["source"], quote["price"]
        return None

    def sales(title, *prices):
        return Reply({"items": [row(n, p, offer=n == 0, title=title)
                                for n, p in enumerate(prices)]},
                     headers={"X-Quota-Monthly": "100", "X-Quota-Used": "71"})

    one, two = "2025 Topps Chrome Cam Ward Refractor", "2025 Topps Chrome Travis Hunter Aqua"
    state["reply"] = sales(one, 8, 10, 12)
    check("priced from CompsAPI", price(one) == ("compsapi", 10.0) and calls == ["main"], calls)
    check("asked again, nothing spent", price(one) == ("compsapi", 10.0) and calls == [], calls)
    check("searches left shown", "29 of 100" in price_sources.sold_search_status()["text"])
    state["reply"] = sales(two)
    check("no sales is an answer, backup not spent", price(two) is None and calls == ["main"],
          calls)
    price(two)
    check("and it is remembered", calls == [], calls)

    three = "2025 Topps Chrome Joe Burrow Pulsar"
    state["reply"] = [Reply({}, 429, {"Retry-After": "5"}), sales(three, 4, 5, 6)]
    check("too fast: waits, then carries on",
          price(three) == ("compsapi", 5.0) and waits == [5.0], (calls, waits))

    state["reply"] = Reply({}, 503)
    check("outage falls to the backup",
          price("2025 Topps Chrome Brunson Gold") == ("soldcomps", 30.0), calls)
    shown = price_sources.sold_search_status()
    check("and the page says so", shown["warn"] and "backup" in shown["text"], shown)

    state["reply"] = Reply({"error": "quota_reached"}, 429)
    check("out of searches falls to the backup",
          price("2025 Topps Chrome Maxey Gold") == ("soldcomps", 30.0), calls)
    price("2025 Topps Chrome Jeanty Gold")
    check("and stops asking for a while", calls == ["backup"], calls)
    settings.COMPSAPI_KEY = ""
    check("no key: backup alone, no warning",
          price("2025 Topps Chrome Egbuka Gold") == ("soldcomps", 30.0)
          and not price_sources.sold_search_status()["warn"])

    print("\n{}".format("FAILED: " + ", ".join(failures) if failures else "All passed."))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
