"""CompsAPI trial tests. Every HTTP call is stubbed - no key or quota needed.

Run: python tools/test_compsapi.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings
from services import compsapi, price_sources
from tools import compare_comps as cc

failures = []


def check(label, condition, detail=""):
    print(("  PASS  " if condition else "  FAIL  ") + label + (" -> " + str(detail) if detail else ""))
    if not condition:
        failures.append(label)


class Reply:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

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
    check("not used for pricing yet",
          not any("compsapi" in s.__name__ for s in price_sources.SOLD_SOURCES))

    print("\n{}".format("FAILED: " + ", ".join(failures) if failures else "All passed."))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
