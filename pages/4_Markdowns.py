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
from utils import ui  # noqa: E402

ui.setup_page("Markdowns", "📉",
              "Price cuts for listings sitting unsold. Nothing on eBay changes until you "
              "press Approve.")

state = st.session_state

with st.sidebar:
    ui.side_label("How the plan is made")
    st.markdown(ui.md(
        "- Listings unsold **{stale:.0f}+ days** at their price.\n"
        "- Cut to just under the cheapest live copy of the same card, or a standard "
        "cut when there is none.\n"
        "- At most **{cut:.0f}% per week**, never below **{floor:.0f}%** of sold comps, "
        "never a raise.\n"
        "- ${review:.0f}+ listings and cards whose pricing needs review start unticked.\n"
        "- Rebuilt every morning at 7am.").format(
            stale=settings.MARKDOWN_STALE_DAYS, cut=settings.MARKDOWN_MAX_CUT_PCT,
            floor=settings.MARKDOWN_FLOOR_RATIO * 100, review=settings.MARKDOWN_REVIEW_FROM))


def age_words(age):
    if age is None:
        return "an unknown time"
    if age < 1:
        return "{:.0f} minutes".format(age * 60)
    return "{:.0f} hours".format(age)


# ------------------------------------------------------------------ plan bar

plan = markdown_service.load_plan()

with st.container(border=True):
    top = st.columns([4, 1], vertical_alignment="center")
    with top[1]:
        if st.button("Rebuild now", use_container_width=True,
                     help="Reloads your live listings and looks up competing listings to "
                          "make a fresh plan. Read-only on eBay; takes a few minutes."):
            status = st.status("Building the markdown plan...", expanded=True)
            try:
                plan = markdown_service.build(on_progress=status.write)
                markdown_service.save_plan(plan)
                status.update(label="Plan rebuilt", state="complete", expanded=False)
                state.pop("md_results", None)
                state["md_editor_version"] = state.get("md_editor_version", 0) + 1
            except Exception as exc:
                status.update(label=ui.md("Rebuild failed: {}".format(exc)), state="error")

    if not plan:
        top[0].markdown("**No plan yet**")
    else:
        age = markdown_service.plan_age_hours(plan)
        fresh = ui.pill("Fresh", "ok") if age is not None and age <= 36 else ui.pill("Over a day old", "warn")
        top[0].markdown(
            '<b>Plan built {} ago</b> &nbsp;{}<br><span class="cf-muted">{} UTC · from {} card '
            'listings, {} sitting unsold</span>'.format(
                age_words(age), fresh, plan.get("built_at", "?").replace("T", " ")[:16],
                plan.get("card_listings", "?"), plan.get("candidates", "?")),
            unsafe_allow_html=True)

if not plan:
    ui.empty_state("No markdown plan yet",
                   "It is built every morning at 7am by the CardFlow Markdowns scheduled "
                   "task, or press Rebuild now.")
    st.stop()

rows = plan.get("rows", [])
pending = [r for r in rows if not r.get("applied_at")]

ui.stats([
    ("Listings", len(pending)),
    ("Ticked", sum(1 for r in pending if r["ticked"])),
    ("Total cut", "${:,.2f}".format(sum(r["cut"] for r in pending if r["ticked"]))),
    ("Applied", len(rows) - len(pending)),
], helps=[
    "Markdowns in this plan not applied yet.",
    "Rows that will change when you press Approve.",
    "Dollars off across the ticked rows, at the planned prices.",
    "Markdowns already applied from this plan.",
])

# ------------------------------------------------------------------ results

for result in state.get("md_results", []):
    name = result["title"][:60]
    if result["ok"]:
        st.success(ui.md("{}: ${:,.2f} -> ${:,.2f}{}".format(
            name, result["old"], result["new"],
            " ({})".format(result["note"]) if result["note"] else "")))
    else:
        st.error(ui.md("{}: {}".format(name, result["error"])))

plan_tab, log_tab = st.tabs(["Today's plan", "Recent markdowns"])

# ------------------------------------------------------------------ table

with plan_tab:
    if not pending:
        ui.empty_state("Nothing left to mark down", "Every markdown in this plan is applied.")
    else:
        st.markdown(
            '{} rows change when you press Approve. {} rows stay as they are; '
            '<b>Why</b> says what to check before ticking them.'.format(
                ui.pill("Ticked", "accent"), ui.pill("Held", "warn")),
            unsafe_allow_html=True)

        def why(r):
            if r.get("untick_reason"):
                return r["untick_reason"]
            # reason reads "unsold N days at $X: why"; Days and Now already show the first part.
            return r["reason"].split(": ", 1)[-1]

        table = pd.DataFrame([{
            "Apply": bool(r["ticked"]),
            "Status": "Held" if r.get("untick_reason") else "Ready",
            "Title": r["title"][:80],
            "Now": r["current"],
            "New price": r["target"],
            "Cut %": r["cut_pct"],
            "Why": why(r),
            "Floor": r["floor"],
            "Cheapest rival": r.get("cheapest_comparable"),
            "Sold comps": r.get("comp_value"),
            "Days": r.get("days_at_price"),
            "Rival": r.get("comparable_url") or None,
            "Listing": r.get("view_url") or None,
            "key": r["key"],
        } for r in pending])

        edited = st.data_editor(
            table, key="md_editor_{}_{}".format(plan.get("built_at"),
                                                state.get("md_editor_version", 0)),
            hide_index=True, use_container_width=True,
            disabled=[c for c in table.columns if c not in ("Apply", "New price")],
            column_config={
                "Apply": st.column_config.CheckboxColumn(
                    width="small", help="Ticked rows change when you press Approve"),
                "Status": st.column_config.TextColumn(
                    width="small", help="Held rows start unticked; Why says what to check"),
                "Now": st.column_config.NumberColumn(format="$%.2f"),
                "New price": st.column_config.NumberColumn(
                    format="$%.2f", min_value=0.99, step=0.01,
                    help="Editable. A price at or above Now is refused"),
                "Cut %": st.column_config.NumberColumn(format="%.1f%%"),
                "Why": st.column_config.TextColumn(width="large"),
                "Floor": st.column_config.NumberColumn(
                    format="$%.2f", help="Lowest price the rules allow"),
                "Cheapest rival": st.column_config.NumberColumn(format="$%.2f"),
                "Sold comps": st.column_config.NumberColumn(format="$%.2f"),
                "Days": st.column_config.NumberColumn(format="%.0f", help="Days unsold at this price"),
                "Rival": st.column_config.LinkColumn(display_text="view"),
                "Listing": st.column_config.LinkColumn(display_text="view"),
                "key": None,
            },
        )

        chosen = edited[edited["Apply"]]
        by_key = {r["key"]: r for r in pending}
        below_floor = [line["Title"][:40] for _, line in chosen.iterrows()
                       if pd.notna(line["New price"])
                       and line["New price"] < by_key[line["key"]]["floor"]]
        if below_floor:
            st.warning(ui.md("Edited below the floor: " + "; ".join(below_floor)))

        if st.button(ui.md("Approve {} ticked markdown(s) - ${:,.2f} off".format(
                len(chosen), sum(by_key[k]["current"] - float(p) for k, p in
                                 zip(chosen["key"], chosen["New price"]) if pd.notna(p)))),
                type="primary", disabled=chosen.empty,
                help="Changes the price of every ticked listing on eBay now."):
            prices = {line["key"]: float(line["New price"]) for _, line in chosen.iterrows()
                      if pd.notna(line["New price"])}
            with st.spinner("Updating {} listing(s) on eBay...".format(len(chosen))):
                state["md_results"] = markdown_service.apply_markdowns(
                    plan, list(chosen["key"]), prices=prices)
            st.rerun()

    if plan.get("skipped") or plan.get("lookup_errors"):
        with st.expander("Not in the plan ({})".format(
                sum(plan.get("skipped", {}).values()))):
            for reason, count in sorted(plan.get("skipped", {}).items(), key=lambda item: -item[1]):
                st.markdown(ui.md("- {} {}".format(count, reason)))
            if plan.get("lookup_errors"):
                st.caption("{} lookup error(s)".format(len(plan["lookup_errors"])))
                for line in plan["lookup_errors"]:
                    st.text(line)

# ------------------------------------------------------------------ log

with log_tab:
    log = markdown_service.load_log()
    if not log:
        ui.empty_state("No markdowns applied yet")
    else:
        st.dataframe(pd.DataFrame([{
            "When (UTC)": entry["at"].replace("T", " ")[:16],
            "Result": "ok" if entry["ok"] else "failed",
            "Listing": entry["title"][:70],
            "Was": entry["old"],
            "Now": entry["new"],
            "Note": entry.get("note", "") if entry["ok"] else entry.get("error", ""),
        } for entry in reversed(log[-50:])]), hide_index=True, use_container_width=True,
            column_config={"Was": st.column_config.NumberColumn(format="$%.2f"),
                           "Now": st.column_config.NumberColumn(format="$%.2f")})
