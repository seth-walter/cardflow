"""Check compsapi.com against eBay sales already saved from sold-comps.com.

Each saved search is repeated on CompsAPI over the same dates, then matched sale by sale
on the eBay item number. Uses one CompsAPI search per card (100 free a month) and no
SoldComps searches. Replies are saved, so running it again costs nothing.

    python tools/compare_comps.py        # 30 cards
    python tools/compare_comps.py 10
"""

import json
import os
import re
import sys
import time
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings
from services import compsapi, soldcomps

SAVED = os.path.join(os.path.dirname(soldcomps.CACHE_PATH), "compsapi_cache.json")
MIN_SALES = 5
SECONDS_BETWEEN = 6.5     # the free plan allows 10 searches a minute
CARD = re.compile(r"\b(topps|donruss|panini|bowman|prizm|select|optic|upper deck|"
                  r"one piece|op\d\d|pokemon)\b", re.I)


def item_id(item):
    found = re.search(r"/itm/(?:[^/?]+/)?(\d+)", item.get("url") or "")
    return item.get("itemId") or (found.group(1) if found else "")


def money(value):
    try:
        return float(str(value).replace("$", "").replace(",", ""))
    except ValueError:
        return 0.0


def pick(cache, count):
    """The most recent saved card searches with enough sales to say something."""
    usable = [(entry["fetched_at"], key.rsplit("|", 1)[0], entry["items"])
              for key, entry in cache.items()
              if CARD.search(key) and sum(1 for i in entry.get("items") or []
                                          if i.get("endedAt") and item_id(i)) >= MIN_SALES]
    return sorted(usable, key=lambda row: row[0], reverse=True)[:count]


def compare(query, saved, reply):
    """How one card's sales line up between the two services."""
    theirs = reply["items"]
    # When there were more sales than fit in one reply, only the dates it covers count.
    since = min((i["endedAt"] for i in theirs), default="") if reply["more"] else ""
    ours = {item_id(i): i for i in saved if item_id(i) and i.get("endedAt")
            and (not since or i["endedAt"] > since)}
    found = {item_id(i): i for i in theirs}
    both = [(ours[key], found[key]) for key in ours if key in found]
    # An accepted offer saved without its real price only holds the asking price.
    known = [(a, b) for a, b in both
             if not a.get("bestOfferAccepted") or a.get("boaHydrated")]
    offers = [(a, b) for a, b in both if a.get("bestOfferAccepted")]
    prices = [(money(a.get("boaAcceptedPrice") or a.get("soldPrice")),
               money(b["soldPrice"])) for a, b in known]
    ours_price = soldcomps.summarise(list(ours.values()), query)
    theirs_price = soldcomps.summarise(theirs, query)
    return {
        "query": query, "saved": len(ours), "found": len(both), "returned": len(theirs),
        "priced": len(prices),
        "same_price": sum(1 for a, b in prices if abs(a - b) <= max(0.02, a * 0.01)),
        "offers": len(offers),
        "offers_seen": sum(1 for _, b in offers if b.get("bestOfferAccepted")),
        "offers_below_ask": sum(1 for a, b in offers
                                if money(b["soldPrice"]) < money(a.get("soldPrice")) - 0.01),
        "ours_price": ours_price and ours_price["price"],
        "theirs_price": theirs_price and theirs_price["price"],
    }


def load(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def share(part, whole):
    return "{} of {} ({:.0f}%)".format(part, whole, 100.0 * part / whole) if whole else "none"


def main():
    if not settings.COMPSAPI_KEY:
        raise SystemExit("No COMPSAPI_KEY in .env. Get a free key at compsapi.com first.")
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    replies, rows, asked = load(SAVED), [], False

    for _, query, saved in pick(load(soldcomps.CACHE_PATH), count):
        dates = sorted(i["endedAt"][:10] for i in saved if i.get("endedAt"))
        key = "{}|{}|{}".format(query, dates[0], dates[-1])
        if key not in replies:
            if asked:
                time.sleep(SECONDS_BETWEEN)
            asked = True
            try:
                replies[key] = compsapi.fetch_window(query, dates[0], dates[-1])
            except compsapi.CompsApiError as error:
                print("SKIPPED {}: {}".format(query, error), flush=True)
                if error.stop:
                    break
                continue
            with open(SAVED, "w", encoding="utf-8") as handle:
                json.dump(replies, handle)
        row = compare(query, saved, replies[key])
        rows.append(row)
        print("{found:>3}/{saved:<3} sales found  price {ours_price} -> {theirs_price}  "
              "{query}".format(**row), flush=True)

    if not rows:
        return

    def total(name):
        return sum(row[name] for row in rows)

    gaps = [abs(r["theirs_price"] / r["ours_price"] - 1) for r in rows
            if r["ours_price"] and r["theirs_price"]]
    print("\nCards compared:                    {}".format(len(rows)))
    print("SoldComps sales CompsAPI also has:  " + share(total("found"), total("saved")))
    print("Same price on those sales:          " + share(total("same_price"), total("priced")))
    print("Accepted offers it also spotted:    " + share(total("offers_seen"), total("offers")))
    print("Offers priced below the asking:     " + share(total("offers_below_ask"),
                                                        total("offers")))
    print("Cards only SoldComps could price:   {}".format(
        sum(1 for r in rows if r["ours_price"] and not r["theirs_price"])))
    print("Cards only CompsAPI could price:    {}".format(
        sum(1 for r in rows if r["theirs_price"] and not r["ours_price"])))
    if gaps:
        print("Typical gap in the final price:     {:.0%} (over 20% on {} of {})".format(
            median(gaps), sum(1 for g in gaps if g > 0.2), len(gaps)))


if __name__ == "__main__":
    main()
