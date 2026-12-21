"""Ended Auctions: relist the ones that didn't sell, and catch sales that must ship boxed."""

import html
import sys
from datetime import time as dtime
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings  # noqa: E402
from core.relist import (  # noqa: E402
    WEEKDAYS, load_candidates, load_ship_boxed, plan_relist, relist,
)
from services.ebay_auction import DURATIONS  # noqa: E402
from services.ebay_ended import REASON_NO_BIDS  # noqa: E402
from utils import ui  # noqa: E402

ui.setup_page("Ended auctions", "⏳",
              "Put unsold auctions back up, and catch sales that have to ship in a box.")

state = st.session_state
state.setdefault("ended_loaded", False)
state.setdefault("ended_rows", [])
state.setdefault("ended_outside", [])
state.setdefault("ended_live_again", 0)
state.setdefault("ended_boxed", [])
state.setdefault("ended_results", [])     # (kind, message) from the last relist run
state.setdefault("ended_done", set())     # SKUs relisted this session

with st.sidebar:
    ui.side_label("Load")
    load_clicked = st.button(
        "Load ended auctions", type="primary", use_container_width=True,
        help="Reads your ended auctions and recent sales from eBay. Read-only: nothing "
             "changes on eBay until you press Relist.")
    days = st.number_input(
        "Days to look back", 1, 60, settings.RELIST_LOOKBACK_DAYS,
        help="How far back to look for ended auctions. Raise it to catch older ones you "
             "missed; sales to ship boxed look back at most 30 days.")
    if load_clicked:
        with st.spinner("Reading ended auctions and sales from eBay..."):
            try:
                loaded = load_candidates(int(days))
                state["ended_rows"] = loaded["rows"]
                state["ended_outside"] = loaded["outside"]
                state["ended_live_again"] = loaded["live_again"]
                state["ended_boxed"] = load_ship_boxed(min(int(days), 30))
                state["ended_loaded"] = True
                state["ended_results"] = []
                state["ended_done"] = set()
            except Exception as exc:
                st.error(ui.md("Could not load from eBay: {}".format(exc)))

if not state["ended_loaded"]:
    ui.empty_state("Nothing loaded yet",
                   "Press Load ended auctions in the sidebar. Loading only reads from eBay.")
    st.stop()

rows = [r for r in state["ended_rows"] if r["sku"] not in state["ended_done"]]
boxed_rows = state["ended_boxed"]
unshipped_boxed = [r for r in boxed_rows if not r["shipped"]]

ui.stats([
    ("No bids", len([r for r in rows if r["reason"] == REASON_NO_BIDS])),
    ("Unpaid", len([r for r in rows if r["reason"] != REASON_NO_BIDS])),
    ("Back up", state["ended_live_again"]),
    ("Ship boxed", len(unshipped_boxed)),
], helps=[
    "Auctions that ended with no bids.",
    "Auctions that sold but the buyer never paid.",
    "Ended auctions whose card is live again, relisted here or on eBay.",
    "Unshipped sales over ${:.0f} that were listed on envelope shipping."
    .format(settings.ENVELOPE_MAX_SALE),
])

for kind, message in state["ended_results"]:
    getattr(st, kind)(ui.md(message))

tab_names = ["Relist ({})".format(len(rows))]
if boxed_rows:
    tab_names.append("Ship boxed ({})".format(len(unshipped_boxed)))
tabs = st.tabs(tab_names)

# ------------------------------------------------------------------ ship boxed

if boxed_rows:
    with tabs[1]:
        st.markdown(ui.md(
            "Sold for more than ${0:.0f} on envelope shipping. eBay won't sell an envelope "
            "label over ${0:.0f}, so ship these tracked in a box (the extra postage is on "
            "you). New auctions worth ${1:.0f}+ already list boxed."
            .format(settings.ENVELOPE_MAX_SALE, settings.AUCTION_BOXED_FROM)))
        lines = []
        for r in boxed_rows:
            if r["shipped"]:
                status = ui.pill("Shipped", "ok")
            elif r["paid"]:
                status = ui.pill("Paid - ship boxed", "warn")
            else:
                status = ui.pill("Awaiting payment", "muted")
            sold = r["sold_at"].astimezone().strftime("%m/%d %I:%M %p") if r["sold_at"] else ""
            lines.append(ui.row([
                status,
                '<span class="cf-grow">{}</span>'.format(html.escape(str(r["title"]))),
                '<span class="cf-muted">{}</span>'.format(sold),
                '<span class="cf-num">${:,.2f}</span>'.format(r["sale_price"] or 0),
                '<span class="cf-muted">paid ${:,.2f} ship</span>'.format(r["shipping_paid"] or 0),
                '<a href="{}" target="_blank">open</a>'.format(html.escape(str(r["view_url"] or ""))),
            ]))
        # An HTML entity, not "\$": a "$" here would otherwise start a math formula.
        st.markdown("".join(lines).replace("$", "&#36;"), unsafe_allow_html=True)

# ------------------------------------------------------------------ relist

with tabs[0]:
    if not rows:
        ui.empty_state("Nothing to relist",
                       "No unsold auctions in the last {} days.".format(int(days)))
    else:
        with st.container(border=True):
            controls = st.columns(4)
            cut_pct = controls[0].slider(
                "Cut no-bid openers (%)", 0, 50, int(settings.RELIST_PRICE_CUT_PCT), step=5,
                help=ui.md("Cuts the opening bid of auctions that got no bids. Never below "
                           "your ${:.2f} minimum; unpaid auctions keep their opener, since "
                           "they had a real bidder.".format(settings.AUCTION_MIN_START)))
            length_labels = ["Keep current"] + [d.replace("DAYS_", "") + " days" for d in DURATIONS]
            length = controls[1].selectbox(
                "Auction length", length_labels,
                help="How long each relisted auction runs. Keep current reuses its last length.")
            duration = "" if length == "Keep current" else "DAYS_" + length.split()[0]
            end_day = controls[2].selectbox(
                "End day", ["As soon as it's listed"] + WEEKDAYS,
                help="Pick a weekday to schedule every auction to end then; otherwise each "
                     "one goes live right away.")
            end_time = controls[3].time_input(
                "End time (Eastern)", dtime(20, 0), step=900,
                disabled=end_day not in WEEKDAYS,
                help="When scheduled auctions end. Only used when an end day is picked.")
            refresh_title = st.checkbox(
                "Rebuild titles from the item specifics",
                help="Writes a fresh title from the card's details. A title is kept as is "
                     "when the new one would drop the print run, card number, RC, Auto or a grade.")

        end_at = None
        if end_day in WEEKDAYS:
            end_at = {"weekday": WEEKDAYS.index(end_day), "hour": end_time.hour,
                      "minute": end_time.minute}

        plans = {}
        for row in rows:
            try:
                plans[row["sku"]] = plan_relist(row, cut_pct=cut_pct, duration=duration,
                                                end_at=end_at, refresh_title=refresh_title)
            except Exception as exc:
                plans[row["sku"]] = {"error": str(exc)}

        table = pd.DataFrame([{
            "Relist": True,
            "Title": plans[r["sku"]].get("title", r["title"]),
            "Why": r["reason"],
            "Ended": r["end_time"].astimezone().strftime("%m/%d") if r.get("end_time") else "",
            "Was": plans[r["sku"]].get("old_start"),
            "Opens at": plans[r["sku"]].get("new_start"),
            "Length": plans[r["sku"]].get("duration", "").replace("DAYS_", "") + "d",
            "Goes live": (plans[r["sku"]]["start_at"].astimezone().strftime("%a %m/%d %I:%M %p")
                          if plans[r["sku"]].get("start_at") else "now"),
            "Shipping": "boxed" if plans[r["sku"]].get("boxed") else "envelope",
            "Relisted": r.get("times_relisted", 0),
            "Note": "; ".join(plans[r["sku"]].get("notes", []) + (
                [plans[r["sku"]]["title_note"]] if plans[r["sku"]].get("title_note") else [])
                + ([plans[r["sku"]]["error"]] if plans[r["sku"]].get("error") else [])),
            "sku": r["sku"],
        } for r in rows])

        st.caption(ui.md("Untick anything to skip it. Title and Opens at can be edited. "
                         "Shipping goes boxed when the card already listed boxed or opens "
                         "at ${:.0f}+.".format(settings.AUCTION_BOXED_FROM)))

        # A new key per set of controls, so changing a control re-plans every row instead
        # of keeping hand edits made against the old plan.
        editor_key = "relist_editor_{}_{}_{}_{}".format(cut_pct, duration, end_at, refresh_title)
        edited = st.data_editor(
            table, key=editor_key, hide_index=True, use_container_width=True,
            disabled=["Why", "Ended", "Was", "Length", "Goes live", "Shipping", "Relisted",
                      "Note", "sku"],
            column_config={
                "Relist": st.column_config.CheckboxColumn(width="small"),
                "Title": st.column_config.TextColumn(max_chars=80, width="large"),
                "Was": st.column_config.NumberColumn(format="$%.2f",
                                                     help="Opening bid last time"),
                "Opens at": st.column_config.NumberColumn(
                    format="$%.2f", min_value=float(settings.AUCTION_MIN_START), step=0.01,
                    help="New opening bid; you can edit it"),
                "Relisted": st.column_config.NumberColumn(help="Times CardFlow has relisted it"),
                "sku": None,
            },
        )

        chosen = edited[edited["Relist"]]

        if state["ended_outside"]:
            with st.expander("{} made outside CardFlow - relist those in Seller Hub"
                             .format(len(state["ended_outside"]))):
                for r in state["ended_outside"]:
                    st.markdown(ui.md("- [{}]({}) - {}".format(
                        r["title"] or r["listing_id"], r["view_url"], r["reason"])))

        with st.container(border=True):
            go_cols = st.columns([3, 2])
            confirm = go_cols[0].checkbox("Put {} auction(s) back up on eBay{}".format(
                len(chosen), " at their scheduled times" if end_at else ""),
                help="A safety check: tick it to unlock the Relist button.")
            if go_cols[1].button("Relist {} selected".format(len(chosen)), type="primary",
                                 disabled=not confirm or chosen.empty, use_container_width=True):
                by_sku = {r["sku"]: r for r in rows}
                results, bar = [], st.progress(0.0, text="Relisting...")
                for done, (_, line) in enumerate(chosen.iterrows(), start=1):
                    row, plan = by_sku[line["sku"]], dict(plans[line["sku"]])
                    name = str(line["Title"])[:50]
                    if plan.get("error"):
                        results.append(("error", "{}: {}".format(name, plan["error"])))
                        continue
                    plan["title"] = str(line["Title"]).strip()[:80] or plan["old_title"]
                    typed = line["Opens at"]
                    typed = float(typed) if pd.notna(typed) else plan["new_start"]
                    plan["new_start"] = round(max(typed, settings.AUCTION_MIN_START), 2)
                    if plan["new_start"] >= settings.AUCTION_BOXED_FROM and not plan["boxed"]:
                        plan["policy"] = settings.EBAY_FULFILLMENT_POLICY_ID_OVER_20
                        plan["boxed"] = True
                    try:
                        outcome = relist(row, plan)
                        state["ended_done"].add(row["sku"])
                        results.append(("success", "{}: listing {} opening at ${:.2f}{}.".format(
                            name, outcome["listing_id"], plan["new_start"],
                            ", goes live {}".format(plan["start_at"].astimezone().strftime(
                                "%a %m/%d %I:%M %p")) if plan.get("start_at") else "")))
                    except Exception as exc:
                        results.append(("error", "{}: not relisted - {}".format(name, exc)))
                    bar.progress(done / len(chosen),
                                 text="Relisted {} of {}".format(done, len(chosen)))
                bar.empty()
                state["ended_results"] = results
                st.rerun()
