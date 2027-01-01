"""The post-publish webhook: sending, never twice, the Webhooks page and the publish switch.

Uses a throwaway server on a free port. Nothing reaches eBay or your real webhook.

Run: python tools/test_webhook.py
"""

import json
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

WORK = Path(tempfile.mkdtemp())
os.environ["SESSION_STATE_PATH"] = str(WORK / "session_cards.json")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import offline_env  # noqa: F401,E402  (placeholder keys; must come before settings)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core.scan_session as scan_session
import services.ebay_inventory as inventory
import services.ebay_offers as offers
import services.ebay_trading as trading
from config import settings
from services import webhook

ROOT = Path(__file__).resolve().parents[1]
failures = []
received = []
answer = {"code": 200, "body": b"{}"}
saved = {}
webhook.save_env_value = lambda key, value: saved.__setitem__(key, value)   # not the real .env


def check(label, condition, detail=""):
    print(("  PASS  " if condition else "  FAIL  ") + label
          + (" -> " + str(detail).encode("ascii", "replace").decode() if detail else ""))
    if not condition:
        failures.append(label)


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        received.append((self.path, self.headers.get("Content-Type"),
                         json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        self.send_response(answer["code"])
        if answer["code"] == 302:
            self.send_header("Location", "/elsewhere")
        self.end_headers()
        self.wfile.write(answer["body"])

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 0), Receiver)
threading.Thread(target=server.serve_forever, daemon=True).start()
LIVE = "http://127.0.0.1:{}/enqueue".format(server.server_port)
with socket.socket() as probe:
    probe.bind(("127.0.0.1", 0))
    OFFLINE = "http://127.0.0.1:{}/enqueue".format(probe.getsockname()[1])


def item(number):
    return "https://www.ebay.com/itm/{}".format(number)


def drain():
    for _ in range(150):
        if not webhook.pending():
            return
        time.sleep(0.1)


def text(at):
    return "\n".join(str(e.value) for e in list(at.markdown) + list(at.caption)
                     + list(at.info) + list(at.error) + list(at.success))


def button(at, label):
    return [b for b in at.button if str(b.label).startswith(label)]


def test_service():
    print("\n1. Sending")
    settings.WEBHOOK_URL = LIVE
    settings.WEBHOOK_MIN_PRICE = 20.0
    check("sent", webhook.send(item(1), 25)["status"] == webhook.SENT)
    check("exact JSON body", received[-1] == ("/enqueue", "application/json",
                                              {"url": item(1), "price": 25.0}), received[-1])
    again = webhook.send("http://www.ebay.com/itm/Some-Card/1?hash=x", 25)
    check("same listing, other link form: not sent twice",
          again["status"] == webhook.SKIPPED and len(received) == 1, again)
    webhook._log_path = ""   # as after a restart
    check("remembered after a restart", webhook.result_for(item(1))["status"] == webhook.SENT)

    for code, body, expected in ((500, b"boom", webhook.ERROR), (302, b"", webhook.ERROR),
                                 (409, b"", webhook.SKIPPED)):
        answer.update(code=code, body=body)
        check("HTTP {} is {}".format(code, expected),
              webhook.send(item(2), 30)["status"] == expected)
    answer.update(code=200, body=b'{"status": "skipped"}')
    check("a skipped answer", webhook.send(item(3), 30)["status"] == webhook.SKIPPED)
    answer["body"] = b"ok"
    settings.WEBHOOK_URL = OFFLINE
    check("offline is an error, not a crash", webhook.send(item(4), 30)["status"] == webhook.ERROR)
    settings.WEBHOOK_URL = LIVE
    check("and can be tried again", webhook.send(item(4), 30)["status"] == webhook.SENT)

    count = len(received)
    threads = [threading.Thread(target=webhook.send, args=(item(5), 30)) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check("eight clicks at once send one", len(received) == count + 1, len(received) - count)

    print("\n2. Settings")
    check("default by price", webhook.wanted(20) and not webhook.wanted(19.99))
    check("good URLs", not webhook.check_url(LIVE) and not webhook.check_url(""))
    check("bad URLs", all(webhook.check_url(u) for u in
                          ("127.0.0.1:3000", "ftp://x/y", "http://", "http://a b/", "http://a:x/")))
    settings.WEBHOOK_URL = ""
    check("blank URL turns it off", not webhook.wanted(500))


def test_auto_publish():
    print("\n3. Auto-published cards")
    settings.WEBHOOK_URL = LIVE
    received.clear()
    scan_session.auto_publish_holds = lambda card: []
    scan_session.learn_from_published = lambda *a, **k: ""
    scan_session.publish_offer = lambda offer_id: {"listingId": offer_id}
    session = scan_session.ScanSession()
    session.auto_publish = True
    for number, price in ((101, 45.0), (102, 5.0)):
        card = {"id": str(number), "offer_id": str(number), "price": price, "title": "Card"}
        session.cards.append(card)
        session._cards_by_id[card["id"]] = card
        session._maybe_auto_publish(card["id"])
    drain()
    check("only the one over the minimum is sent",
          [r[2] for r in received] == [{"url": item(101), "price": 45.0}], received)


def test_page():
    print("\n4. Webhooks page")
    from streamlit.testing.v1 import AppTest
    received.clear()
    settings.WEBHOOK_URL = LIVE
    trading.fetch_all_active_listings = lambda: [
        {"listing_id": "201", "title": "Cheap", "price": 5.0, "view_url": item(201)},
        {"listing_id": "202", "title": "Dear $ card", "price": 80.0, "view_url": item(202)},
        {"listing_id": "203", "title": "At the line", "price": 20.0, "view_url": "",
         "listing_type": "Chinese"},
        {"listing_id": "204", "title": "No price", "price": None, "view_url": item(204)}]
    at = AppTest.from_file(str(ROOT / "pages" / "5_Webhooks.py"), default_timeout=60).run()
    check("opens", not at.exception and at.text_input[0].value == LIVE, at.exception)
    button(at, "Scan Listings")[0].click().run()
    check("only matching listings", len(button(at, "Send to Webhook")) == 2
          and "Cheap" not in text(at), [b.label for b in at.button])
    button(at, "Send to Webhook")[0].click().run()
    check("no exception", not at.exception, [e.value for e in at.exception])
    check("dearest row sent", received[-1][2] == {"url": item(202), "price": 80.0}, received)
    done = button(at, "Sent")
    check("row is done and disabled", len(done) == 1 and done[0].disabled
          and ">Sent</span>" in text(at))

    at.text_input[0].set_value(OFFLINE).run()
    check("URL saved", saved.get("WEBHOOK_URL") == OFFLINE and settings.WEBHOOK_URL == OFFLINE)
    button(at, "Send to Webhook")[0].click().run()
    check("error shown with a retry", len(button(at, "Try again")) == 1
          and "nothing is answering" in text(at))
    at.text_input[0].set_value("nonsense").run()
    check("bad URL refused", settings.WEBHOOK_URL == OFFLINE
          and any("must look like" in str(e.value) for e in at.error))
    at.number_input[0].set_value(50.0).run()
    check("minimum saved and applied without a rescan", saved.get("WEBHOOK_MIN_PRICE") == "50"
          and "At the line" not in text(at))
    settings.WEBHOOK_MIN_PRICE = 20.0


def test_publish():
    print("\n5. Publishing from the review screen")
    from streamlit.testing.v1 import AppTest
    import streamlit as st
    inventory.create_or_replace_inventory_item = lambda **k: {}
    offers.update_offer_full = lambda **k: {}
    offers.bulk_publish_offers = lambda ids: {"responses": [
        {"offerId": i, "statusCode": 200, "listingId": i} for i in ids]}
    offers.get_listing_url = lambda offer_id: ""   # falls back to the listing number

    def draft(number, price):
        return {"id": "card{}".format(number), "status": "draft", "offer_id": str(number),
                "sku": "s{}".format(number), "title": "Card {}".format(number), "price": price,
                "category_id": "261328", "category_name": "Trading Card Singles",
                "card_data": {"card_category": "sports"}, "price_data": {}, "image_urls": []}

    def launch(cards):
        Path(settings.SESSION_STATE_PATH).write_text(json.dumps({"cards": cards}))
        st.cache_resource.clear()
        return AppTest.from_file(str(ROOT / "CardFlow.py"), default_timeout=60).run()

    def switch(at, number):
        return at.toggle(key="webhook_card{}".format(number))

    received.clear()
    settings.WEBHOOK_URL = LIVE
    at = launch([draft(301, 25.0), draft(302, 5.0), draft(303, 30.0), draft(304, 6.0)])
    check("no exception", not at.exception, [e.value for e in at.exception])
    check("on from the minimum price", [switch(at, n).value for n in (301, 302, 303, 304)]
          == [True, False, True, False])
    at.number_input(key="price_card302").set_value(22.0).run()
    check("follows a price edit", switch(at, 302).value is True)
    switch(at, 303).set_value(False).run()
    switch(at, 304).set_value(True).run()
    at.number_input(key="price_card303").set_value(90.0).run()
    check("your own choice sticks", switch(at, 303).value is False and switch(at, 304).value)
    button(at, "Select all")[0].click().run()
    button(at, "Publish selected")[0].click().run()
    drain()
    check("published", any("Published all 4" in str(s.value) for s in at.success),
          [s.value for s in at.success])
    check("sends what is switched on, at the edited price",
          sorted((r[2]["url"], r[2]["price"]) for r in received)
          == [(item(301), 25.0), (item(302), 22.0), (item(304), 6.0)], received)
    at.run()
    at.radio(key="card_view").set_value("Live").run()
    check("live rows say so", text(at).count("Webhook sent") == 3)

    print("\n6. Webhook offline while publishing")
    settings.WEBHOOK_URL = OFFLINE
    at = launch([draft(401, 25.0)])
    button(at, "Select all")[0].click().run()
    button(at, "Publish selected")[0].click().run()
    check("publish still succeeds", any("Published all 1" in str(s.value) for s in at.success)
          and not at.error and not at.exception)
    shown = [str(t.value) for t in at.toast]
    drain()
    at.run()
    shown += [str(t.value) for t in at.toast]
    check("one small warning", len(shown) == 1 and "Webhook failed" in shown[0], shown)
    at.run()
    check("and not again", not at.toast)


test_service()
test_auto_publish()
test_page()
test_publish()
print("\n" + ("ALL CHECKS PASSED" if not failures else "FAILED: " + ", ".join(failures)))
sys.exit(1 if failures else 0)
