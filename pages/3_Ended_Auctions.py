"""Ended Auctions: relist the ones that didn't sell, and catch sales that must ship boxed."""

import sys
from datetime import time as dtime
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings
from core.relist import (
    WEEKDAYS, load_candidates, load_ship_boxed, plan_relist, relist,
)
from services.ebay_auction import DURATIONS
from services.ebay_ended import REASON_NO_BIDS

st.set_page_config(page_title="CardFlow - Ended Auctions", page_icon="hourglass", layout="wide")

state = st.session_state
state.setdefault("ended_loaded", False)
state.setdefault("ended_rows", [])
state.setdefault("ended_outside", [])
state.setdefault("ended_live_again", 0)
state.setdefault("ended_boxed", [])
state.setdefault("ended_results", [])     # (kind, message) from the last relist run
state.setdefault("ended_done", set())     # SKUs relisted this session

st.title("Ended Auctions")
st.caption("Auctions that ended with no bids or an unpaid buyer, ready to go back up with "
           "changes - and sales over \\${:.0f} that were listed on envelope shipping."
           .format(settings.ENVELOPE_MAX_SALE))

with st.sidebar:
    st.header("Load")
    days = st.number_input("Look back (days)", 1, 60, settings.RELIST_LOOKBACK_DAYS)
    if st.button("Load ended auctions", type="primary", use_container_width=True):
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
                st.error("Could not load from eBay: {}".format(exc))
    st.caption("Reading changes nothing on eBay. Only **Relist** does.")

if not state["ended_loaded"]:
    st.info("Press **Load ended auctions** to begin.")
    st.stop()

rows = [r for r in state["ended_rows"] if r["sku"] not in state["ended_done"]]
boxed_rows = state["ended_boxed"]
unshipped_boxed = [r for r in boxed_rows if not r["shipped"]]

metrics = st.columns(4)
metrics[0].metric("No bids", len([r for r in rows if r["reason"] == REASON_NO_BIDS]))
metrics[1].metric("Buyer didn't pay", len([r for r in rows if r["reason"] != REASON_NO_BIDS]))
metrics[2].metric("Already back up", state["ended_live_again"],
                  help="Ended auctions whose card is live again, relisted here or on eBay.")
metrics[3].metric("Ship boxed", len(unshipped_boxed),
                  help="Unshipped sales over ${:.0f} that were listed on envelope shipping."
                  .format(settings.ENVELOPE_MAX_SALE))

for kind, message in state["ended_results"]:
    getattr(st, kind)(message)

# ------------------------------------------------------------------ ship boxed

if boxed_rows:
    st.subheader("Ship these boxed")
    st.caption("These sold for more than \\${0:.0f} but the buyer paid envelope shipping. "
               "eBay won't sell an eBay Standard Envelope label for a sale over \\${0:.0f}, so "
               "ship them tracked in a box. The extra postage is on you this time; new "
               "auctions for cards worth \\${1:.0f}+ now list boxed from the start."
               .format(settings.ENVELOPE_MAX_SALE, settings.AUCTION_BOXED_FROM))
    st.dataframe(pd.DataFrame([{
        "Card": r["title"],
        "Sold": r["sold_at"].astimezone().strftime("%m/%d %I:%M %p") if r["sold_at"] else "",
        "Sale": r["sale_price"],
        "Buyer paid shipping": r["shipping_paid"],
        "Status": "shipped" if r["shipped"] else ("paid - ship boxed" if r["paid"] else "awaiting payment"),
        "Listing": r["view_url"],
    } for r in boxed_rows]), hide_index=True, use_container_width=True, column_config={
        "Sale": st.column_config.NumberColumn(format="$%.2f"),
        "Buyer paid shipping": st.column_config.NumberColumn(format="$%.2f"),
        "Listing": st.column_config.LinkColumn(display_text="open"),
    })
    st.divider()

# ------------------------------------------------------------------ relist

st.subheader("Relist")
if not rows:
    st.success("Nothing to relist in the last {} days.".format(int(days)))
else:
    controls = st.columns([2, 2, 2, 2])
    cut_pct = controls[0].slider(
        "Lower no-bid openers by (%)", 0, 50, int(settings.RELIST_PRICE_CUT_PCT), step=5,
        help="Never below your ${:.2f} AUCTION_MIN_START. Unpaid auctions keep their "
             "opening bid - they had a real bidder.".format(settings.AUCTION_MIN_START))
    length_labels = ["Keep current"] + [d.replace("DAYS_", "") + " days" for d in DURATIONS]
    length = controls[1].selectbox("Auction length", length_labels)
    duration = "" if length == "Keep current" else "DAYS_" + length.split()[0]
    end_day = controls[2].selectbox("End day", ["As soon as it's listed"] + WEEKDAYS,
                                    help="Pick a day to schedule each auction to end then.")
    end_time = controls[3].time_input("End time (Eastern)", dtime(20, 0), step=900,
                                      disabled=end_day not in WEEKDAYS)
    refresh_title = st.checkbox(
        "Rebuild titles from the item specifics",
        help="Kept as is when the rebuilt title would drop the print run, card number, "
             "RC, Auto or a grade.")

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
            "Was": st.column_config.NumberColumn(format="$%.2f"),
            "Opens at": st.column_config.NumberColumn(
                format="$%.2f", min_value=float(settings.AUCTION_MIN_START), step=0.01),
            "Relisted": st.column_config.NumberColumn(help="Times CardFlow has relisted it"),
            "sku": None,
        },
    )

    chosen = edited[edited["Relist"]]
    st.caption("Edit a title or opening bid in the table before relisting. Shipping "
               "goes boxed when the card already listed boxed or its opener is "
               "\\${:.0f}+.".format(settings.AUCTION_BOXED_FROM))

    if state["ended_outside"]:
        with st.expander("{} made outside CardFlow - relist those in Seller Hub"
                         .format(len(state["ended_outside"]))):
            for r in state["ended_outside"]:
                st.markdown("- [{}]({}) - {}".format(r["title"] or r["listing_id"],
                                                     r["view_url"], r["reason"]))

    go_cols = st.columns([3, 2])
    confirm = go_cols[0].checkbox("Put {} auction(s) back up on eBay{}".format(
        len(chosen), " at their scheduled times" if end_at else ""))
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
            bar.progress(done / len(chosen), text="Relisted {} of {}".format(done, len(chosen)))
        bar.empty()
        state["ended_results"] = results
        st.rerun()
