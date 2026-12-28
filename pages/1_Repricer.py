"""Repricer: pull your live listings, see a fresh suggested price, update in bulk.

Nothing is sent to eBay until a listing is ticked and the update button is pressed.
"""

import sys
import time
from pathlib import Path

from datetime import time as dtime

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.batch_processor import NON_SPORT_CATEGORY, SPORTS_CATEGORY, TCG_CATEGORY
from core.relist import WEEKDAYS, schedule_start
from core.reprice import apply_staleness, movers, suggest_for_listings
from core.reprice_history import (
    count as reprice_count, forget_all as reprice_forget, record as record_reprice,
)
from services.comp_links import build_comp_links
from config import settings
from services.ebay_listings import fetch_active_listings, update_offer_price
from services.ebay_auction import (
    DEFAULT_DURATION, DURATIONS, convert_to_auction, recommend_start_price,
)
from services.ebay_offers import suggested_min_offer
from services.ebay_trading import revise_listing_price
from utils import notices
from utils import ui

ui.setup_page("Repricer", "💲",
              "Compare each live listing against sold prices and update the ones that "
              "have drifted. Nothing changes on eBay until you tick a listing and confirm.")


def new_key(row):
    """Price box key. It carries the suggestion, so new sliders give a fresh default."""
    return "new_{}_{:.2f}".format(row_key(row), float(row.get("suggested") or 0))


def row_key(row):
    """Stable id for a listing. Legacy listings have no Inventory offer id."""
    return row.get("offer_id") or "item" + str(row.get("listing_id", ""))


state = st.session_state
state.setdefault("listings", [])
state.setdefault("priced", [])
state.setdefault("converted", set())       # row keys turned into auctions this session
state.setdefault("convert_results", [])    # (kind, message) from the last bulk convert


# ----------------------------------------------------------------- load + price

with st.sidebar:
    # The buttons sit at the top but are drawn last, once every setting they use is read.
    actions = st.container()

    ui.side_label("What to show")
    min_change = st.slider(
        "Smallest price change to show (%)", 0, 100, 15, step=5,
        help="Hides listings whose suggested price is within this much of the current "
             "one. Lower it to see small adjustments too.")
    cooldown = st.slider(
        "Skip listings repriced in the last (days)", 0, 90, 14,
        help="Comps drift a little every week. Without a cooldown the same cards "
             "resurface every run and get churned for pennies. Set 0 to see everything.",
    )
    sold_only = st.checkbox(
        "Only suggestions from sold prices", value=False,
        help="Hides suggestions worked out from other sellers' asking prices, which are "
             "less reliable than completed sales.")
    hide_flagged = st.checkbox(
        "Hide listings flagged for review", value=False,
        help="Hides suggestions the pricer was unsure about (odd comps, big jumps). "
             "Leave off to check them by eye.")
    cards_only = st.checkbox(
        "Trading cards only", value=True,
        help="Your account also holds non-card listings. Pricing those from trading-card "
             "sold comps would produce nonsense, so they are hidden unless you ask.",
    )

    ui.side_label("Sitting listings")
    stale_days = st.slider(
        "Counts as sitting after (days unsold)", 7, 90, settings.STALE_AFTER_DAYS,
        help="Counted from when the listing went live, or from its last reprice here. "
             "A sitting card is never raised, whatever the comps say: the market has "
             "already turned that price down.")
    stale_cut = st.slider(
        "Cut sitting listings by (%)", 5, 40, int(settings.STALE_CUT_PCT), step=5,
        help="The suggested cut for a sitting card. It goes further when comps say the "
             "card is worth less still.")
    auction_after = st.slider(
        "Suggest an auction after (days unsold)", stale_days, 180,
        max(stale_days, settings.STALE_AUCTION_AFTER_DAYS),
        help="Cards unsold this long are pre-ticked on the Convert to auction tab.")

    with st.expander("Advanced"):
        max_listings = st.number_input(
            "Live listings to load", min_value=10, max_value=1000, value=100, step=10,
            help="Counts live listings, not inventory items. Your account holds plenty of "
                 "items that were never published or have already sold, so the app keeps "
                 "reading inventory until it has this many live ones.",
        )
        workers = st.slider(
            "Parallel requests", 1, 10, 6,
            help="How many listings are read and priced at once. Lower it if eBay starts "
                 "returning rate-limit errors.")
        floor_options = ["{:.0f}% of the new price".format(settings.MIN_OFFER_RATIO * 100),
                         "Keep each listing's current ratio"]
        floor_mode = st.radio(
            "Best-offer floor after a reprice", floor_options,
            help="The lowest offer eBay will pass on to you. Older listings were created "
                 "with an 80% floor; the first option moves them onto your current policy "
                 "as you reprice them.",
        )
        keep_ratio = floor_mode == floor_options[1]

        recorded = reprice_count()
        st.caption("{} listing(s) have a reprice on record. The cooldown only knows about "
                   "changes made here.".format(recorded) if recorded else
                   "No reprices on record yet. The cooldown only knows about changes made "
                   "here: use 'Leave it' on cards you repriced elsewhere.")
        if st.checkbox("Clear reprice history", key="confirm_clear_reprice",
                       help="Unlocks a button that forgets every reprice date, so cooled-"
                            "down listings show up again. Nothing on eBay changes."):
            if st.button("Forget when listings were repriced", use_container_width=True):
                notices.clear("history")
                notices.post("history", "warning", "Cleared {} record(s).".format(reprice_forget()))
        notices.show("history")

with actions:
    if st.button("Load live listings", type="primary", use_container_width=True,
                 help="Reads your live eBay listings. Read-only: nothing on eBay changes."):
        target = int(max_listings)
        bar = st.progress(0.0, text="Reading inventory...")

        def show(found, scanned):
            bar.progress(
                min(found / max(target, 1), 1.0),
                text="Found {}/{} live listing(s) - {} inventory item(s) checked".format(
                    found, target, scanned),
            )

        try:
            state["listings"] = fetch_active_listings(
                max_listings=target, workers=workers, on_progress=show,
            )
            state["priced"] = []
            state["converted"] = set()
            state["convert_results"] = []
            found = len(state["listings"])
            notices.clear("load")
            if found < target:
                notices.post("load", "info", "Found {} live listing(s) - that is everything "
                             "currently published on your account.".format(found))
        except Exception as exc:
            notices.clear("load")
            notices.post("load", "error", ui.md("Could not load listings: {}".format(exc)))
        bar.empty()

    if state["listings"]:
        paid_keys = ui.paid_search_picker(state["listings"], "repricer_paid", cooldown)
        if st.button("Get suggested prices ({})".format(len(state["listings"])),
                     type="primary" if not state["priced"] else "secondary",
                     use_container_width=True,
                     help="Compares every loaded listing with sold prices and works out a "
                          "suggested price. Read-only: nothing on eBay changes."):
            bar = st.progress(0.0, text="Pricing...")
            started = time.time()
            state["priced"] = suggest_for_listings(
                state["listings"], workers=workers,
                on_progress=lambda done, total: bar.progress(
                    done / max(total, 1), text="Priced {}/{}".format(done, total)),
                paid_keys=paid_keys,
            )
            bar.empty()
            notices.clear("load")
            notices.post("load", "success", "Priced {} listing(s) in {:.0f}s".format(
                len(state["priced"]), time.time() - started))

    notices.show("load")


# --------------------------------------------------------------------- summary

if not state["listings"]:
    ui.empty_state("No listings loaded",
                   "Press Load live listings in the sidebar to start.")
    st.stop()

if not state["priced"]:
    ui.empty_state("{} live listing(s) loaded".format(len(state["listings"])),
                   "Press Get suggested prices in the sidebar to compare each one against "
                   "sold prices.")
    st.stop()

CARD_CATEGORIES = {SPORTS_CATEGORY[0], NON_SPORT_CATEGORY[0], TCG_CATEGORY[0]}

priced_rows = [row for row in state["priced"] if row_key(row) not in state["converted"]]
if cards_only:
    priced_rows = [row for row in priced_rows
                   if row.get("category_id") in CARD_CATEGORIES]
priced_rows = apply_staleness(priced_rows, stale_days, stale_cut, auction_after)

rows = movers(priced_rows, min_change_pct=min_change, sold_only=sold_only,
              cooldown_days=cooldown)
if hide_flagged:
    rows = [row for row in rows if not row.get("needs_review")]

errors = [row for row in state["priced"] if row.get("error")]
raises = [row for row in rows if row["delta"] > 0]
drops = [row for row in rows if row["delta"] < 0]

sitting = [row for row in priced_rows if row.get("stale")]

ui.stats(
    [("Live", len(state["priced"])), ("Changes", len(rows)), ("Raises", len(raises)),
     ("Cuts", len(drops)), ("Sitting", len(sitting))],
    helps=["Live listings loaded and priced.",
           "Listings whose suggested price moved at least {}%.".format(min_change),
           "Suggested price is higher than the current one.",
           "Suggested price is lower than the current one.",
           "Unsold {}+ days at their current price. These are only ever cut."
           .format(stale_days)],
)

held_raises = [row for row in priced_rows if row.get("raise_held")]
held = [row for row in movers(priced_rows, min_change_pct=min_change,
                              sold_only=sold_only)
        if row not in rows]
non_card = [row for row in state["priced"]
            if row.get("category_id") not in CARD_CATEGORIES]
net = sum(r["delta"] for r in rows)
notes = ["Net change {}{}".format("-" if net < 0 else "+", ui.money(abs(net)))]
hidden = []
if errors:
    hidden.append("{} could not be priced".format(len(errors)))
if held:
    hidden.append("{} repriced in the last {} days".format(len(held), cooldown))
if cards_only and non_card:
    hidden.append("{} non-card".format(len(non_card)))
if hidden:
    notes.append("Hidden: " + ", ".join(hidden))
if held_raises:
    notes.append("{} raise(s) held back ({} sitting, {} backed only by asking prices)".format(
        len(held_raises), len([r for r in held_raises if r.get("stale")]),
        len([r for r in held_raises if not r.get("stale")])))
st.caption(" · ".join(notes))

price_tab, convert_tab = st.tabs(["Price updates", "Convert to auction"])


# ----------------------------------------------------------------------- table

with price_tab:
    # Bulk selection runs BEFORE the checkboxes below are created: Streamlit refuses to
    # let you write a widget's key after that widget has been drawn.
    trustworthy = [r for r in rows if r.get("basis") == "sold" and not r.get("needs_review")]

    controls = st.columns([2, 2, 1, 1])
    if controls[0].button(
            "Select all sold-comp changes ({})".format(len(trustworthy)),
            disabled=not trustworthy, use_container_width=True,
            help="Ticks every suggestion backed by completed sales and not flagged for "
                 "review. Asking-price suggestions always need your eye." if trustworthy
            else "No suggestion here is backed by sold comps, so each one needs your eye."):
        for row in trustworthy:
            st.session_state["pick_" + row_key(row)] = True

    if controls[1].button("Clear selection", use_container_width=True):
        for row in rows:
            st.session_state["pick_" + row_key(row)] = False

    page_size = controls[2].selectbox("Per page", [10, 25, 50], index=0)
    total_pages = max(1, (len(rows) + page_size - 1) // page_size)
    page = controls[3].number_input("Page", 1, total_pages, 1, step=1)
    start = (page - 1) * page_size
    visible = rows[start:start + page_size]

    if not rows:
        ui.empty_state("Nothing to reprice",
                       "Every listing is within {}% of its suggested price. Lower the "
                       "smallest change in the sidebar to see more.".format(min_change))
    else:
        st.caption("Showing {}-{} of {}, biggest move first.".format(
            start + 1, start + len(visible), len(rows)))

    for row in visible:
        offer_id = row["offer_id"]
        key = row_key(row)

        with st.container(border=True):
            image_col, detail_col, action_col = st.columns([1, 4, 2])

            with image_col:
                if row.get("image"):
                    st.image(row["image"], width=90)

            with detail_col:
                badges = [("{:+.0f}%".format(row["delta_pct"]),
                           "ok" if row["delta"] > 0 else "bad"),
                          ("sold comps", "info") if row.get("basis") == "sold"
                          else ("asking prices", "warn") if row.get("basis") == "ask"
                          else ("no comps", "muted")]
                if row.get("stale"):
                    badges.append(("sitting {:.0f}d".format(row["days_sitting"]), "accent"))
                if row.get("auction_pick"):
                    badges.append(("auction?", "accent"))
                st.markdown(
                    "**{}**<br>{} &nbsp;<span class='cf-muted' style='font-size:0.78rem'>"
                    "{}</span>".format(ui.md(row["title"][:88]), ui.pills(badges),
                                       ui.md(row.get("detail", "")[:70])),
                    unsafe_allow_html=True,
                )

                facts = []
                if row.get("days_listed") is not None:
                    facts.append("listed {:.0f} days ago".format(row["days_listed"]))
                if row.get("watch_count"):
                    facts.append("{} watcher(s)".format(row["watch_count"]))
                if row.get("comp_suggested") is not None and row["comp_suggested"] != row["suggested"]:
                    facts.append("comps alone: " + ui.money(row["comp_suggested"]))
                offers = (row.get("price_data") or {}).get("offers") or {}
                if offers.get("offer_sales"):
                    facts.append("{} of {} comps sold via accepted offers{}".format(
                        offers["offer_sales"],
                        offers["offer_sales"] + offers.get("bin_sales", 0),
                        " (median {})".format(ui.money(offers["offer_median"]))
                        if offers.get("offer_median") else ""))
                age = row.get("repriced_days_ago")
                if age is not None:
                    facts.append("last repriced {:.0f} day(s) ago".format(age))
                if facts:
                    st.caption(" · ".join(facts))
                if row.get("stale_note"):
                    st.caption("Why: " + ui.md(row["stale_note"]))

                if row.get("needs_review"):
                    st.warning(ui.md("Check this one: " + "; ".join(row.get("review_reasons", []))))

                links = build_comp_links(row.get("card_data") or {})
                if links:
                    link_cols = st.columns(len(links))
                    for col, (label, url) in zip(link_cols, links):
                        col.link_button(label, url, use_container_width=True)

            with action_col:
                st.metric("Current", "${:,.2f}".format(row["price"]),
                          "{:+,.2f}".format(row["delta"]))
                st.number_input(
                    "New price", min_value=0.99, step=0.50,
                    value=float(row["suggested"]), key=new_key(row),
                    help=None if keep_ratio or not offer_id else
                    "Best-offer floor becomes " + ui.money(suggested_min_offer(float(
                        st.session_state.get(new_key(row), row["suggested"])))) + ".")
                st.checkbox("Update this listing", key="pick_" + key)

                # For cards handled elsewhere - repriced in Seller Hub, or simply judged
                # fine as they are. The cooldown only knows about reprices made here.
                if st.button("Leave it - skip {} days".format(cooldown or 14),
                             key="skip_" + key, use_container_width=True,
                             help="Hides this card until the cooldown ends. Nothing on eBay changes."):
                    record_reprice(key, row["price"], title=row.get("title", ""),
                                   previous_price=row.get("price"))
                    st.rerun()

    apply_area = st.container()


# --------------------------------------------------------------------- auctions

with convert_tab:
    st.caption(
        "eBay cannot change a live listing's format, so converting ends the fixed-price "
        "listing and relists the card as an auction. The fixed-price offer is kept so it "
        "can be republished. Only listings CardFlow created can be converted here."
    )

    for kind, message in state["convert_results"]:
        getattr(st, kind)(ui.md(message))

    convertible = [row for row in priced_rows if row.get("offer_id") and not row.get("error")]
    show_all = st.checkbox("Show every convertible listing, not just sitting ones",
                           key="convert_show_all")
    pool = convertible if show_all else [row for row in convertible if row.get("stale")]
    pool.sort(key=lambda r: -(r.get("days_sitting") or 0))

    # Cards ticked both here and for a price update. The two undo each other: a
    # conversion ends the fixed-price listing the price update would change, and a price
    # update restarts the sitting clock, dropping the card out of this list. Both buttons
    # skip these until one box is unticked.
    price_ticked = {row_key(r) for r in rows if st.session_state.get("pick_" + row_key(r))}
    convert_overlap = {}

    def show_overlap_warning(overlap):
        st.warning(
            "**{} card(s) are ticked both to update the price and to convert to auction:** "
            "{}\n\nPick one. Converting ends the fixed-price listing, so the price update "
            "would have nothing to change; updating the price restarts the card's sitting "
            "clock, so it drops out of the auction list. **Both buttons skip these cards** "
            "until you untick one of the two boxes.".format(
                len(overlap), "; ".join(title[:50] for title in overlap.values())
            ).replace("$", "\\$"))

    if not pool:
        ui.empty_state("No sitting listings to convert",
                       "Tick the box above to see every convertible listing.")
    else:
        auction_controls = st.columns(3)
        duration = auction_controls[0].selectbox(
            "Auction length", DURATIONS, index=DURATIONS.index(DEFAULT_DURATION),
            format_func=lambda d: d.replace("DAYS_", "") + " days", key="convert_duration")
        end_day = auction_controls[1].selectbox(
            "End day", ["As soon as it's listed"] + WEEKDAYS, key="convert_end_day",
            help="Schedules each auction to end then. The card is off eBay until it starts.")
        end_time = auction_controls[2].time_input(
            "End time (Eastern)", dtime(20, 0), step=900, key="convert_end_time",
            disabled=end_day not in WEEKDAYS)

        start_at = None
        if end_day in WEEKDAYS:
            try:
                start_at = schedule_start(duration, WEEKDAYS.index(end_day),
                                          end_time.hour, end_time.minute)
            except ValueError as exc:
                st.error(ui.md(exc))

        advice = {row_key(r): recommend_start_price(r.get("price_data") or {}, r["price"])
                  for r in pool}
        # The table is built once and reused until something real changes. A data editor
        # whose data differs at all from the last run is a new widget: Streamlit throws
        # away every bid typed into it and scrolls it back to row 1. Days unsold are
        # recounted against the clock on every run, so rebuilding each time reshuffled
        # cards of similar age and wiped the edits.
        signature = (show_all, auction_after, settings.AUCTION_UNDER, tuple(sorted(
            (row_key(r), r["price"], r.get("watch_count") or 0, bool(r.get("auction_pick")),
             advice[row_key(r)]["start_price"], advice[row_key(r)]["market_price"],
             advice[row_key(r)]["reason"], advice[row_key(r)]["confident"])
            for r in pool)))
        cached = state.get("convert_table")
        if cached and cached[0] == signature:
            table = cached[1]
        else:
            table = pd.DataFrame([{
                "Convert": bool(r.get("auction_pick")) and r["price"] < settings.AUCTION_UNDER,
                "Title": r["title"][:80],
                "Price": r["price"],
                "Unsold days": round(r["days_sitting"]) if r.get("days_sitting") is not None else None,
                "Watchers": r.get("watch_count") or 0,
                "Market": advice[row_key(r)]["market_price"],
                "Opens at": advice[row_key(r)]["start_price"],
                "Why": advice[row_key(r)]["reason"]
                       + ("" if advice[row_key(r)]["confident"] else " - NOT backed by solid sold comps"),
                "key": row_key(r),
            } for r in pool])
            state["convert_table"] = (signature, table)

        edited = st.data_editor(
            table, key="convert_editor_{}".format(show_all), hide_index=True,
            use_container_width=True,
            disabled=["Title", "Price", "Unsold days", "Watchers", "Market", "Why", "key"],
            column_config={
                "Convert": st.column_config.CheckboxColumn(width="small"),
                "Price": st.column_config.NumberColumn("Now", format="$%.2f"),
                "Market": st.column_config.NumberColumn(format="$%.2f"),
                "Opens at": st.column_config.NumberColumn(
                    format="$%.2f", min_value=float(settings.AUCTION_MIN_START), step=0.01,
                    help="Opening bid. You can type over it."),
                "key": None,
            },
        )
        st.caption(
            "Pre-ticked: unsold {}+ days and under {}. One bidder buys at the opening bid, "
            "so check the opener on anything without solid sold comps. Watchers mean "
            "interest: sending them an offer may beat an auction."
            .format(auction_after, ui.money(settings.AUCTION_UNDER, cents=False)))

        chosen = edited[edited["Convert"]]
        both = chosen[chosen["key"].isin(price_ticked)]
        convert_overlap = dict(zip(both["key"], both["Title"]))
        if convert_overlap:
            show_overlap_warning(convert_overlap)
            chosen = chosen[~chosen["key"].isin(price_ticked)]
        by_key = {row_key(r): r for r in pool}
        go = st.columns([3, 2])
        confirm = go[0].checkbox(
            "End {} fixed-price listing(s) and start them as auctions{}".format(
                len(chosen), " ending {} {}".format(end_day, end_time.strftime("%I:%M %p"))
                if start_at else ""),
            key="confirm_convert")
        if go[1].button("Convert {} to auction".format(len(chosen)), type="primary",
                        disabled=not confirm or chosen.empty or (end_day in WEEKDAYS and not start_at),
                        use_container_width=True):
            results = []
            bar = st.progress(0.0, text="Converting...")
            for done, (_, line) in enumerate(chosen.iterrows(), start=1):
                row = by_key[line["key"]]
                name = row["title"][:50]
                typed = line["Opens at"]
                opener = float(typed) if pd.notna(typed) else advice[line["key"]]["start_price"]
                opener = round(max(opener, settings.AUCTION_MIN_START), 2)
                try:
                    result = convert_to_auction(row["offer_id"], opener, duration=duration,
                                                delete_original=False, start_at=start_at)
                    state["converted"].add(line["key"])
                    results.append(("success", "{}: auction {} opening at ${:,.2f}{}.".format(
                        name, result["listing_id"] or "(scheduled)", opener,
                        ", goes live {}".format(start_at.astimezone().strftime("%a %m/%d %I:%M %p"))
                        if start_at else "")))
                    if result.get("warning"):
                        results.append(("warning", "{}: {}".format(name, result["warning"])))
                except Exception as exc:
                    # The message says whether the fixed-price listing was put back up.
                    results.append(("error", "{}: {}".format(name, exc)))
                bar.progress(done / len(chosen), text="Converted {} of {}".format(done, len(chosen)))
            bar.empty()
            state["convert_results"] = results
            st.rerun()

    legacy_sitting = [row for row in priced_rows if not row.get("offer_id") and row.get("auction_pick")]
    if legacy_sitting:
        with st.expander("{} sitting listing(s) made outside CardFlow - convert those in "
                         "Seller Hub".format(len(legacy_sitting))):
            for row in legacy_sitting:
                st.markdown("- [{}]({}) - unsold {:.0f} days".format(
                    ui.md(row["title"][:70]), row.get("view_url") or "",
                    row.get("days_sitting") or 0))


# ----------------------------------------------------------------------- apply

selected = [row for row in rows if st.session_state.get("pick_" + row_key(row))
            and row_key(row) not in state["converted"]
            and row_key(row) not in convert_overlap]

with apply_area:
    if convert_overlap:
        show_overlap_warning(convert_overlap)

    if rows and not selected:
        st.caption("Tick the listings you want to reprice, then update them here.")
    elif selected:
        with st.container(border=True):
            apply_cols = st.columns([3, 2])
            apply_cols[0].markdown(
                "{} &nbsp;**{} listing(s) selected.** This changes the price on live eBay "
                "listings.".format(ui.pill("Ready", "warn"), len(selected)),
                unsafe_allow_html=True)
            pressed = apply_cols[1].button(
                "Update {} live listing(s) on eBay".format(len(selected)), type="primary",
                use_container_width=True)

        if pressed:
            notices.clear("apply")
            updated, failed = [], []
            bar = st.progress(0.0, text="Updating...")

            for index, row in enumerate(selected, start=1):
                offer_id = row["offer_id"]
                key = row_key(row)
                new_price = float(st.session_state.get(new_key(row), row["suggested"]))
                # Captured before the in-place correction below, which rewrites row["price"].
                old_price = float(row["price"])

                try:
                    if offer_id:
                        update_offer_price(
                            offer_id, new_price,
                            min_offer_price=suggested_min_offer(new_price),
                            keep_existing_ratio=keep_ratio,
                        )
                    else:
                        # Listed outside this app: no Inventory offer exists, so the price
                        # is changed through the legacy Trading API instead.
                        revise_listing_price(row["listing_id"], new_price,
                                             keep_existing_ratio=keep_ratio)
                except Exception as exc:
                    # eBay 500s intermittently on offer reads. The same listing can usually
                    # still be revised through Trading, so try that before giving up. Not
                    # after a 4xx: that is eBay refusing the change itself, and Trading
                    # refuses listings made through the Inventory API anyway.
                    if offer_id and row.get("listing_id") and "Client Error" not in str(exc):
                        try:
                            revise_listing_price(row["listing_id"], new_price,
                                                 keep_existing_ratio=keep_ratio)
                            notices.post("apply", "caption", ui.md(
                                "{}: Inventory API failed ({}), updated through the "
                                "legacy API instead.".format(row["title"][:40], exc)))
                        except Exception as fallback_exc:
                            failed.append((row["title"], "{} | fallback: {}".format(exc, fallback_exc)))
                            bar.progress(index / len(selected))
                            continue
                    else:
                        failed.append((row["title"], str(exc)))
                        bar.progress(index / len(selected))
                        continue

                try:
                    record_reprice(key, new_price, title=row.get("title", ""),
                                   previous_price=old_price)

                    # Bring the row up to date so it drops out of the movers list instead of
                    # sitting there with a stale delta, inviting a second identical update.
                    for source_row in state["priced"]:
                        if row_key(source_row) == key:
                            source_row["price"] = new_price
                            source_row["delta"] = round(
                                float(source_row.get("suggested") or new_price) - new_price, 2)
                            source_row["delta_pct"] = round(
                                (float(source_row.get("suggested") or new_price) / new_price - 1) * 100, 1
                            ) if new_price else 0.0
                            source_row["repriced_days_ago"] = 0.0

                    # The tick box is deliberately not cleared here: Streamlit raises if a
                    # widget's key is written after the widget has been drawn, and the row
                    # drops out of the list on the next pass anyway.
                    updated.append((row["title"], old_price, new_price))
                except Exception as exc:
                    failed.append((row["title"], str(exc)))

                bar.progress(index / len(selected),
                             text="Updated {}/{}".format(index, len(selected)))

            bar.empty()

            if updated:
                notices.post("apply", "success", "Updated {} listing(s).".format(len(updated)))
                notices.post("apply", "table", [
                    {"Listing": title[:60],
                     "Was": "${:,.2f}".format(old),
                     "Now": "${:,.2f}".format(new)}
                    for title, old, new in updated
                ])

            for title, message in failed:
                notices.post("apply", "error", ui.md("{}: {}".format(title[:60], message)))

            if updated:
                notices.post("apply", "caption",
                             "These rows are now up to date and have dropped out of the list. "
                             "They will be skipped for the next {} days.".format(cooldown))

    # Outside the selection check: once updated, nothing is selected and that branch is gone.
    notices.show("apply")
