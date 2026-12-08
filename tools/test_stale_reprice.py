"""Checks for sitting-listing repricing (core.reprice.apply_staleness). Run directly."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.reprice import apply_staleness, movers, stale_cut_price  # noqa: E402

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
failures = []


def check(name, condition):
    print(("PASS " if condition else "FAIL ") + name)
    if not condition:
        failures.append(name)


def row(price, suggested, listed_days, basis="sold", repriced=None, **extra):
    start = (NOW - timedelta(days=listed_days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    base = dict(price=price, suggested=suggested, basis=basis, start_time=start,
                repriced_days_ago=repriced, offer_id="o1", title="t")
    base.update(extra)
    return base


def run(rows, stale=21, cut=15, auction=45):
    return apply_staleness(rows, stale, cut, auction, now=NOW)


# A sitting card whose comps say raise: never raised, cut instead.
r = run([row(20.0, 30.0, 40)])[0]
check("sitting + comps say raise -> not raised", r["suggested"] < 20.0)
check("sitting + comps say raise -> cut ~15% on .99", r["suggested"] == 16.99)
check("sitting + raise -> raise_held", r["raise_held"] and r["stale"])
check("comp kept as comp_suggested", r["comp_suggested"] == 30.0)
check("delta negative", r["delta"] < 0)

# Sitting card, comps say much lower: go to comps.
r = run([row(20.0, 10.0, 30)])[0]
check("sitting + comps lower than cut -> comp price", r["suggested"] == 10.0)

# Sitting card, comps slightly lower than current but above the cut: take the cut.
r = run([row(20.0, 19.0, 30)])[0]
check("sitting + small comp drop -> at least the cut", r["suggested"] == 16.99)

# Fresh listing with a sold-comp raise: raise allowed.
r = run([row(20.0, 30.0, 5)])[0]
check("fresh + sold raise -> raise kept", r["suggested"] == 30.0 and not r["stale"])

# Fresh listing, raise from asking prices only: held at current.
r = run([row(20.0, 30.0, 5, basis="asking")])[0]
check("fresh + asking raise -> held", r["suggested"] == 20.0 and r["raise_held"])
check("held row has zero delta", r["delta"] == 0)

# Fresh listing, drop: passes through.
r = run([row(20.0, 12.0, 5, basis="asking")])[0]
check("fresh + drop -> comp", r["suggested"] == 12.0)

# A reprice restarts the clock.
r = run([row(20.0, 30.0, 60, repriced=3)])[0]
check("recent reprice -> not sitting", not r["stale"] and r["suggested"] == 30.0)

# Auction pick after the auction threshold.
check("50 days -> auction pick", run([row(20.0, 25.0, 50)])[0]["auction_pick"])
check("30 days -> no auction pick", not run([row(20.0, 25.0, 30)])[0]["auction_pick"])

# Unknown start date: comps only (minus asking-price raise rule).
r = run([dict(price=20.0, suggested=30.0, basis="sold", offer_id="x", title="t")])[0]
check("no start time -> not sitting", not r["stale"] and r["suggested"] == 30.0)

# Errors pass through untouched.
r = run([dict(price=20.0, suggested=None, error="boom")])[0]
check("error row untouched", r.get("error") == "boom" and "stale" not in r)

# Cut price edge cases.
check("cut of $1.50 stays above floor", stale_cut_price(1.50, 15) >= 0.99)
check("cut of $1.00 -> 0.99 floor", stale_cut_price(1.00, 15) == 0.99)
check("cut is always lower", all(stale_cut_price(p, 5) < p for p in (2.0, 3.49, 9.99, 120.0)))

# movers: sitting rows show even under the min-change filter and with sold_only.
small = run([row(20.0, 19.5, 30, basis="asking")])
check("sitting small cut survives min_change 50", len(movers(small, min_change_pct=50)) == 1)
check("sitting survives sold_only", len(movers(small, min_change_pct=50, sold_only=True)) == 1)
held = run([row(20.0, 30.0, 5, basis="asking")])
check("held raise (0%) not a mover", movers(held, min_change_pct=0) == [])

# Re-applying is stable (comp_suggested is the input, not the adjusted price).
once = run([row(20.0, 30.0, 40)])
twice = run(once)
check("idempotent", once[0]["suggested"] == twice[0]["suggested"])

print("\n{} failure(s)".format(len(failures)))
sys.exit(1 if failures else 0)
