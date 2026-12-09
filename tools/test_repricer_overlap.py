"""Repricer page: a card ticked both for a price update and for conversion is flagged.

Runs pages/1_Repricer.py through Streamlit's AppTest with listings already priced.
No eBay calls and no buttons that send anything are pressed.

Run: python tools/test_repricer_overlap.py
"""

import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import offline_env  # noqa: F401,E402  (placeholder keys; must come before settings)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core.reprice_history as history  # noqa: E402

# Never read or write the real reprice history.
history.HISTORY_PATH = os.path.join(tempfile.mkdtemp(prefix="overlap_test_"), "history.json")

from streamlit.testing.v1 import AppTest  # noqa: E402

failures = []


def check(label, condition, detail=""):
    print(("  PASS  " if condition else "  FAIL  ") + label + (" -> " + str(detail) if detail else ""))
    if not condition:
        failures.append(label)


def started(days_ago):
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def listing(offer_id, title, price, suggested, days):
    return {"offer_id": offer_id, "listing_id": "L" + offer_id, "title": title,
            "price": price, "suggested": suggested, "basis": "sold", "detail": "",
            "category_id": "261328", "start_time": started(days), "card_data": {},
            "price_data": {"estimated_price": suggested, "count": 9, "basis": "sold"}}


# O1 has sat 60 days at $30: in the price list as a cut AND pre-ticked to convert.
# O2 is fresh with a sold-comp raise: price list only.
PRICED = [listing("O1", "Sitting Card", 30.0, 24.0, 60),
          listing("O2", "Fresh Card", 10.0, 14.0, 3)]


def page_with(price_ticks):
    at = AppTest.from_file(str(ROOT / "pages" / "1_Repricer.py"), default_timeout=60)
    at.session_state["listings"] = list(PRICED)
    at.session_state["priced"] = [dict(r) for r in PRICED]
    for offer_id in price_ticks:
        at.session_state["pick_" + offer_id] = True
    at.run()
    return at


def overlap_warnings(at):
    return [w.value for w in at.warning if "ticked both" in str(w.value)]


def button_labels(at):
    return [b.label for b in at.button]


def main():
    print("\n1. Same card ticked in both lists")
    at = page_with(["O1", "O2"])
    check("page runs", not at.exception, [e.value for e in at.exception])
    warnings = overlap_warnings(at)
    check("warned in both sections", len(warnings) == 2, warnings)
    check("names the card", warnings and "Sitting Card" in warnings[0], warnings)
    check("says both buttons skip it", warnings and "skip" in warnings[0], warnings)
    labels = button_labels(at)
    check("convert button leaves it out", "Convert 0 to auction" in labels, labels)
    check("price update leaves it out, keeps the other card",
          "Update 1 live listing(s) on eBay" in labels, labels)

    print("\n2. Ticked for conversion only")
    at = page_with(["O2"])
    check("no warning", not overlap_warnings(at), overlap_warnings(at))
    labels = button_labels(at)
    check("converts it", "Convert 1 to auction" in labels, labels)
    check("price update unchanged", "Update 1 live listing(s) on eBay" in labels, labels)

    print("\n3. Convert table keeps its identity (and typed bids) between runs")
    # Two sitting cards of nearly the same age. Ages are recounted every run, so the
    # older one can change between runs - which used to reorder the table, make it a
    # new widget, and wipe every opening bid typed into it.
    pair = [listing("A", "Card A", 30.0, 24.0, 60), listing("B", "Card B", 31.0, 25.0, 61)]
    at = AppTest.from_file(str(ROOT / "pages" / "1_Repricer.py"), default_timeout=60)
    at.session_state["listings"] = list(pair)
    at.session_state["priced"] = [dict(r) for r in pair]
    at.run()

    def editor_state(at):
        proto = at.get("arrow_data_frame")[0].proto
        return proto.id, list(at.session_state["convert_table"][1]["Title"])

    first_id, first_order = editor_state(at)
    at.session_state["priced"] = [dict(pair[0], start_time=started(62)), dict(pair[1])]
    at.run()
    second_id, second_order = editor_state(at)
    check("ages crossing does not reorder the table", first_order == second_order,
          (first_order, second_order))
    check("same widget, so typed bids survive", first_id == second_id, (first_id, second_id))

    at.session_state["priced"] = [dict(pair[0], price=28.0, start_time=started(62)), dict(pair[1])]
    at.run()
    third_id, _ = editor_state(at)
    table = at.session_state["convert_table"][1]
    check("a real change (new price) rebuilds the table", third_id != second_id
          and 28.0 in list(table["Price"]), list(table["Price"]))

    print("\n{} failure(s)".format(len(failures)))
    for label in failures:
        print("  - " + label)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
