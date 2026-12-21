"""Offline test for the CollX pile: cheap cards skip eBay and export for Card Dealer Pro.

Covers the price routing, the scan session statuses, moving a card back to eBay, the
CSV export with and without CDP's template, and the export button in the app.
No OpenAI/eBay/Cloudinary calls.

Run: python tools/test_collx.py
"""

import csv
import json
import os
import sys
import tempfile
import time
from pathlib import Path

# Button labels carry symbols (▶) that the Windows console's cp1252 cannot print.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

WORK = Path(tempfile.mkdtemp(prefix="collx_test_"))
os.environ["SESSION_STATE_PATH"] = str(WORK / "session_cards.json")
os.environ["COLLX_UNDER"] = "20"
os.environ["COLLX_EXPORT_DIR"] = str(WORK / "exports")
os.environ["CDP_TEMPLATE_PATH"] = str(WORK / "no_template_yet.csv")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import offline_env  # noqa: F401,E402  (placeholder keys; must come before settings)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core.batch_processor as bp  # noqa: E402
import core.scan_ledger as scan_ledger  # noqa: E402
import core.scan_session as scan_session_module  # noqa: E402
from config import settings  # noqa: E402
from core.scan_session import STATUS_COLLX, STATUS_DRAFT, STATUS_EXPORTED, ScanSession  # noqa: E402
from services import cdp_export  # noqa: E402

scan_ledger.LEDGER_PATH = str(WORK / "test_ledger.json")

failures = []


def check(label, condition, detail=""):
    print(("  PASS  " if condition else "  FAIL  ") + label + (" -> " + str(detail) if detail else ""))
    if not condition:
        failures.append(label)


CARD_DATA = {
    "card_category": "sports", "sport": "Baseball", "year": "2024", "manufacturer": "Topps",
    "card_set": "Topps Chrome", "player_athlete": "Sample Player", "card_number": "12",
    "parallel_variety": "Refractor", "serial_number": "Unknown", "rookie": True,
    "autographed": False, "is_graded": False, "condition_estimate": "Near Mint",
}


class FakeScan:
    def __init__(self, name):
        self.name = name


def stub_pipeline(price, needs_review=False):
    """Replace every outside call in process_scanned_card; returns the eBay call log."""
    calls = []
    bp._vision_data_url = lambda f, rotation=0: "data:" + f.name
    bp.generate_card_data = lambda *a, **k: json.dumps(CARD_DATA)
    for name in ("enrich_pokemon_card_data", "enrich_sports_card_data", "apply_catalog"):
        setattr(bp, name, lambda data, *a: data)
    bp.enrich_one_piece_card_data = lambda data, *a: data
    bp.recheck_serial = lambda data, *a: data
    bp.build_seo_title = lambda data, extra: "2024 Topps Chrome Sample Player #12 Refractor RC"
    bp.get_price_estimate = lambda data: {
        "estimated_price": price, "source": "soldcomps", "basis": "sold",
        "needs_review": needs_review, "review_reasons": ["thin comps"] if needs_review else [],
        "detail": "5 sales"}
    bp.build_description = lambda data, price_data: "desc"
    bp.get_category_suggestions = lambda query: []
    bp.resolve_category = lambda data, suggestions: ("261328", "Trading Card Singles")
    bp.upload_card_images = lambda front, back, **turns: ["https://img/front.jpg", "https://img/back.jpg"]
    bp.title_warnings = lambda data: []
    bp.create_or_replace_inventory_item = lambda **k: calls.append(("inventory", k["sku"]))

    def draft(**k):
        calls.append(("offer", k["sku"]))
        return {"offerId": "offer-" + k["sku"]}
    bp.create_draft_offer = draft
    bp.choose_listing_format = lambda price_data, value, signals=None: {"format": "AUCTION", "start_price": 0.99,
                                                          "duration": "DAYS_7", "reason": "test"}
    return calls


def test_routing():
    print("\n1. Price decides the route")
    check("threshold read from .env", settings.COLLX_UNDER == 20.0, settings.COLLX_UNDER)
    check("$5 goes to CollX", bp.goes_to_collx({"price": 5}))
    check("$19.99 goes to CollX", bp.goes_to_collx({"price": 19.99}))
    check("$20 stays on eBay", not bp.goes_to_collx({"price": 20}))
    check("flagged $5 stays on eBay", not bp.goes_to_collx({"price": 5, "needs_review": True}))
    saved = settings.COLLX_UNDER
    settings.COLLX_UNDER = 0
    check("threshold 0 turns it off", not bp.goes_to_collx({"price": 5}))
    settings.COLLX_UNDER = saved

    print("\n2. A cheap card skips the eBay draft")
    calls = stub_pipeline(4.50)
    result = bp.process_scanned_card(FakeScan("a.jpg"), FakeScan("b.jpg"))
    check("routed to CollX", result["route"] == bp.ROUTE_COLLX, result["route"])
    check("no eBay calls", calls == [], calls)
    check("no offer id", not result["offer_id"])
    check("photos still uploaded", len(result["image_urls"]) == 2)

    print("\n3. A $35 card and a flagged $4.50 card get drafts")
    calls = stub_pipeline(35.0)
    result = bp.process_scanned_card(FakeScan("c.jpg"), FakeScan("d.jpg"))
    check("$35 routed to eBay", result["route"] == bp.ROUTE_EBAY)
    check("$35 got inventory + offer", [c[0] for c in calls] == ["inventory", "offer"], calls)
    check("$35 has offer id and format", result["offer_id"] and result["listing_format"] == "AUCTION")
    calls = stub_pipeline(4.50, needs_review=True)
    result = bp.process_scanned_card(FakeScan("e.jpg"), FakeScan("f.jpg"))
    check("flagged card routed to eBay", result["route"] == bp.ROUTE_EBAY and len(calls) == 2, calls)


def fake_result(front, back=None, price=6.0):
    return {"sku": "sku-" + front.name, "offer_id": "", "route": bp.ROUTE_COLLX,
            "title": "Cheap card " + front.name, "description": "desc", "price": price,
            "needs_review": False, "category_id": "261328", "category_name": "Trading Card Singles",
            "card_name": "Sample Player", "card_data": dict(CARD_DATA), "price_data": {},
            "image_urls": ["https://img/front.jpg", "https://img/back.jpg"]}


def wait_until(predicate, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return predicate()


def test_session():
    print("\n4. The scan session files cheap cards in the CollX pile")
    from PIL import Image
    inbox = WORK / "inbox"
    inbox.mkdir()
    for i, shade in enumerate((40, 120)):
        Image.new("RGB", (60, 84), (shade, 30, 90)).save(inbox / "s{}.jpg".format(i), "JPEG")
    scan_session_module.process_scanned_card = fake_result
    session = ScanSession()
    session.enqueue_paths([inbox / "s0.jpg", inbox / "s1.jpg"])
    check("card reached the pile", wait_until(
        lambda: session.cards and session.cards[0]["status"] == STATUS_COLLX),
        session.cards[0]["status"] if session.cards else "none")
    check("stats count the pile", session.stats()["collx"] == 1, session.stats())

    card_id = session.cards[0]["id"]
    session.mark_exported([card_id], str(WORK / "x.csv"))
    check("marked exported", session.cards[0]["status"] == STATUS_EXPORTED)

    seen = []
    scan_session_module.create_ebay_draft = lambda card: (
        seen.append(card["title"]) or {"route": bp.ROUTE_EBAY, "offer_id": "offer-9",
                                       "listing_format": "FIXED_PRICE"})
    check("move to eBay accepted", session.move_to_ebay(card_id))
    check("now an eBay draft", session.cards[0]["status"] == STATUS_DRAFT
          and session.cards[0]["offer_id"] == "offer-9", session.cards[0]["status"])
    check("draft built from the card", seen == ["Cheap card s0.jpg"], seen)
    check("a draft cannot be moved again", not session.move_to_ebay(card_id))


def read_rows(path):
    with open(path, encoding="utf-8", newline="") as handle:
        return list(csv.reader(handle))


def test_export():
    print("\n5. Export without CDP's template uses CardFlow's columns")
    card = fake_result(FakeScan("e1.jpg"), price=7.0)
    card["title"] = "Edited title"
    result = cdp_export.write_export([card], out_dir=str(WORK / "exports"),
                                     template_path=str(WORK / "missing.csv"))
    rows = read_rows(result["path"])
    header, row = rows[0], dict(zip(rows[0], rows[1]))
    check("default header", header[:3] == ["Title", "Player", "Year"], header)
    check("edited title exported", row["Title"] == "Edited title")
    check("price as money", row["Price"] == "7.00", row["Price"])
    check("player from card data", row["Player"] == "Sample Player")
    check("'Unknown' serial left blank", row["Serial Number"] == "", row["Serial Number"])
    check("rookie flag", row["Rookie"] == "Yes")
    check("both photo URLs", row["Front Image URL"].endswith("front.jpg")
          and row["Back Image URL"].endswith("back.jpg"))

    print("\n6. Export with CDP's template follows its header exactly")
    template = WORK / "cdp_template.csv"
    template.write_text("Player Name,Card #,Set Name,Year,Variant,Grade,List Price,Qty,"
                        "Image 1,Image 2,Weird Column\n", encoding="utf-8")
    result = cdp_export.write_export([card], out_dir=str(WORK / "exports"),
                                     template_path=str(template))
    rows = read_rows(result["path"])
    row = dict(zip(rows[0], rows[1]))
    check("template header kept", rows[0][0] == "Player Name" and rows[0][-1] == "Weird Column",
          rows[0])
    check("aliases matched", row["Card #"] == "12" and row["Set Name"] == "Topps Chrome"
          and row["Variant"] == "Refractor" and row["List Price"] == "7.00", row)
    check("images by position", row["Image 1"].endswith("front.jpg"))
    check("unknown column reported", result["unmatched_columns"] == ["Weird Column"],
          result["unmatched_columns"])
    check("ungraded card has no grade", row["Grade"] == "")

    try:
        cdp_export.write_export([], out_dir=str(WORK / "exports"))
        check("empty export refused", False)
    except ValueError:
        check("empty export refused", True)


def test_app():
    print("\n7. The app shows the pile and exports it")
    from streamlit.testing.v1 import AppTest

    pile_card = dict(fake_result(FakeScan("app1.jpg"), price=8.0), id="card0001", index=0,
                     status=STATUS_COLLX, front_name="app1.jpg", back_name="app2.jpg",
                     front_path="", back_path="", thumb_path="")
    Path(os.environ["SESSION_STATE_PATH"]).write_text(json.dumps({"cards": [pile_card]}),
                                                      encoding="utf-8")
    at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "CardFlow.py"),
                           default_timeout=60)
    at.run()
    check("app ran without exceptions", not at.exception, at.exception)
    text = "\n".join(str(m.value) for m in list(at.markdown) + list(at.caption))
    check("CollX pile badge shown", ">CollX pile<" in text)
    export = [b for b in at.button if b.label.startswith("Export 1 card")]
    check("export button shown", bool(export), [b.label for b in at.button])
    check("move to eBay button shown", any(b.label == "Move to eBay" for b in at.button))
    if export:
        export[0].click().run()
        check("no exception on export", not at.exception, at.exception)
        files = list((WORK / "exports").glob("cdp_import_*.csv"))
        check("export file written", bool(files))
        saved = json.loads(Path(os.environ["SESSION_STATE_PATH"]).read_text(encoding="utf-8"))
        check("card marked exported", saved["cards"][0]["status"] == STATUS_EXPORTED,
              saved["cards"][0]["status"])
        check("download button offered", any("Download cdp_import_" in str(b.label)
                                             for b in at.get("download_button")))


def main():
    test_routing()
    test_session()
    test_export()
    test_app()
    print("\n{} failure(s)".format(len(failures)))
    for label in failures:
        print("  - " + label)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
