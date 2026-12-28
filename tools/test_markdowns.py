"""Checks for the daily markdown plan (core.markdowns, services.markdown_service).

No eBay calls: competitors, values and the price-update functions are all fakes.
Run directly.
"""

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import markdowns  # noqa: E402
from core.markdowns import build_plan, plan_row, same_version  # noqa: E402

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
TITLE = "2023 Topps Chrome Julio Rodriguez #1 Refractor"
failures = []


def check(name, condition):
    print(("PASS " if condition else "FAIL ") + name)
    if not condition:
        failures.append(name)


def listing(price=20.0, days=30, title=TITLE, repriced=None, **extra):
    start = (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    base = dict(price=price, start_time=start, title=title, offer_id="o1",
                listing_id="111", repriced_days_ago=repriced, listing_type="FixedPriceItem")
    base.update(extra)
    return base


def comp(price, title=TITLE, item_id="999"):
    return {"price": price, "title": title, "item_id": item_id, "url": "u"}


def value(price, review=False):
    return {"price": price, "source": "soldcomps", "needs_review": review,
            "review_reasons": ["thin comps"] if review else []}


def plan(lst, val=None, comps=None, **rules):
    return plan_row(lst, val, comps, now=NOW, **rules)


# ---- candidacy
check("13 days -> not sitting", plan(listing(days=13))["action"] == "skip")
check("14 days -> sitting", plan(listing(days=14), value(20), [])["action"] == "markdown")
check("auction skipped", plan(listing(listing_type="Chinese"))["reason"] == "auction")
check("repriced 3 days ago -> clock restarted, skip",
      plan(listing(days=60, repriced=3))["action"] == "skip")
check("repriced 20 days ago -> sitting again",
      plan(listing(days=60, repriced=20), value(20), [])["action"] == "markdown")
check("cooldown applies even if sitting rule relaxed",
      "repriced" in plan(listing(days=60, repriced=5), stale_days=1)["reason"])
check("no start time -> skip", plan(dict(listing(), start_time=""))["action"] == "skip")

# ---- target from competitors
r = plan(listing(20.0), value(20), [comp(19.25), comp(19.80, item_id="2")])
check("just under cheapest comparable", r["target"] == 19.24 and r["basis"] == "competitor")
check("ticked by default", r["ticked"])
r = plan(listing(20.0), value(20), [comp(5.0, item_id="111"), comp(19.25)])
check("own listing ignored", r["target"] == 19.24)
r = plan(listing(20.0), value(20), [comp(21.0)])
check("already cheapest -> skip", r["action"] == "skip" and "cheapest" in r["reason"])

# ---- different versions ignored
check("different serial run", same_version(TITLE + " /99", TITLE + " /25") == "different print run")
check("numbered vs not", same_version(TITLE + " 12/99", TITLE) == "different print run")
check("same serial run matches", same_version(TITLE + " 12/99", TITLE + " #/99") is None)
check("auto vs non-auto", same_version(TITLE, TITLE + " Auto") == "auto vs non-auto")
check("graded vs raw", same_version(TITLE, "PSA 10 " + TITLE) == "graded vs raw")
check("different grade", same_version("PSA 9 " + TITLE, "PSA 10 " + TITLE) == "different grade")
check("same grade matches", same_version("PSA 10 " + TITLE, TITLE + " PSA 10 Gem Mint") is None)
check("lot", same_version(TITLE, "Lot of 5 " + TITLE) == "lot")
check("parallel vs base", same_version(TITLE, TITLE.replace(" Refractor", "")) == "different parallel")
check("other colour", same_version(TITLE, TITLE + " Gold") == "different parallel")
check("team colour is not a parallel",
      same_version("2023 Topps Rafael Devers #5 Red Sox", "2023 Topps Rafael Devers #5") is None)
check("different year", same_version(TITLE, TITLE.replace("2023", "2024")) == "different year")
check("different card number",
      same_version("2026 ESCO x LISA #50 PRESS PLAY /99", "2026 ESCO x LISA Press Play #48 21/99")
      == "different card number")
check("card number written differently still matches",
      same_version("2026 Topps Chrome F1 Kimi Antonelli #139 Blue Checker Flag /150",
                   "2026 Topps Chrome F1 #097/150 Kimi Antonelli Blue Checker Flag # 139") is None)
check("set code matches", same_version("One Piece Kuzan #OP16-063 R Manga",
                                       "One Piece Kuzan (Manga) R OP16-063 NM") is None)
check("named parallel (RayWave) vs plain refractor",
      same_version(TITLE, TITLE + " RayWave") == "different parallel")
r = plan(listing(20.0), value(20), [comp(3.0, TITLE + " Lot"), comp(4.0, TITLE + " Auto"),
                                    comp(5.0, "PSA 10 " + TITLE), comp(19.0)])
check("versions filtered before choosing cheapest", r["target"] == 18.99 and r["comparables"] == 1)

# ---- fallback stale cut
r = plan(listing(20.0), value(20), [])
check("no comparable -> stale cut, <=10%", r["basis"] == "stale cut" and 18.0 <= r["target"] < 20.0)
check("stale cut never over 10%", r["cut_pct"] <= 10.0)

# ---- caps and floors
r = plan(listing(20.0), value(20), [comp(10.0)])
check("10% weekly cap", r["target"] == 18.0 and "capped" in r["reason"])
r = plan(listing(20.0), value(21), [comp(15.0)], max_cut_pct=50)
check("floor = 80% of sold comps", r["target"] == 16.8 and r["floor"] == 16.8)
r = plan(listing(20.0), None, [comp(15.0)], max_cut_pct=50)
check("no comps -> floor 80% of current", r["target"] == 16.0 and r["floor"] == 16.0)
r = plan(listing(20.0), value(30), [comp(19.0)])
check("floor above current -> skip, never raise", r["action"] == "skip" and "floor" in r["reason"])
r = plan(listing(1.05), None, [comp(0.10)], max_cut_pct=90, floor_ratio=0.1)
check("never below $0.99", r["target"] == 0.99)
check("$0.99 listing skipped", plan(listing(0.99))["action"] == "skip")
for price in (1.5, 3.0, 9.99, 20.0, 49.0, 120.0, 500.0):
    for comps_ in ([], [comp(price * 0.5)], [comp(price * 0.97)], [comp(price * 2)]):
        for val in (None, value(price * 0.5), value(price * 2)):
            r = plan(listing(price), val, comps_)
            if r["action"] == "markdown":
                ok = r["target"] < price and r["target"] >= max(0.99, r["floor"]) \
                    and r["cut_pct"] <= 10.01
                if not ok:
                    check("invariant at {} {} {}".format(price, comps_, val), False)
check("invariants: never raise, never under floor, never >10%", True)

# ---- unticked holds
r = plan(listing(150.0), value(150), [])
check("$100+ unticked with reason", not r["ticked"] and "100" in r["untick_reason"])
r = plan(listing(20.0), value(20, review=True), [])
check("needs_review unticked with reason", not r["ticked"] and "thin comps" in r["untick_reason"])

# ---- build_plan
p = build_plan([listing(20.0), listing(150.0, offer_id="o2", listing_id="2"),
                listing(5.0, days=2, offer_id="o3", listing_id="3")],
               {"o1": value(20), "o2": value(150)}, {"o1": [comp(19.0)]}, now=NOW)
check("plan rows", len(p["rows"]) == 2 and p["rows"][0]["ticked"])
check("plan totals", p["total_cut"] == round(sum(r["cut"] for r in p["rows"]), 2)
      and p["ticked_cut"] == 1.01)
check("skip counted", sum(p["skipped"].values()) == 1)

# ---- apply (fakes only)
from services import markdown_service as ms  # noqa: E402
from core import reprice_history  # noqa: E402

tmp = tempfile.mkdtemp()
reprice_history.HISTORY_PATH = os.path.join(tmp, "hist.json")
ms.LOG_PATH = os.path.join(tmp, "log.json")
ms.PLAN_PATH = os.path.join(tmp, "plan.json")
calls = []


def fake_update(offer_id, price):
    calls.append(("update", offer_id, price))
    if offer_id == "boom":
        raise RuntimeError("400 Client Error: refused")
    if offer_id == "flaky":
        raise RuntimeError("500 Server Error")


def fake_revise(listing_id, price):
    calls.append(("revise", listing_id, price))


built = build_plan(
    [listing(20.0), listing(10.0, offer_id="", listing_id="legacy1"),
     listing(30.0, offer_id="boom", listing_id="b1"),
     listing(40.0, offer_id="flaky", listing_id="f1")],
    {}, {}, now=NOW)
built["built_at"] = "2026-12-21T07:00:00"
keys = [r["key"] for r in built["rows"]]
results = ms.apply_markdowns(built, keys, prices={"o1": 18.5}, update=fake_update,
                             revise=fake_revise, save=True)
by = {r["key"]: r for r in results}
check("inventory listing updated at edited price", by["o1"]["ok"] and ("update", "o1", 18.5) in calls)
check("legacy listing revised via Trading", by["itemlegacy1"]["ok"]
      and any(c[0] == "revise" and c[1] == "legacy1" for c in calls))
check("4xx reported, not retried", not by["boom"]["ok"] and "Client Error" in by["boom"]["error"]
      and not any(c[0] == "revise" and c[1] == "b1" for c in calls))
check("5xx falls back to Trading", by["flaky"]["ok"] and "legacy" in by["flaky"]["note"])
check("recorded in reprice history", reprice_history.lookup("o1")["price"] == 18.5
      and reprice_history.lookup("o1")["previous_price"] == 20.0)
check("failure not recorded", reprice_history.lookup("boom") is None)
log = json.load(open(ms.LOG_PATH, encoding="utf-8"))
check("log written for every row", len(log) == 4 and all("at" in e for e in log))
check("plan saved with applied marks", ms.load_plan(ms.PLAN_PATH)["rows"][0].get("applied_at"))

calls.clear()
again = ms.apply_markdowns(built, ["o1"], update=fake_update, revise=fake_revise, save=False)
check("already applied is not sent twice", not again[0]["ok"] and not calls)
again = ms.apply_markdowns(built, ["boom"], prices={"boom": 31.0}, update=fake_update,
                           revise=fake_revise, save=False)
check("raise refused", not again[0]["ok"] and "not below" in again[0]["error"] and not calls)

stale = build_plan([listing(20.0, offer_id="o9")], {}, {}, now=NOW)
stale["built_at"] = "2020-01-01T00:00:00"
reprice_history.record("o9", 19.0, previous_price=20.0)
again = ms.apply_markdowns(stale, ["o9"], update=fake_update, revise=fake_revise, save=False)
check("row repriced since plan built is refused", not again[0]["ok"] and not calls)

# ---- cached sold value never calls the API
import requests  # noqa: E402
from services import compsapi, soldcomps  # noqa: E402
from config import settings  # noqa: E402


def no_network(*args, **kwargs):
    raise AssertionError("network call during markdown valuation")


real_get = requests.get
requests.get = no_network
soldcomps.CACHE_PATH = os.path.join(tmp, "sc.json")
compsapi.CACHE_PATH = os.path.join(tmp, "ca.json")
try:
    check("no cache entry -> None, no request",
          ms.cached_sold_value({"comp_query_override": TITLE}) is None)
    from core.listing_builder import build_comp_query
    query = build_comp_query({"comp_query_override": TITLE})
    with open(soldcomps.CACHE_PATH, "w", encoding="utf-8") as handle:
        json.dump({"{}|{}d".format(query.lower(), settings.SOLDCOMPS_DAYS): {
            "fetched_at": (datetime.utcnow() - timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%S"),
            "summary": {"price": 12.5, "low": 10, "high": 15, "count": 6}}}, handle)
    q = ms.cached_sold_value({"comp_query_override": TITLE})
    check("20-day-old cache entry still used for the floor", q and q["price"] == 12.5)
    with open(compsapi.CACHE_PATH, "w", encoding="utf-8") as handle:
        json.dump({compsapi.cache_key(query): {
            "fetched_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S"),
            "summary": {"price": 11.0, "low": 10, "high": 12, "count": 6}}}, handle)
    q = ms.cached_sold_value({"comp_query_override": TITLE})
    check("a saved CompsAPI search comes first", q and q["price"] == 11.0)
finally:
    requests.get = real_get

print("\n{} failure(s)".format(len(failures)))
sys.exit(1 if failures else 0)
