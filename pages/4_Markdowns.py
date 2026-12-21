"""Markdowns: today's prepared price cuts for listings that are sitting unsold.

The plan is built every morning by tools/build_markdowns.py (scheduled task) or by
Rebuild now below. Nothing on eBay changes until you press Approve.
"""

import sys
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings  # noqa: E402
from services import markdown_service  # noqa: E402

st.set_page_config(page_title="CardFlow - Markdowns", page_icon="📉", layout="wide")

st.title("Markdowns")
st.caption(
    "Listings unsold {:.0f}+ days at their price, cut to just under the cheapest live copy "
    "of the same card (or a standard cut when there is none). At most {:.0f}% per week, "
    "never below {:.0f}% of sold comps, never a raise. **Nothing changes on eBay until you "
    "press Approve.**".format(settings.MARKDOWN_STALE_DAYS, settings.MARKDOWN_MAX_CUT_PCT,
                              settings.MARKDOWN_FLOOR_RATIO * 100))

state = st.session_state


def dollars(value):
    return "${:,.2f}".format(value).replace("$", "\\$")


# ------------------------------------------------------------------ plan header

plan = markdown_service.load_plan()

top = st.columns([3, 1])
with top[1]:
    if st.button("Rebuild now", use_container_width=True,
                 help="Reloads your live listings and looks up competing listings. "
                      "Read-only on eBay; takes a few minutes."):
        status = st.status("Building the markdown plan...", expanded=True)
        try:
            plan = markdown_service.build(on_progress=status.write)
            markdown_service.save_plan(plan)
            status.update(label="Plan rebuilt", state="complete", expanded=False)
            state.pop("md_results", None)
            state["md_editor_version"] = state.get("md_editor_version", 0) + 1
        except Exception as exc:
            status.update(label="Rebuild failed: {}".format(exc), state="error")

if not plan:
    top[0].info("No markdown plan yet. It is built every morning at 7am by the "
                "'CardFlow Markdowns' scheduled task, or press **Rebuild now**.")
    st.stop()

age = markdown_service.plan_age_hours(plan)
rows = plan.get("rows", [])
pending = [r for r in rows if not r.get("applied_at")]
with top[0]:
    age_text = ("{:.0f} minutes".format(age * 60) if age is not None and age < 1
                else "{:.0f} hours".format(age) if age is not None else "unknown time")
    st.markdown("**Plan built {} ago** ({} UTC) from {} card listing(s), {} sitting.".format(
        age_text, plan.get("built_at", "?").replace("T", " "),
        plan.get("card_listings", "?"), plan.get("candidates", "?")))
    if age is not None and age > 36:
        st.warning("This plan is over a day old - prices may have moved. Consider "
                   "**Rebuild now**.")

metrics = st.columns(4)
metrics[0].metric("Markdowns", len(pending))
metrics[1].metric("Ticked", sum(1 for r in pending if r["ticked"]))
metrics[2].metric("Total cut (ticked)", "${:,.2f}".format(
    sum(r["cut"] for r in pending if r["ticked"])))
metrics[3].metric("Applied from this plan", len(rows) - len(pending))

if plan.get("skipped"):
    st.caption("Not in the plan: " + "; ".join(
        "{} {}".format(count, reason) for reason, count in
        sorted(plan["skipped"].items(), key=lambda item: -item[1])) + ".")
if plan.get("lookup_errors"):
    with st.expander("{} lookup error(s)".format(len(plan["lookup_errors"]))):
        for line in plan["lookup_errors"]:
            st.text(line)

# ------------------------------------------------------------------ results

for result in state.get("md_results", []):
    name = result["title"][:60]
    if result["ok"]:
        st.success("{}: {} -> {}{}".format(name, dollars(result["old"]), dollars(result["new"]),
                                          " ({})".format(result["note"]) if result["note"] else ""))
    else:
        st.error("{}: {}".format(name, result["error"]).replace("$", "\\$"))

# ------------------------------------------------------------------ table

st.divider()

if not pending:
    st.info("Nothing left to mark down in this plan.")
else:
    table = pd.DataFrame([{
        "Apply": bool(r["ticked"]),
        "Title": r["title"][:80],
        "Now": r["current"],
        "New price": r["target"],
        "Cut %": r["cut_pct"],
        "Floor": r["floor"],
        "Cheapest rival": r.get("cheapest_comparable"),
        "Sold comps": r.get("comp_value"),
        "Days": r.get("days_at_price"),
        "Why": r["reason"] + (" | UNTICKED: " + r["untick_reason"] if r.get("untick_reason") else ""),
        "Rival": r.get("comparable_url") or None,
        "Listing": r.get("view_url") or None,
        "key": r["key"],
    } for r in pending])

    edited = st.data_editor(
        table, key="md_editor_{}_{}".format(plan.get("built_at"), state.get("md_editor_version", 0)),
        hide_index=True, use_container_width=True,
        disabled=[c for c in table.columns if c not in ("Apply", "New price")],
        column_config={
            "Apply": st.column_config.CheckboxColumn(width="small"),
            "Now": st.column_config.NumberColumn(format="$%.2f"),
            "New price": st.column_config.NumberColumn(format="$%.2f", min_value=0.99, step=0.01),
            "Cut %": st.column_config.NumberColumn(format="%.1f%%"),
            "Floor": st.column_config.NumberColumn(format="$%.2f"),
            "Cheapest rival": st.column_config.NumberColumn(format="$%.2f"),
            "Sold comps": st.column_config.NumberColumn(format="$%.2f"),
            "Days": st.column_config.NumberColumn(format="%.0f"),
            "Rival": st.column_config.LinkColumn(display_text="view"),
            "Listing": st.column_config.LinkColumn(display_text="view"),
            "key": None,
        },
    )
    st.caption("Untick anything you want to keep. You can edit New price, but a price at "
               "or above Now is refused. $100+ listings and cards whose pricing needs "
               "review start unticked.")

    chosen = edited[edited["Apply"]]
    by_key = {r["key"]: r for r in pending}
    below_floor = [line["Title"][:40] for _, line in chosen.iterrows()
                   if pd.notna(line["New price"]) and line["New price"] < by_key[line["key"]]["floor"]]
    if below_floor:
        st.warning("Edited below the floor: " + "; ".join(below_floor))

    if st.button("Approve {} ticked markdown(s) - ${:,.2f} off".format(
            len(chosen), sum(by_key[k]["current"] - float(p) for k, p in
                             zip(chosen["key"], chosen["New price"]) if pd.notna(p))),
            type="primary", disabled=chosen.empty):
        prices = {line["key"]: float(line["New price"]) for _, line in chosen.iterrows()
                  if pd.notna(line["New price"])}
        with st.spinner("Updating {} listing(s) on eBay...".format(len(chosen))):
            state["md_results"] = markdown_service.apply_markdowns(
                plan, list(chosen["key"]), prices=prices)
        st.rerun()

# ------------------------------------------------------------------ log

st.divider()
st.subheader("Recent markdowns")
log = markdown_service.load_log()
if not log:
    st.caption("No markdowns applied yet.")
else:
    st.dataframe(pd.DataFrame([{
        "When (UTC)": entry["at"].replace("T", " "),
        "Listing": entry["title"][:70],
        "Was": entry["old"],
        "Now": entry["new"],
        "Result": "ok" + (" - " + entry["note"] if entry.get("note") else "")
                  if entry["ok"] else "FAILED: " + entry.get("error", ""),
    } for entry in reversed(log[-50:])]), hide_index=True, use_container_width=True,
        column_config={"Was": st.column_config.NumberColumn(format="$%.2f"),
                       "Now": st.column_config.NumberColumn(format="$%.2f")})
