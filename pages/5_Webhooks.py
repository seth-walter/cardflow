"""Webhooks: send live listings to a local automation service, one click each."""

import html
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings
from services import webhook
from services.ebay_listings import is_auction
from services.ebay_trading import fetch_all_active_listings
from utils import ui

ui.setup_page("Webhooks", "🔗",
              "Tell a program on your computer about your higher-priced live listings. New "
              "listings can be sent as they publish; send older ones from here.")

PILLS = {
    "": ("Not sent", "muted"),
    webhook.SENDING: ("Sending", "info"),
    webhook.SENT: ("Sent", "ok"),
    webhook.SKIPPED: ("Skipped", "warn"),
    webhook.ERROR: ("Error", "bad"),
}
COLUMNS = [5, 1.2, 1.5, 1.2, 1.8]

state = st.session_state
state.setdefault("webhook_listings", None)   # None until the first scan
state.setdefault("webhook_url_input", settings.WEBHOOK_URL)
state.setdefault("webhook_min_input", float(settings.WEBHOOK_MIN_PRICE))


def save(key: str, value) -> None:
    try:
        webhook.save_setting(key, value)
    except OSError as exc:
        state["webhook_save_error"] = (
            "Using the new setting for now, but it could not be saved to .env: {}".format(exc))


def save_url() -> None:
    state.pop("webhook_save_error", None)
    url = state["webhook_url_input"].strip()
    problem = webhook.check_url(url)
    if problem:
        state["webhook_save_error"] = problem + " Still using the old one."
    else:
        save("WEBHOOK_URL", url)


def save_min_price() -> None:
    state.pop("webhook_save_error", None)
    save("WEBHOOK_MIN_PRICE", float(state["webhook_min_input"]))


with st.container(border=True):
    setting_cols = st.columns([4, 1.5, 1.5], vertical_alignment="bottom")
    setting_cols[0].text_input(
        "Webhook URL", key="webhook_url_input", on_change=save_url,
        placeholder="http://127.0.0.1:3000/enqueue",
        help="Where listings are sent. Saved as soon as you press Enter. Leave it blank to "
             "turn webhooks off.")
    setting_cols[1].number_input(
        "Minimum price ($)", min_value=0.0, step=1.0, key="webhook_min_input",
        on_change=save_min_price,
        help="Only listings at this price or more show below, and new listings at this "
             "price or more are sent as they publish. Saved as soon as you change it.")
    if setting_cols[2].button("Scan Listings", type="primary", use_container_width=True,
                              help="Reads your live eBay listings. Nothing is sent and "
                                   "nothing on eBay changes."):
        try:
            with st.spinner("Reading your live listings..."):
                state["webhook_listings"] = fetch_all_active_listings()
        except Exception as exc:
            st.error(ui.md("Could not load listings: {}".format(exc)))

if state.get("webhook_save_error"):
    st.error(ui.md(state["webhook_save_error"]))
if not webhook.enabled():
    st.info("Webhooks are off. Enter a webhook URL to send listings.")

if state["webhook_listings"] is None:
    ui.empty_state("No listings loaded", "Press Scan Listings to find the ones worth sending.")
    st.stop()

min_price = settings.WEBHOOK_MIN_PRICE
rows = sorted((r for r in state["webhook_listings"] if (r.get("price") or 0) >= min_price),
              key=lambda r: -r["price"])
for row in rows:
    row["link"] = row.get("view_url") or webhook.listing_url(row.get("listing_id"))
sent = sum(webhook.result_for(r["link"]).get("status") in webhook.DONE for r in rows)

ui.stats([("Live listings", len(state["webhook_listings"])), ("At your price", len(rows)),
          ("Done", sent), ("Not sent", len(rows) - sent)],
         helps=["Everything live on eBay at the last scan, auctions included.",
                "Listings at the minimum price or more. Auctions count at their current bid.",
                "Already with the webhook, so they can't be sent twice.",
                "Still to send, including any that failed."])

if not rows:
    ui.empty_state("Nothing at this price",
                   "No live listing is at ${:,.2f} or more. Lower the minimum price to see "
                   "more.".format(min_price))
    st.stop()

page_cols = st.columns([1, 1, 4])
page_size = page_cols[0].selectbox("Per page", [25, 50, 100], index=0)
total_pages = max(1, (len(rows) + page_size - 1) // page_size)
page = page_cols[1].number_input("Page", 1, total_pages, 1, step=1)
start = (page - 1) * page_size

header_cols = st.columns(COLUMNS)
for col, name in zip(header_cols, ("Title", "Price", "Link", "Status")):
    col.markdown("<span class='cf-muted' style='font-size:0.8rem'>{}</span>".format(name),
                 unsafe_allow_html=True)

for row in rows[start:start + page_size]:
    result = webhook.result_for(row["link"])
    status = result.get("status", "")
    key = str(row.get("listing_id") or row["link"])
    cols = st.columns(COLUMNS, vertical_alignment="center")
    cols[0].markdown(ui.md(html.escape(row.get("title") or "Untitled")) + (
        " " + ui.pill("Auction", "info") if is_auction(row) else ""), unsafe_allow_html=True)
    cols[1].markdown(ui.money(row["price"]))
    cols[2].markdown('<a href="{}" target="_blank">View on eBay</a>'.format(
        html.escape(row["link"], quote=True)), unsafe_allow_html=True)
    status_slot, button_slot = cols[3].empty(), cols[4].empty()
    status_slot.markdown(ui.pill(*PILLS.get(status, PILLS[""])), unsafe_allow_html=True)

    label = {webhook.ERROR: "Try again", webhook.SENT: "Sent", webhook.SKIPPED: "Skipped",
             webhook.SENDING: "Sending..."}.get(status, "Send to Webhook")
    if button_slot.button(
            label, key="webhook_send_" + key, use_container_width=True,
            disabled=not webhook.enabled() or status in webhook.DONE + (webhook.SENDING,)):
        status_slot.markdown(ui.pill(*PILLS[webhook.SENDING]), unsafe_allow_html=True)
        button_slot.button("Sending...", key="webhook_busy_" + key, disabled=True,
                           use_container_width=True)
        webhook.send(row["link"], row["price"], row.get("title", ""))
        st.rerun()

    if status in (webhook.ERROR, webhook.SKIPPED) and result.get("detail"):
        st.caption(ui.md("{}: {}".format(PILLS[status][0], result["detail"])))
