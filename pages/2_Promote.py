"""Promote: listings that have sat unsold, and what to do about each one."""

import sys
from pathlib import Path
from urllib.parse import quote

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.promote import (
    ACTION_PRICE, ACTION_PROMOTE, ACTION_RETHINK, ACTION_WAIT, stale_listings,
)
from core.reprice import suggest_for_listings
from services import ebay_marketing as marketing
from services.comp_links import build_comp_links
from services.ebay_auction import (
    DEFAULT_DURATION, DURATIONS, convert_to_auction, net_after_fees, recommend_start_price,
)
from services.ebay_listings import fetch_active_listings, is_auction
from utils import ui

ui.setup_page("Promote", "📣",
              "An unsold card means nobody is seeing it, or the people seeing it think it "
              "costs too much. Promotion fixes the first and makes the second worse.")

SELLER_HUB_PROMOTIONS = "https://www.ebay.com/sh/mkt/ad-rate-strategy"

BADGES = {
    ACTION_PROMOTE: ("Promote", "info"),
    ACTION_PRICE: ("Reprice first", "warn"),
    ACTION_RETHINK: ("Rethink", "bad"),
    ACTION_WAIT: ("Wait", "muted"),
}

state = st.session_state
state.setdefault("promote_listings", [])
state.setdefault("promote_priced", {})
state.setdefault("promote_ads", {})      # listing id -> ad rate in the CardFlow campaign
state.setdefault("promote_elsewhere", {})  # listing id -> ad in a Seller Hub campaign
state.setdefault("promote_notes", {})    # row key -> (kind, message) from the last action
state.setdefault("promote_converted", set())

can_promote = marketing.has_marketing_scope()


def row_key(row) -> str:
    return row.get("offer_id") or row.get("listing_id") or row.get("title", "")


def note(row, kind: str, message: str) -> None:
    state["promote_notes"][row_key(row)] = (kind, message)


def load_ads() -> None:
    try:
        state["promote_ads"] = marketing.current_ads()
        state["promote_elsewhere"] = marketing.ads_elsewhere()
    except Exception as exc:
        st.warning(ui.md("Could not read your promoted listings: {}".format(exc)))


def promote(rows_and_rates) -> None:
    rates = {row["listing_id"]: rate for row, rate in rows_and_rates if row.get("listing_id")}
    try:
        outcome = marketing.promote_listings(rates)
    except Exception as exc:
        for row, _ in rows_and_rates:
            note(row, "error", "Not promoted: {}".format(exc))
        return
    for row, _ in rows_and_rates:
        result = outcome.get(str(row.get("listing_id")), {"ok": False, "error": "no listing id"})
        if result["ok"]:
            state["promote_ads"][str(row["listing_id"])] = result["rate"]
            note(row, "success", "Promoted at {:.1f}%.".format(result["rate"]))
        else:
            note(row, "error", "Not promoted: " + result["error"])


with st.sidebar:
    # The load button sits at the top but is drawn last, once its settings are read.
    actions = st.container()

    ui.side_label("What to show")
    min_days = st.slider(
        "Unsold for at least (days)", 0, 180, 30, step=5,
        help="Only lists cards that have been live this long without selling.")
    only_actionable = st.checkbox(
        "Hide listings to leave alone", value=True,
        help="Hides cards marked 'Wait': too new or too cheap for an ad to be worth it.")

    ui.side_label("Promoted Listings")
    if can_promote:
        st.caption("{} listing(s) promoted by CardFlow, in the '{}' campaign. You pay the "
                   "ad rate only when a buyer clicks the ad and buys within 30 days; the "
                   "campaign is also in Seller Hub.".format(
                       len(state["promote_ads"]), marketing.CAMPAIGN_NAME))
    else:
        st.warning("Promoting from here needs eBay's marketing permission. Run "
                   "`python tools/ebay_consent.py` once, approve it, then restart CardFlow.")

    with st.expander("Advanced"):
        max_listings = st.number_input(
            "Live listings to load", 10, 1000, 100, step=10,
            help="How many live listings to read from eBay. Raise it if you have more.")
        workers = st.slider(
            "Parallel requests", 1, 10, 6,
            help="How many listings are read and priced at once. Lower it if eBay starts "
                 "returning rate-limit errors.")

with actions:
    if st.button("Load live listings", type="primary", use_container_width=True,
                 help="Reads your live eBay listings and current ads. Read-only: nothing "
                      "on eBay changes."):
        bar = st.progress(0.0, text="Reading listings...")
        try:
            state["promote_listings"] = fetch_active_listings(
                max_listings=int(max_listings), workers=workers,
                on_progress=lambda found, scanned: bar.progress(
                    min(found / max(int(max_listings), 1), 1.0),
                    text="Found {} listing(s)".format(found)),
            )
            state["promote_priced"] = {}
            state["promote_notes"] = {}
            state["promote_converted"] = set()
        except Exception as exc:
            st.error(ui.md("Could not load listings: {}".format(exc)))
        bar.empty()
        if can_promote:
            load_ads()

if not state["promote_listings"]:
    ui.empty_state("No listings loaded",
                   "Press Load live listings in the sidebar. Loading changes nothing on eBay.")
    st.stop()

rows = stale_listings(state["promote_listings"], min_days=min_days,
                      priced=state["promote_priced"])

if only_actionable:
    rows = [row for row in rows if row["action"] != ACTION_WAIT]

counts = {action: len([r for r in rows if r["action"] == action]) for _, action in
          [(0, ACTION_PROMOTE), (1, ACTION_PRICE), (2, ACTION_RETHINK)]}

ui.stats(
    [("Loaded", len(state["promote_listings"])), ("Promote", counts[ACTION_PROMOTE]),
     ("Reprice", counts[ACTION_PRICE]), ("Rethink", counts[ACTION_RETHINK])],
    helps=["Live listings read from eBay.",
           "Fairly priced but not being seen: an ad should help.",
           "Priced above what the comps say. Cut the price before paying for an ad.",
           "Unsold for a long time. Consider an auction or a different approach."],
)

if state["promote_listings"] and not state["promote_priced"]:
    with st.container(border=True):
        check_cols = st.columns([3, 2])
        check_cols[0].markdown(
            "**Check prices first for better advice.** A card priced well above its sold "
            "median needs a price cut, not an ad.")
        with check_cols[0]:
            paid_keys = ui.paid_search_picker(rows, "promote_paid")
        if check_cols[1].button("Check prices for these {} listing(s)".format(len(rows)),
                                use_container_width=True,
                                help="Compares each listing with sold prices. Read-only."):
            bar = st.progress(0.0, text="Pricing...")
            priced = suggest_for_listings(
                rows, workers=workers,
                on_progress=lambda done, total: bar.progress(done / max(total, 1)),
                paid_keys=paid_keys)
            state["promote_priced"] = {
                (row.get("offer_id") or row.get("listing_id") or ""): row.get("price_data") or {}
                for row in priced
            }
            bar.empty()
            st.rerun()

suggested = [row for row in rows if row["action"] == ACTION_PROMOTE and row.get("listing_id")
             and str(row["listing_id"]) not in state["promote_ads"]
             and str(row["listing_id"]) not in state["promote_elsewhere"]
             and row_key(row) not in state["promote_converted"]]
if can_promote and suggested:
    with st.container(border=True):
        bulk_cols = st.columns([3, 2])
        confirm_bulk = bulk_cols[0].checkbox(
            "Promote all {} 'worth promoting' listing(s) at their suggested rates "
            "(about {} in fees if every one sells through an ad)".format(
                len(suggested),
                ui.money(sum((r["price"] or 0) * r["ad_rate"] / 100 for r in suggested))))
        if bulk_cols[1].button("Promote {} listing(s)".format(len(suggested)), type="primary",
                               disabled=not confirm_bulk, use_container_width=True):
            with st.spinner("Promoting..."):
                promote([(row, row["ad_rate"]) for row in suggested])
            st.rerun()

controls = st.columns([1, 1, 4])
page_size = controls[0].selectbox("Per page", [10, 25, 50], index=0)
total_pages = max(1, (len(rows) + page_size - 1) // page_size)
page = controls[1].number_input("Page", 1, total_pages, 1, step=1)
start = (page - 1) * page_size
visible = rows[start:start + page_size]

if not rows:
    ui.empty_state("Nothing to act on",
                   "No listing has sat unsold for {}+ days. Lower the slider in the sidebar "
                   "to see newer ones.".format(min_days))
else:
    controls[2].markdown(
        "<div class='cf-muted' style='padding-top:2.1rem;font-size:0.85rem'>Showing {}-{} "
        "of {}, longest unsold first.</div>".format(start + 1, start + len(visible), len(rows)),
        unsafe_allow_html=True)

for row in visible:
    label, kind = BADGES.get(row["action"], BADGES[ACTION_WAIT])

    with st.container(border=True):
        image_col, detail_col, action_col = st.columns([1, 4, 2])

        with image_col:
            if row.get("image"):
                st.image(row["image"], width=90)

        with detail_col:
            st.markdown(
                "**{}**<br>{} &nbsp;<span class='cf-muted' style='font-size:0.8rem'>"
                "{} days listed &middot; {} watcher(s)</span>".format(
                    ui.md(row["title"][:88]), ui.pill(label, kind),
                    row["days_listed"], row["watchers"]),
                unsafe_allow_html=True,
            )
            st.caption(ui.md(row["reason"]))

            links = build_comp_links(row.get("card_data") or {})
            if links:
                link_cols = st.columns(len(links))
                for col, (link_label, url) in zip(link_cols, links):
                    col.link_button(link_label, url, use_container_width=True)

        key = row_key(row)
        converted = key in state["promote_converted"]
        listing_id = str(row.get("listing_id") or "")
        promoted_rate = state["promote_ads"].get(listing_id)
        elsewhere = state["promote_elsewhere"].get(listing_id)

        with action_col:
            st.metric("Price", "${:,.2f}".format(row["price"] or 0))
            # Where the ad-rate box is shown, its own caption already says this.
            if row["ad_rate"] and (converted or not can_promote or not listing_id):
                st.caption("Suggested ad rate {:.0f}% ({} per sale)".format(
                    row["ad_rate"], ui.money((row["price"] or 0) * row["ad_rate"] / 100)))

            if row.get("view_url"):
                st.link_button("View listing", row["view_url"], use_container_width=True)

            if converted:
                pass
            elif not can_promote:
                st.link_button("Promote in Seller Hub", SELLER_HUB_PROMOTIONS,
                               use_container_width=True)
            elif not listing_id:
                st.caption("No live listing id, so it cannot be promoted.")
            elif elsewhere and promoted_rate is None:
                st.markdown(ui.pill("Promoted at {:.1f}%".format(elsewhere["rate"]), "ok"),
                            unsafe_allow_html=True)
                st.caption(ui.md("In your Seller Hub campaign '{}'. eBay allows one campaign "
                                 "per listing, so change it there.".format(
                                     elsewhere["campaign"])))
                st.link_button("Open Seller Hub ads", SELLER_HUB_PROMOTIONS,
                               use_container_width=True)
            else:
                if promoted_rate is not None:
                    st.markdown(ui.pill("Promoted at {:.1f}%".format(promoted_rate), "ok"),
                                unsafe_allow_html=True)
                rate = st.number_input(
                    "Ad rate (%)", min_value=marketing.MIN_AD_RATE, max_value=marketing.MAX_AD_RATE,
                    step=0.5, key="rate_" + key,
                    value=float(promoted_rate or row["ad_rate"] or 5.0),
                    help="Share of the sale price eBay charges when a buyer clicks the ad and "
                         "buys. The default climbs the longer a card has sat; eBay's own "
                         "suggested rate for the category (shown in Seller Hub) is a better guide.")
                st.caption("{} if it sells through an ad".format(
                    ui.money((row["price"] or 0) * rate / 100)))
                if st.button("Update rate" if promoted_rate is not None else "Promote",
                             key="promote_" + key, use_container_width=True,
                             type="secondary" if promoted_rate is not None else "primary"):
                    with st.spinner("Promoting..."):
                        promote([(row, rate)])
                    st.rerun()
                if promoted_rate is not None and st.button(
                        "Stop promoting", key="unpromote_" + key, use_container_width=True):
                    try:
                        result = marketing.stop_promoting([listing_id]).get(listing_id, {})
                        if result.get("ok"):
                            state["promote_ads"].pop(listing_id, None)
                            note(row, "success", "No longer promoted.")
                        else:
                            note(row, "error", "Could not stop: " + result.get("error", ""))
                    except Exception as exc:
                        note(row, "error", "Could not stop: {}".format(exc))
                    st.rerun()

        kind, message = state["promote_notes"].get(key, ("", ""))
        if message:
            getattr(st, kind if kind in ("success", "error", "warning") else "info")(ui.md(message))

        # Converting only works for listings CardFlow made: a Seller Hub listing has no
        # Inventory API offer to withdraw and rebuild from.
        if not converted and row.get("offer_id") and not is_auction(row):
            with st.expander("Convert to auction"):
                advice = recommend_start_price(
                    state["promote_priced"].get(key) or {}, row["price"] or 0)
                st.caption("Suggested opening bid {}: {}".format(
                    ui.money(advice["start_price"]), ui.md(advice["reason"])))
                auction_cols = st.columns(3)
                start_price = auction_cols[0].number_input(
                    "Starting bid", min_value=0.99, step=0.50,
                    value=float(advice["start_price"]), key="start_" + key)
                duration = auction_cols[1].selectbox(
                    "Duration", DURATIONS, index=DURATIONS.index(DEFAULT_DURATION),
                    format_func=lambda d: d.replace("DAYS_", "") + " days", key="dur_" + key)
                auction_cols[2].metric("You net at the opening bid",
                                       "${:,.2f}".format(net_after_fees(float(start_price))))
                st.warning(
                    "This ends the {} Buy It Now listing and starts a {}-day auction at "
                    "{}. Its {} watcher(s){} do not carry over, and one bidder means "
                    "the opening bid is the sale price.".format(
                        ui.money(row["price"] or 0), duration.replace("DAYS_", ""),
                        ui.money(start_price), row["watchers"],
                        " and its promotion" if promoted_rate is not None else ""))
                if st.checkbox("I understand this ends the live listing", key="confirm_" + key):
                    if st.button("Convert to auction", key="convert_" + key, type="primary"):
                        try:
                            with st.spinner("Ending the listing and starting the auction..."):
                                result = convert_to_auction(row["offer_id"], start_price,
                                                            duration=duration)
                            state["promote_converted"].add(key)
                            state["promote_ads"].pop(listing_id, None)
                            note(row, "warning" if result.get("warning") else "success",
                                 "Now an auction: listing {} opening at ${:,.2f}, "
                                 "{} days. The old offer is kept in case you want it back.{}"
                                 .format(result["listing_id"], result["start_price"],
                                         result["duration"].replace("DAYS_", ""),
                                         " Note: " + result["warning"]
                                         if result.get("warning") else ""))
                        except Exception as exc:
                            # The message says whether the Buy It Now listing was put back up.
                            note(row, "error", str(exc))
                        st.rerun()
