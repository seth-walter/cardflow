"""Auto-publish and the price safety checks behind it. No network.

Run: python tools/test_auto_publish.py
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tools.offline_env  # noqa: F401  (placeholder keys before settings load)

from config import settings
import core.scan_session as scan_session
import services.price_sources as sources
import services.pricing_service as pricing
from core.batch_processor import ROUTE_EBAY, auto_publish_holds
from services.ebay_auction import cheap_clear_out, choose_listing_format
from services.value_signals import value_signals

failures = []


def check(label, condition, detail=""):
    print(("  PASS  " if condition else "  FAIL  ") + label + (" -> " + str(detail) if detail else ""))
    if not condition:
        failures.append(label)


BASE = {"card_category": "sports", "year": "2025", "brand": "Topps", "set": "Topps Chrome",
        "player_athlete": "Cooper Flagg", "card_number": "251", "parallel": "Refractor",
        "autographed": "No", "is_graded": False}

GOOD_CARD = {"route": ROUTE_EBAY, "offer_id": "123", "price": 24.99, "price_basis": "sold",
             "price_confidence": "high", "needs_review": False, "title_warnings": [],
             "value_signals": [], "title": "2025 Topps Chrome Cooper Flagg #251 Refractor RC"}


def main():
    print("\n1. Premium-version signals")
    check("plain refractor has none", value_signals(BASE) == [], value_signals(BASE))
    check("serial-numbered", value_signals(dict(BASE, serial_number="12/25"))
          == ["serial-numbered /25"], value_signals(dict(BASE, serial_number="12/25")))
    check("one-of-one", "one-of-one" in value_signals(dict(BASE, serial_number="1/1")))
    check("autograph field", "autograph" in value_signals(dict(BASE, autographed="Yes")))
    check("auto in the title", "autograph" in value_signals(BASE, "Cooper Flagg RC Auto"))
    check("'Automatic' is not an auto",
          "autograph" not in value_signals(BASE, "Automatic Payments Insert"))
    graded = value_signals(dict(BASE, is_graded=True, grader="PSA", grade="10"))
    check("graded with its grade", "graded PSA 10" in graded, graded)
    check("SSP", "ssp" in value_signals(dict(BASE, variant="SSP Image Variation")))
    check("patch from title", "patch" in value_signals(BASE, "RPA Patch Auto /99"))
    check("no repeats", len(value_signals(dict(BASE, autographed="Yes"), "Auto")) == 1)

    print("\n2. What auto-publishes and what waits")
    check("a clean confident card goes", auto_publish_holds(GOOD_CARD) == [],
          auto_publish_holds(GOOD_CARD))
    check("asking-price basis waits",
          any("asking" in h for h in auto_publish_holds(dict(GOOD_CARD, price_basis="ask"))))
    check("flagged price waits",
          "price needs review" in auto_publish_holds(dict(GOOD_CARD, needs_review=True)))
    check("medium confidence waits",
          "price needs review" in auto_publish_holds(dict(GOOD_CARD, price_confidence="medium")))
    check("title warning waits",
          "title warning" in auto_publish_holds(dict(GOOD_CARD, title_warnings=["x"])))
    check("a possible hit waits",
          "autograph" in auto_publish_holds(dict(GOOD_CARD, value_signals=["autograph"])))
    over = auto_publish_holds(dict(GOOD_CARD, price=settings.AUTO_PUBLISH_MAX))
    check("at the review line waits", any("review line" in h for h in over), over)
    check("just under the line goes",
          auto_publish_holds(dict(GOOD_CARD, price=settings.AUTO_PUBLISH_MAX - 0.01)) == [])
    check("no draft, no publish", auto_publish_holds(dict(GOOD_CARD, offer_id="")) != [])

    print("\n3. A possible hit never defaults to a $1.99 auction")
    plan = choose_listing_format({"basis": "sold", "count": 9}, 12.0,
                                 signals=["serial-numbered /25"])
    check("fixed price", plan["format"] == "FIXED_PRICE", plan)
    check("reason names the signal", "/25" in plan["reason"], plan["reason"])
    plan = choose_listing_format({"basis": "sold", "count": 9, "price": 12.0}, 12.0)
    check("a plain cheap card still auctions", plan["format"] == "AUCTION", plan)

    print("\n4. Sold price cross-checked against live asks")
    settings.COMPSAPI_KEY = ""
    settings.SOLDCOMPS_API_KEY = ""
    settings.PRICECHARTING_TOKEN = ""
    sources.OWN_SALES_PATH = str(Path(tempfile.mkdtemp()) / "none.json")
    original_sold = list(pricing.SOLD_SOURCES)

    def sold_at(price, count=8, low=None, high=None):
        def _source(card_data):
            return {"source": "stub_sold", "basis": "sold", "price": price,
                    "low": low or price * 0.9, "high": high or price * 1.1, "count": count}
        pricing.SOLD_SOURCES[:] = [_source]

    def asks(median_price, count=6):
        sources.ebay_browse_search = lambda q, limit=12: [{}] * count
        sources.summarize_comps = lambda items: {
            "count": count, "median": median_price, "low": median_price * 0.8,
            "high": median_price * 1.3, "examples": []}

    sold_at(5.0)
    asks(60.0)
    flagged = pricing.get_price_estimate(dict(BASE, comp_query_override="x"))
    check("$5 sold vs $60 asks is held", flagged["needs_review"] is True)
    check("reason explains it", any("different version" in r for r in flagged["review_reasons"]),
          flagged["review_reasons"])
    check("the price itself is untouched", flagged["estimated_price"] == 5.0)

    asks(9.0)
    fine = pricing.get_price_estimate(dict(BASE, comp_query_override="x"))
    check("$5 sold vs $9 asks is fine", fine["needs_review"] is False, fine["review_reasons"])

    sold_at(1.0)
    asks(4.0)
    tiny = pricing.get_price_estimate(dict(BASE, comp_query_override="x"))
    check("a few dollars gap on a cheap card is noise", tiny["needs_review"] is False,
          tiny["review_reasons"])

    sold_at(5.0)
    asks(60.0, count=1)
    lone = pricing.get_price_estimate(dict(BASE, comp_query_override="x"))
    check("one lone ask is not evidence", lone["needs_review"] is False)

    def boom(q, limit=12):
        raise RuntimeError("eBay down")
    sources.ebay_browse_search = boom
    down = pricing.get_price_estimate(dict(BASE, comp_query_override="x"))
    check("eBay search down does not break pricing", down["estimated_price"] == 5.0)
    pricing.SOLD_SOURCES[:] = original_sold

    print("\n5. The scan session publishes, holds, and survives a failed publish")
    folder = Path(tempfile.mkdtemp())
    front, back = folder / "a.jpg", folder / "b.jpg"
    front.write_bytes(b"x")
    back.write_bytes(b"y")
    published = []

    def fake_publish(offer_id):
        published.append(offer_id)
        return {"listingId": "998877"}

    scan_session.publish_offer = fake_publish
    scan_session.learn_from_published = lambda *a, **k: ""
    session = scan_session.ScanSession(persist_path="")

    def add(card_id, **fields):
        card = dict(GOOD_CARD, id=card_id, index=0, status=scan_session.STATUS_DRAFT,
                    front_path=str(front), back_path=str(back), **fields)
        session.cards.append(card)
        session._cards_by_id[card_id] = card

    session.auto_publish = True
    add("card0001")
    session._maybe_auto_publish("card0001")
    card = session.get_card("card0001")
    check("published", card["status"] == scan_session.STATUS_PUBLISHED, card["status"])
    check("marked automatic", card.get("auto_published") is True)
    check("listing link kept", card.get("listing_url", "").endswith("/998877"))
    check("scans archived", not front.exists() and (folder / "published" / "a.jpg").exists())

    add("card0002", value_signals=["serial-numbered /10"])
    session._maybe_auto_publish("card0002")
    card = session.get_card("card0002")
    check("possible hit stays a draft", card["status"] == scan_session.STATUS_DRAFT)
    check("hold says why", "serial-numbered /10" in card.get("auto_hold", []), card.get("auto_hold"))
    check("nothing sent to eBay for it", published == ["123"], published)

    session.auto_publish = False
    add("card0003")
    session._maybe_auto_publish("card0003")
    check("toggle off holds everything",
          session.get_card("card0003")["status"] == scan_session.STATUS_DRAFT)
    check("and says so", "auto-publish is off" in session.get_card("card0003")["auto_hold"])

    session.auto_publish = True
    scan_session.publish_offer = lambda offer_id: {"errors": [{"message": "bad photo"}]}
    add("card0004")
    session._maybe_auto_publish("card0004")
    card = session.get_card("card0004")
    check("failed publish stays a draft", card["status"] == scan_session.STATUS_DRAFT)
    check("failure shown as a hold",
          any("bad photo" in h for h in card.get("auto_hold", [])), card.get("auto_hold"))

    print("\n6. Sure-cheap cards with fuzzy comps go to a $1.99 auction")
    thin = {"source": "soldcomps", "basis": "sold", "needs_review": True, "count": 2,
            "high": 14.0, "estimated_price": 9.0}
    check("thin comps, all cheap: clear out", cheap_clear_out(thin, 9.0))
    plan = choose_listing_format(thin, 9.0)
    check("auctioned", plan["format"] == "AUCTION", plan)
    check("at the $1.99 default", plan["start_price"] == settings.AUCTION_DEFAULT_START, plan)
    check("reason says why", "unclear" in plan["reason"], plan["reason"])
    asks_only = dict(thin, basis="ask", source="ebay_active")
    check("asking-price comps, all cheap: clear out", cheap_clear_out(asks_only, 9.0))
    for label, data, value in [
            ("unsure identity", dict(thin, identity_doubts=["parallel unclear"]), 9.0),
            ("asks far above sales", dict(thin, ask_flagged=True), 9.0),
            ("no comps at all", dict(thin, source="fallback", basis="none"), 9.99),
            ("a comp at the auction line", dict(thin, high=settings.AUCTION_UNDER), 9.0),
            ("priced at the line", dict(thin, high=20.0), settings.AUCTION_UNDER)]:
        check(label + " is not a clear-out", not cheap_clear_out(data, value))
        check(label + " stays fixed price",
              choose_listing_format(data, value)["format"] == "FIXED_PRICE")
    check("a possible hit never clears out",
          choose_listing_format(thin, 9.0, signals=["autograph"])["format"] == "FIXED_PRICE")
    clearing_card = dict(GOOD_CARD, listing_format="AUCTION", price=9.0, price_basis="ask",
                         needs_review=True, price_confidence="low", price_data=thin)
    check("a clear-out auction auto-publishes", auto_publish_holds(clearing_card) == [],
          auto_publish_holds(clearing_card))
    check("the same card at fixed price waits",
          auto_publish_holds(dict(clearing_card, listing_format="FIXED_PRICE")) != [])

    print("\n7. Scans are turned upright by picking the upright candidate")
    from PIL import Image
    import base64 as b64
    import io as _io
    import services.orientation as orientation
    upright = Image.new("RGB", (250, 350), (250, 250, 250))
    upright.paste((220, 20, 20), (0, 0, 60, 60))     # marker: top-left when upright
    sideways = upright.rotate(-90, expand=True)       # fed through turned 90 clockwise
    path = Path(tempfile.mkdtemp()) / "side.jpg"
    sideways.save(path, quality=95)

    def pick_marked(content, model=""):
        images = [c for c in content if c.get("type") == "input_image"]
        for label, item in zip("ABCD", images):
            data = b64.b64decode(item["image_url"].split(",", 1)[1])
            r, g, b = Image.open(_io.BytesIO(data)).convert("RGB").getpixel((5, 5))
            if r > 150 and g < 100:
                return '{"upright": "%s", "confidence": "high"}' % label
        return '{"upright": "Z"}'

    from core.scanned_image import ScannedImage
    orientation.vision.complete = pick_marked
    degrees, confidence = orientation.detect_rotation(ScannedImage(str(path)))
    turned = sideways.rotate(-degrees, expand=True)
    check("turns the sideways scan upright", degrees == 270, degrees)
    check("marker back at top-left", turned.getpixel((5, 5))[0] > 150, turned.getpixel((5, 5)))
    check("confidence passed through", confidence == "high", confidence)
    orientation.vision.complete = lambda content, model="": '{"upright": "Z"}'
    check("a nonsense answer leaves it alone",
          orientation.detect_rotation(ScannedImage(str(path))) == (0, "unchecked"))

    def broken(content, model=""):
        raise RuntimeError("model down")
    orientation.vision.complete = broken
    check("a failed call leaves it alone",
          orientation.detect_rotation(ScannedImage(str(path))) == (0, "unchecked"))
    check("an unsure photo holds the card",
          any("upright" in h for h in auto_publish_holds(
              dict(GOOD_CARD, orientation={"front": "high", "back": "medium"}))))
    check("sure photos don't",
          auto_publish_holds(dict(GOOD_CARD, orientation={"front": "high", "back": "high"})) == [])

    print("\n{} failure(s)".format(len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
