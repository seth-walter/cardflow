"""CardFlow: scan on the fi-7160, cards appear and identify themselves.

PaperStream Capture writes duplex JPEGs into a watched folder. Images are paired in
arrival order (1st = front, 2nd = back), queued to background workers that identify,
price, and create the eBay draft, then rendered here for editing and publishing.
"""

import html
import re
import tempfile
import time
import traceback
from pathlib import Path

import requests
import streamlit as st

from config import settings
from core.batch_processor import ensure_card_category, reupload_rotated_images
from core.listing_builder import apply_title_to_description, build_comp_query
from services import gemini_service, webhook
from services.price_sources import sold_search_status
from services.card_aspects import match_title_year
from utils import notices, ui
from utils.text_utils import ebay_safe
from services.comp_links import build_comp_links
from core.scan_ledger import count as ledger_count, forget_all as ledger_forget
from core.scan_session import (
    STATUS_COLLX,
    STATUS_DRAFT,
    STATUS_ERROR,
    STATUS_EXPORTED,
    STATUS_PROCESSING,
    STATUS_PUBLISHED,
    RETIRE_ARCHIVE,
    RETIRE_DELETE,
    RETIRE_KEEP,
    ScanSession,
    retire_files,
)
from services.cdp_export import read_template, write_export
from services.ebay_auction import cheap_clear_out, net_after_fees, recommend_start_price
from services.ebay_inventory import create_or_replace_inventory_item
from services.parallel_refs import learn_from_published
from services.ebay_offers import (
    bulk_publish_offers, create_draft_offer, delete_draft_offer, get_listing_url,
    suggested_min_offer, update_offer_full,
)

ui.setup_page("CardFlow", "🃏", show_header=False)

missing = settings.missing_required()
if missing:
    st.error("CardFlow is not set up yet. Missing from .env: **{}**".format(", ".join(missing)))
    st.info("Copy `.env.example` to `.env` and fill it in - the README walks through each "
            "value. `python tools/ebay_setup.py` finds your eBay policy IDs for you.")
    st.stop()

DEFAULT_DESCRIPTION = (
    "Please review photos carefully for exact condition.\n"
    "Exact card shown.\n"
    "Shipped securely."
)

SCAN_ARCHIVE = "moved to a 'published' subfolder"
SCAN_DELETE = "deleted"
SCAN_KEEP = "left in the folder"
SCAN_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"}

STATUS_PILLS = {
    STATUS_PROCESSING: ("Identifying", "info"),
    STATUS_DRAFT: ("Draft", "accent"),
    STATUS_PUBLISHED: ("Live on eBay", "ok"),
    STATUS_ERROR: ("Error", "bad"),
    STATUS_COLLX: ("CollX pile", "muted"),
    STATUS_EXPORTED: ("Exported for CollX", "muted"),
}


@st.cache_resource
def get_scan_session() -> ScanSession:
    return ScanSession(persist_path=settings.SESSION_STATE_PATH)


session = get_scan_session()


def trim_title(title, max_len: int = 80) -> str:
    # Hand edits too: a pasted ★ or ™ gets the whole listing rejected.
    return ebay_safe(title)[:max_len].strip()


FORMAT_FIXED = "Buy It Now"
FORMAT_AUCTION = "Auction"

OPENAI_BILLING_URL = "https://platform.openai.com/settings/organization/billing/overview"
GEMINI_BILLING_URL = "https://ai.studio/projects"
OUT_OF_CREDIT = r"insufficient_quota|no credits|exceeded your current quota|RESOURCE_EXHAUSTED"


def ensure_widget_defaults(card) -> None:
    """Seed edit widgets once, the first time a card renders with identified data."""
    card_id = card["id"]
    if st.session_state.get("seeded_" + card_id):
        return

    price = float(card.get("price") or 9.99)
    st.session_state["title_" + card_id] = trim_title(
        card.get("title") or card.get("card_name") or card.get("front_name")
    )
    st.session_state["price_" + card_id] = price
    st.session_state["desc_" + card_id] = card.get("description") or DEFAULT_DESCRIPTION
    st.session_state["offers_" + card_id] = bool(card.get("best_offer_enabled", True))
    st.session_state["minoffer_" + card_id] = float(
        card.get("min_offer_price") or suggested_min_offer(price)
    )
    st.session_state["format_" + card_id] = (
        FORMAT_AUCTION if card.get("listing_format") == "AUCTION" else FORMAT_FIXED)
    # Seeded for every card, so switching a Buy It Now draft to auction starts from the
    # recommended opening bid rather than from nothing.
    st.session_state["start_" + card_id] = float(
        card.get("auction_start_price")
        or recommend_start_price(card.get("price_data") or {}, price)["start_price"]
    )
    st.session_state.setdefault("select_" + card_id, False)
    st.session_state["seeded_" + card_id] = True


def offers_on_for_buy_it_now(card_id: str) -> None:
    """An auction card switched to Buy It Now comes in with offers off; turn them on."""
    if st.session_state.get("format_" + card_id) == FORMAT_FIXED:
        st.session_state["offers_" + card_id] = True


def webhook_on(card_id: str, price) -> bool:
    """Your own choice on the card's webhook switch, or on by price if you never touched it."""
    choice = st.session_state.get("webhook_choice_" + card_id)
    return webhook.enabled() and (webhook.wanted(price) if choice is None else choice)


def keep_webhook_choice(card_id: str) -> None:
    st.session_state["webhook_choice_" + card_id] = st.session_state["webhook_" + card_id]


def select_for_publish(card_ids, selected: bool) -> None:
    # A callback, because the checkboxes are already drawn when the buttons are.
    for card_id in card_ids:
        st.session_state["select_" + card_id] = selected



def sync_description_to_title(card_id: str) -> None:
    """Keep the description's opening line in step with an edited title.

    Runs as the title box's on_change callback, before any widget is drawn this pass.
    Only the headline paragraph changes; condition notes and hand-written text stay.
    """
    title = st.session_state.get("title_" + card_id, "")
    description = st.session_state.get("desc_" + card_id, "")
    st.session_state["desc_" + card_id] = apply_title_to_description(description, title)



# --------------------------------------------------------------------- sidebar

with st.sidebar:
    ui.side_label("Scanner")
    st.markdown(ui.pill("Scanning", "ok") if session.is_scanning
                else ui.pill("Stopped", "muted"), unsafe_allow_html=True)

    start_col, stop_col = st.columns(2)
    if start_col.button("Start scanning", type="primary", use_container_width=True,
                        disabled=session.is_scanning,
                        help="Watch the scanner folder. Each card is identified, priced "
                             "and drafted as its front and back land."):
        session.start(st.session_state.get("scan_folder", session.folder),
                      st.session_state.get("max_cards", session.max_cards),
                      st.session_state.get("workers", session.workers),
                      st.session_state.get("import_existing", True))
        st.rerun()

    if stop_col.button("Stop", use_container_width=True, disabled=not session.is_scanning,
                       help="Stop watching the folder. Cards already scanned keep going."):
        session.stop()
        st.rerun()

    folder_value = st.text_input(
        "Scanner folder", value=session.folder, key="scan_folder",
        help="Where PaperStream Capture saves your scans. CardFlow watches this folder.",
    )

    if "auto_publish_toggle" not in st.session_state:
        st.session_state["auto_publish_toggle"] = session.auto_publish
    session.auto_publish = st.toggle(
        "Auto-publish safe cards", key="auto_publish_toggle",
        help="On: a card goes live on eBay by itself as soon as it's identified, but only "
             "when everything checks out: priced from real sales (or a cheap card going to "
             "a $1.99 auction), photos upright, no sign of a hit (serial number, auto, "
             "patch, graded, 1/1, SSP) and under ${:,.0f}. Everything else waits below for "
             "you, with the reason. Off: every card waits for you.".format(
                 settings.AUTO_PUBLISH_MAX))

    with st.expander("Scanner settings"):
        max_cards_value = st.number_input(
            "Cards per session", min_value=10, max_value=500, value=session.max_cards,
            step=10, key="max_cards",
            help="Scanning pauses at this many cards so the page stays fast. Clear the "
                 "session (Cleanup, below) to keep going; extra scans wait in line.",
        )
        st.slider(
            "Cards identified at once", min_value=1, max_value=6, value=session.workers,
            key="workers",
            help="How many cards the AI works on in parallel. Higher is faster but can hit "
                 "rate limits; 3 is a good default. Applies the next time you press Start.",
        )
        st.checkbox(
            "Include scans already in the folder", value=True, key="import_existing",
            help="On: scans sitting in the folder when you press Start are picked up too. "
                 "Off: only new scans.",
        )
        st.toggle(
            "Live updates while scanning", value=True, key="auto_refresh",
            help="Refresh the page every 2 seconds while scanning so new cards appear. "
                 "Turn off if the page feels sluggish while you edit.",
        )
        st.selectbox(
            "After a card is listed, its scan files are",
            [SCAN_ARCHIVE, SCAN_DELETE, SCAN_KEEP], key="scan_mode",
            help="Clears listed scans out of the folder so the next stack starts clean. "
                 "Moving keeps the full-size originals in a 'published' subfolder.",
        )
    if max_cards_value != session.max_cards:
        session.set_max_cards(max_cards_value)
    # Auto-published cards are cleared by the background worker, the same way.
    session.retire_mode = {SCAN_DELETE: RETIRE_DELETE, SCAN_KEEP: RETIRE_KEEP}.get(
        st.session_state.get("scan_mode"), RETIRE_ARCHIVE)

    ui.side_label("Fix a problem")
    with st.expander("Scanner misfed a card"):
        st.caption("Scans pair up in order: front, back, front, back. If a card went "
                   "through single or a sheet was skipped, fix the line here before "
                   "scanning more.")
        if st.button("List the leftover scan on its own", use_container_width=True,
                     help="The unpaired scan waiting in line becomes a single-sided card."):
            if session.flush_single_sided():
                st.rerun()
            else:
                notices.post("sidebar", "warning", "Nothing unpaired in the queue.")
        if st.button("Throw away scans waiting in line", use_container_width=True,
                     help="Skips every scan that hasn't been paired yet, so pairing starts "
                          "fresh with the next scan. Files stay in the folder."):
            session.drop_backlog()
            st.rerun()

    with st.expander("Add photos without the scanner"):
        manual_files = st.file_uploader(
            "Photos, in front, back order",
            type=["jpg", "jpeg", "png", "webp"],
            accept_multiple_files=True,
            key="manual_upload",
        )
        if manual_files and st.button("Add these photos", use_container_width=True):
            staging = Path(tempfile.gettempdir()) / "ebay_card_lister_manual"
            staging.mkdir(parents=True, exist_ok=True)
            staged_paths = []
            for order, uploaded in enumerate(manual_files):
                target = staging / "{}_{:03d}_{}".format(int(time.time()), order, uploaded.name)
                target.write_bytes(uploaded.getvalue())
                staged_paths.append(target)
            session.enqueue_paths(staged_paths)
            st.rerun()

    with st.expander("Cleanup"):
        if st.checkbox("I want to clear this session",
                       help="Removes every card from this page. Live listings are not "
                            "touched, and listed scans are still remembered."):
            if st.button("Clear all cards", type="secondary", use_container_width=True):
                for key in [k for k in st.session_state.keys() if k.startswith(
                    ("title_", "price_", "desc_", "offers_", "minoffer_", "select_", "seeded_",
                     "webhook_card", "webhook_choice_")
                )]:
                    del st.session_state[key]
                session.reset()
                st.rerun()

        # The folder listing is disk I/O, so it only runs when the control is opened
        # rather than on every interaction with the page.
        if st.checkbox("I want to empty the scanner folder", key="confirm_clear_folder",
                       help="Permanently deletes the scan images in the folder."):
            inbox_files = []
            try:
                inbox_path = Path(folder_value)
                if inbox_path.is_dir():
                    inbox_files = [p for p in inbox_path.iterdir()
                                   if p.is_file() and p.suffix.lower() in SCAN_EXTENSIONS]
            except OSError:
                pass

            if st.button("Delete {} scan file(s)".format(len(inbox_files)),
                         use_container_width=True, disabled=not inbox_files):
                removed, failed = 0, 0
                for path in inbox_files:
                    try:
                        path.unlink()
                        removed += 1
                    except OSError:
                        failed += 1
                session.drop_backlog()
                notices.post("sidebar", "warning", "Deleted {} file(s).".format(removed)
                             + (" {} could not be deleted.".format(failed) if failed else ""))

        if st.checkbox("Let me list scans I already listed", key="confirm_forget_history",
                       help="CardFlow remembers {} listed scan(s) and skips them, so nothing "
                            "is listed twice. Only forget them if you want duplicates."
                            .format(ledger_count())):
            if st.button("Forget listed scans", use_container_width=True):
                notices.post("sidebar", "warning",
                             "Forgot {} remembered scan(s).".format(ledger_forget()))

    notices.show("sidebar")


# ---------------------------------------------------------------------- status

# Read the version first: any change that lands while rendering leaves version ahead of
# what we recorded, so the live_sync fragment redraws instead of sitting on stale cards.
st.session_state["_rendered_version"] = session.version
cards = session.snapshot()
stats = session.stats()

ui.header(
    "CardFlow",
    "Feed cards through the scanner. Each one is identified, priced and listed as it lands.",
    status=("Scanning", "ok") if session.is_scanning else ("Stopped", "muted"),
)

waiting_for_you = sum(1 for c in cards if c.get("status") == STATUS_DRAFT)
tiles = [
    ("Scanned", "{} / {}".format(stats["total"], stats["max_cards"])),
    ("Identifying", stats["processing"]),
    ("Waiting for you", waiting_for_you),
    ("Live on eBay", stats["published"]),
    ("Errors", stats["errors"]),
    ("Images queued", stats["backlog"]),
]
helps = [
    "Cards in this session, out of the per-session limit (Scanner settings).",
    "Cards the AI is reading and pricing right now.",
    "Drafts that need a look or a click before they go live.",
    "Listed on eBay from this session, by you or by auto-publish.",
    "Cards that failed. Each one has a Retry button.",
    "Scans waiting to be paired or for room under the card limit."
    + (" {} already-listed scan(s) were skipped.".format(stats["skipped_duplicates"])
       if stats["skipped_duplicates"] else ""),
]
if settings.COLLX_UNDER > 0:
    tiles.append(("CollX pile", stats["collx"]))
    helps.append("Cards under ${:.0f} set aside for the Card Dealer Pro export.".format(
        settings.COLLX_UNDER))
ui.stats(tiles, helps)

comps_status = sold_search_status()
if comps_status["text"]:
    (st.warning if comps_status["warn"] else st.caption)(ui.md(comps_status["text"]))

if stats["total"]:
    st.progress(min(1.0, stats["total"] / float(stats["max_cards"])))

if stats["paused_for_cap"]:
    st.warning(
        "Card cap of {} reached. Intake is paused with {} image(s) waiting — publish and clear "
        "the session (or raise the cap) to continue.".format(stats["max_cards"], stats["backlog"])
    )
elif stats["capacity_left"] <= 10 and stats["total"]:
    st.info("{} card slot(s) left before intake pauses.".format(stats["capacity_left"]))

if stats["skipped_duplicates"]:
    st.info(
        "Skipped {} scan(s) already listed in an earlier session, so nothing was listed "
        "twice. The activity log at the bottom says which.".format(
            stats["skipped_duplicates"])
    )

if stats["watcher_error"]:
    st.error("Watcher problem: {}".format(stats["watcher_error"]))

if gemini_service.on_free_tier:
    st.warning("**Paid Gemini credit is used up - identifying on the free-tier key.** Slower "
               "under its rate limits, and Google may train on these scans. Add credit and "
               "restart CardFlow to go back to the paid key.")
    st.link_button("Add credit", GEMINI_BILLING_URL)

# An empty balance fails every card (OpenAI 429, Gemini 402). Without this the stack just
# fills with identical red errors and the cause is buried in each one.
out_of_credit = [c for c in cards if c.get("status") == STATUS_ERROR
                 and re.search(OUT_OF_CREDIT, c.get("error") or "", re.IGNORECASE)]
if out_of_credit:
    gemini = settings.VISION_MODEL.startswith("gemini")
    st.error("**{} is out of credit.** {} card(s) could not be identified. Add credit, "
             "then retry them.".format("Gemini" if gemini else "OpenAI", len(out_of_credit)))
    credit_cols = st.columns([1, 1, 3])
    credit_cols[0].link_button("Add credit", GEMINI_BILLING_URL if gemini else OPENAI_BILLING_URL,
                               type="primary")
    if credit_cols[1].button("Retry {} card(s)".format(len(out_of_credit)), key="retry_credit"):
        for card in out_of_credit:
            session.retry(card["id"])
        st.rerun()

if not session.is_scanning and not cards:
    ui.empty_state(
        "Ready when you are",
        "Press Start scanning in the sidebar, then feed the stack (duplex, so each card "
        "gives a front and a back).")


# ------------------------------------------------------------------ live sync

refresh_seconds = 2 if (session.is_scanning and st.session_state.get("auto_refresh", True)) else None


@st.fragment(run_every=refresh_seconds)
def live_sync():
    """Cheap poll: only forces a full redraw when the session actually changed."""
    if session.version != st.session_state.get("_rendered_version"):
        st.rerun(scope="app")

    if not session.is_scanning:
        return

    # No folder listing here: this ticks every 2s, and the queued-images metric above
    # already reports intake without touching the disk.
    st.caption("Live · updated {} · {} card(s) in progress".format(
        time.strftime("%H:%M:%S"), session.stats()["active_jobs"]))


live_sync()


# ------------------------------------------------------------------ card list

@st.fragment
def render_card_previews(card_id: str) -> None:
    """Previews plus rotate controls, isolated so a rotate repaints one card only.

    Reads the card fresh rather than from the page snapshot, because the snapshot is
    already stale by the time a rotate is handled.
    """
    card = session.get_card(card_id) or {}

    if not card.get("thumb_path"):
        st.caption("No preview")
        return

    for side, thumb_key in (("front", "thumb_path"), ("back", "back_thumb_path")):
        if not card.get(thumb_key):
            continue

        # The image is painted into a placeholder after the clicks are handled, so the
        # new angle shows immediately without asking Streamlit for another rerun.
        image_slot = st.empty()
        left, right = st.columns(2)

        turn = 0
        if left.button("⟲", key="rotl_{}_{}".format(side, card_id),
                       help="Rotate {} left".format(side), use_container_width=True):
            turn = -90
        if right.button("⟳", key="rotr_{}_{}".format(side, card_id),
                        help="Rotate {} right".format(side), use_container_width=True):
            turn = 90

        if turn:
            session.rotate_card_image(card_id, side, turn)
            card = session.get_card(card_id) or card

        thumb = card.get(thumb_key)
        if thumb and Path(thumb).exists():
            image_slot.image(thumb, width=130)

    # Only turns made here since the photos were uploaded need saying: scans the
    # pipeline turned upright were uploaded that way already.
    uploaded = list(card.get("uploaded_rotations") or [0, 0])
    turned = []
    if card.get("front_rotation", 0) != uploaded[0]:
        turned.append("front {}°".format(card["front_rotation"]))
    if card.get("back_rotation", 0) != uploaded[1]:
        turned.append("back {}°".format(card["back_rotation"]))
    if turned:
        st.caption("rotated " + ", ".join(turned) + " · applied on publish")


@st.fragment
def render_card_details(card_id: str) -> None:
    """One card's heading and edit controls, isolated so typing in it reruns only it.

    Without this every keystroke committed to a title re-executed the whole page,
    which is what interaction lag was made of.
    """
    card = session.get_card(card_id) or {}
    status = card.get("status", STATUS_PROCESSING)
    heading = card.get("title") or card.get("card_name") or card.get("front_name", "")

    tags = [STATUS_PILLS.get(status, STATUS_PILLS[STATUS_PROCESSING])]
    if status == STATUS_DRAFT:
        if card.get("value_signals"):
            tags.append(("Possible hit", "bad"))
        if card.get("needs_review"):
            tags.append(("Check price", "warn"))
        elif card.get("auto_hold"):
            tags.append(("Held for you", "warn"))
        if st.session_state.get("format_" + card_id, (
                FORMAT_AUCTION if card.get("listing_format") == "AUCTION"
                else FORMAT_FIXED)) == FORMAT_AUCTION:
            tags.append(("Auction", "info"))
    if card.get("auto_published") and status == STATUS_PUBLISHED:
        tags.append(("Auto", "accent"))

    st.markdown(
        '<div style="font-size:1.05rem;font-weight:700;margin-bottom:0.25rem">{}</div>'
        '<div style="margin-bottom:0.6rem">{}</div>'.format(
            html.escape(heading), ui.pills(tags)),
        unsafe_allow_html=True,
    )

    if status == STATUS_PROCESSING:
        st.caption("Identifying, pricing, and creating the eBay draft…")
        return

    if status == STATUS_ERROR:
        st.error(card.get("error") or "Processing failed.")
        if st.button("Retry this card", key="retry_" + card_id):
            session.retry(card_id)
            st.rerun()
        if card.get("traceback"):
            with st.expander("Error details"):
                st.code(card["traceback"])
        return

    ensure_widget_defaults(card)

    if status in (STATUS_COLLX, STATUS_EXPORTED):
        render_collx_details(card)
        return

    title_value = st.text_input(
        "Title", key="title_" + card_id,
        on_change=sync_description_to_title, args=(card_id,),
        help="Editing this also rewrites the first line of the description.",
    )
    length = len(title_value)
    if length > 80:
        st.error("Title too long ({}/80). It will be trimmed on publish.".format(length))
    elif length > 76:
        st.caption("{}/80 characters".format(length))

    listing_format = st.radio(
        "Format", [FORMAT_FIXED, FORMAT_AUCTION], key="format_" + card_id,
        horizontal=True, on_change=offers_on_for_buy_it_now, args=(card_id,),
        help="Cards under ${:.0f} start as auctions by default. Buy It Now lets you take "
             "offers instead.".format(settings.AUCTION_UNDER),
    )

    price_cols = st.columns([1.1, 1, 1.1])
    if listing_format == FORMAT_AUCTION:
        price_cols[0].number_input("Market value", min_value=0.99, step=0.50,
                                   key="price_" + card_id,
                                   help="What the card sells for. Picks the shipping policy.")
        start_bid = price_cols[1].number_input(
            "Starting bid", min_value=0.99, step=0.50, key="start_" + card_id,
            help="If only one person bids, this is what it sells for.")
        price_cols[2].metric("You keep at the opening bid", "${:,.2f}".format(
            net_after_fees(float(start_bid))), help="After eBay's fees.")
        reason = card.get("auction_reason") or recommend_start_price(
            card.get("price_data") or {}, float(st.session_state.get("price_" + card_id) or 0)
        )["reason"]
        st.caption(ui.md("Opening bid: " + reason))
    else:
        price_cols[0].number_input("Price", min_value=0.99, step=0.50, key="price_" + card_id)
        price_cols[1].checkbox("Allow offers", key="offers_" + card_id,
                               help="Buyers can send you a Best Offer.")
        price_cols[2].number_input("Lowest offer to consider", min_value=0.01, step=0.50,
                                   key="minoffer_" + card_id,
                                   help="Offers below this are declined automatically.")

    # Follows the price until you flip it yourself, then stays where you put it.
    st.session_state["webhook_" + card_id] = webhook_on(
        card_id, st.session_state.get("price_" + card_id))
    st.toggle(
        "Trigger post-publish webhook", key="webhook_" + card_id,
        on_change=keep_webhook_choice, args=(card_id,), disabled=not webhook.enabled(),
        help="Sends this listing's link and price to your webhook once it is live. On by "
             "default from ${:,.2f}. Change that, or the webhook URL, on the Webhooks "
             "page.".format(settings.WEBHOOK_MIN_PRICE))

    price_data = card.get("price_data") or {}
    basis = price_data.get("basis", card.get("price_basis", "ask"))
    source_label = {
        "own_sales": "your own past sales",
        "tcgplayer_market": "TCGplayer market (sold)",
        "compsapi": "real eBay sales",
        "soldcomps": "real eBay sales (backup source)",
        "cheap_asks": "eBay asking prices",
        "pricecharting": "PriceCharting (sold)",
        "sportscardspro": "SportsCardsPro (sold)",
        "ebay_active": "eBay asking prices",
        "fallback": "no comps found",
    }.get(price_data.get("source", card.get("price_source", "")), card.get("price_source", ""))

    if basis == "sold":
        price_line = "Priced from {}: {}".format(source_label, price_data.get("detail", ""))
    else:
        price_line = "Estimate from {}: {}. Not from completed sales.".format(
            source_label, price_data.get("detail", ""))
    offers = price_data.get("offers") or {}
    if offers.get("offer_sales") and offers.get("bin_median") and offers.get("offer_median"):
        price_line += " · {:.0f}% sold by offer, landing around ${:,.2f}".format(
            offers.get("offer_share", 0) * 100, offers["offer_median"])
    st.caption(ui.md(price_line))

    # Everything that needs a human, in one box instead of a stack of alerts.
    checks = []
    if card.get("value_signals"):
        checks.append("**Possible hit** ({}): confirm it, and that the comps are for this "
                      "exact version.".format(", ".join(card["value_signals"])))
    if card.get("needs_review") or price_data.get("needs_review"):
        reasons = price_data.get("review_reasons") or card.get("review_reasons") or []
        checks.append("**Check the price:** " + ("; ".join(reasons) if reasons
                                                  else "thin comp data"))
    for warning in card.get("title_warnings") or []:
        checks.append("**Check the title:** " + warning)
    covered = set(card.get("value_signals") or []) | {"price needs review", "title warning"}
    other_holds = [h for h in card.get("auto_hold") or [] if h not in covered]
    if other_holds and status == STATUS_DRAFT:
        checks.append("**Not auto-published:** " + "; ".join(other_holds))
    if checks:
        st.warning(ui.md("\n".join("- " + c for c in checks)))

    with st.expander("Description"):
        st.text_area("Description", key="desc_" + card_id, height=130,
                     label_visibility="collapsed")

    card_data = card.get("card_data") or {}
    comp_links = build_comp_links(card_data)
    if comp_links:
        st.markdown(
            '<div class="cf-muted" style="font-size:0.85rem">Check the price yourself: {}'
            '</div>'.format(" · ".join(
                '<a href="{}" target="_blank">{}</a>'.format(html.escape(url, quote=True),
                                                             html.escape(label))
                for label, url in comp_links)),
            unsafe_allow_html=True)

    # The raw dumps are large and were being serialised for every card on every rerun,
    # so they are only built when asked for.
    if st.toggle("Show technical details", key="details_" + card_id):
        st.caption("SKU {} · offer {} · {} ({}) · price source {}".format(
            card.get("sku", "-"), card.get("offer_id", "-"), card.get("category_name", "-"),
            card.get("category_id", "-"), card.get("price_source", "-")))
        detail_cols = st.columns(2)
        if card.get("price_data"):
            with detail_cols[0]:
                st.caption("Pricing")
                st.json(card["price_data"], expanded=False)
        if card_data:
            with detail_cols[1]:
                st.caption("Detected card data")
                st.json(card_data, expanded=False)


def render_collx_details(card) -> None:
    """A card in the CollX pile: title and price for the export, or back to eBay."""
    card_id = card["id"]
    exported = card.get("status") == STATUS_EXPORTED

    if exported:
        st.caption("In {} ({}). Import that file in Card Dealer Pro, then send it to "
                   "CollX.".format(Path(card.get("collx_export_file", "")).name or "an export",
                                   card.get("collx_exported_at", "")))
    else:
        st.caption("Priced under ${:.0f}, so no eBay draft was made. It goes out in the next "
                   "Card Dealer Pro export.".format(settings.COLLX_UNDER))

    st.text_input("Title", key="title_" + card_id, disabled=exported)
    cols = st.columns([1, 1, 2])
    cols[0].number_input("Price", min_value=0.99, step=0.50, key="price_" + card_id,
                         disabled=exported)
    if cols[1].button("Move to eBay", key="to_ebay_" + card_id,
                      help="Create an eBay draft for this card instead."):
        try:
            with st.spinner("Creating the eBay draft..."):
                session.update_card(
                    card_id,
                    title=trim_title(st.session_state.get("title_" + card_id) or card.get("title")),
                    price=float(st.session_state.get("price_" + card_id) or card.get("price")),
                )
                session.move_to_ebay(card_id)
            # Re-seed the edit widgets from the new draft's format and offer settings.
            st.session_state.pop("seeded_" + card_id, None)
            st.rerun(scope="app")
        except Exception as exc:
            st.error("Could not create the eBay draft: {}".format(exc))

    price_data = card.get("price_data") or {}
    if price_data.get("detail"):
        cols[2].caption("Price from {}: {}".format(price_data.get("source", "-"),
                                                   price_data.get("detail", "")))
    for warning in card.get("title_warnings") or []:
        st.warning("Check the title: " + warning)


def collect_collx_item(card):
    """A pile card with its current title and price edits, ready to export."""
    card_id = card["id"]
    item = dict(card)
    item["title"] = trim_title(st.session_state.get("title_" + card_id) or card.get("title"))
    item["price"] = float(st.session_state.get("price_" + card_id) or card.get("price") or 0.99)
    return item


def render_live_card(card) -> None:
    """A listed card as one compact row: nothing left to edit, so no form."""
    thumb_col, text_col = st.columns([1, 12])
    thumb = card.get("thumb_path")
    if thumb and Path(thumb).exists():
        thumb_col.image(thumb, width=48)
    tags = [STATUS_PILLS[STATUS_PUBLISHED]]
    if card.get("auto_published"):
        tags.append(("Auto", "accent"))
    if card.get("listing_format") == "AUCTION":
        tags.append(("Auction", "info"))
    link = card.get("listing_url", "")
    sent = webhook.result_for(link).get("status") if link else ""
    if sent in (webhook.SENT, webhook.ERROR):
        tags.append(("Webhook sent", "ok") if sent == webhook.SENT
                    else ("Webhook failed", "warn"))
    text_col.markdown(
        '<div class="cf-row" style="border:none">'
        '<span class="cf-grow"><b>{}</b></span>{}'
        '<span class="cf-num">${:,.2f}</span>{}</div>'.format(
            html.escape(card.get("title") or card.get("card_name") or ""),
            ui.pills(tags), float(card.get("price") or 0),
            ' <a href="{}" target="_blank">View on eBay</a>'.format(html.escape(link))
            if link else ""),
        unsafe_allow_html=True)


VIEW_WAITING = "Waiting for you"
VIEW_WORKING = "In progress"
VIEW_LIVE = "Live"
VIEW_ALL = "All"

if cards:
    def in_view(card, view):
        status = card.get("status", STATUS_PROCESSING)
        if view == VIEW_WAITING:
            return status in (STATUS_DRAFT, STATUS_ERROR, STATUS_COLLX)
        if view == VIEW_WORKING:
            return status == STATUS_PROCESSING
        if view == VIEW_LIVE:
            return status in (STATUS_PUBLISHED, STATUS_EXPORTED)
        return True

    counts = {view: sum(1 for c in cards if in_view(c, view))
              for view in (VIEW_WAITING, VIEW_WORKING, VIEW_LIVE, VIEW_ALL)}
    labels = {view: "{} ({})".format(view, counts[view]) for view in counts}
    if "card_view" not in st.session_state:
        st.session_state["card_view"] = VIEW_WAITING if counts[VIEW_WAITING] else VIEW_ALL

    control_cols = st.columns([4, 1])
    with control_cols[0]:
        view = st.radio(
            "Show", list(counts), key="card_view", format_func=labels.get,
            horizontal=True, label_visibility="collapsed") or VIEW_ALL
    with control_cols[1].popover("View", use_container_width=True):
        newest_first = st.toggle("Newest first", value=True)
        # Smaller pages keep full redraws cheap: every card on screen costs ~10ms of
        # rerun, which is paid again on each page load and auto-refresh tick.
        page_size = st.selectbox("Cards per page", [5, 10, 25, 50], index=2)

    shown = [c for c in cards if in_view(c, view)]
    ordered = list(reversed(shown)) if newest_first else shown
    total_pages = max(1, (len(ordered) + page_size - 1) // page_size)
    page = 1
    if total_pages > 1:
        page = st.number_input("Page", min_value=1, max_value=total_pages, value=1, step=1)
    start = (page - 1) * page_size
    visible = ordered[start:start + page_size]

    if not visible:
        ui.empty_state("Nothing here", "No cards in this view yet.")
    elif total_pages > 1:
        st.caption("Showing {}-{} of {}. Edits are kept when you change page.".format(
            start + 1, start + len(visible), len(ordered)))

    for card in visible:
        card_id = card["id"]
        status = card.get("status", STATUS_PROCESSING)

        if status == STATUS_PUBLISHED:
            render_live_card(card)
            continue

        with st.container(border=True):
            image_col, detail_col = st.columns([1, 6])

            with image_col:
                render_card_previews(card_id)

            with detail_col:
                render_card_details(card_id)

                # Selection stays outside the fragment: it changes what the Publish
                # buttons below will do, so it has to reach the whole page.
                if status == STATUS_DRAFT and card.get("offer_id"):
                    st.checkbox("Publish this listing", key="select_" + card_id)


def collect_publish_item(card):
    """Snapshot a card plus its current edits into a publishable payload."""
    card_id = card["id"]
    price = float(st.session_state.get("price_" + card_id) or card.get("price") or 9.99)
    title = trim_title(st.session_state.get("title_" + card_id) or card.get("title"))

    return {
        "card_id": card_id,
        "webhook": webhook_on(card_id, price),
        "offer_id": card["offer_id"],
        "sku": card["sku"],
        "title": title,
        "price": price,
        "best_offer_enabled": bool(st.session_state.get("offers_" + card_id, True)),
        "min_offer_price": float(
            st.session_state.get("minoffer_" + card_id) or suggested_min_offer(price)
        ),
        "description": st.session_state.get("desc_" + card_id) or card.get("description")
        or DEFAULT_DESCRIPTION,
        "listing_format": "AUCTION" if st.session_state.get("format_" + card_id) == FORMAT_AUCTION
        else "FIXED_PRICE",
        "offer_format": card.get("offer_format") or "FIXED_PRICE",
        "auction_start_price": float(st.session_state.get("start_" + card_id) or 0.99),
        "category_id": card["category_id"],
        "category_name": card.get("category_name", ""),
        "sport": card.get("sport", ""),
        "league": card.get("league", ""),
        "team": card.get("team", ""),
        "condition_estimate": card.get("condition_estimate", ""),
        "is_graded": card.get("is_graded", False),
        "image_urls": card.get("image_urls", []),
        # A year corrected in the title must reach Year Manufactured/Season too.
        "card_data": match_title_year(card.get("card_data", {}), title),
        "front_path": card.get("front_path", ""),
        "back_path": card.get("back_path", ""),
        "front_rotation": card.get("front_rotation", 0),
        "back_rotation": card.get("back_rotation", 0),
        "uploaded_rotations": list(card.get("uploaded_rotations") or [0, 0]),
    }


def learn_parallels(items):
    """Keep each published card as an example of the parallel its final title names.

    Runs before the scans are moved, while the paths still point at them. A failure
    here must never block a publish, so it is reported as nothing learned.
    """
    learned = []
    for item in items:
        try:
            label = learn_from_published(item["title"], item["card_data"], item["front_path"],
                                         item["front_rotation"], source=item["sku"])
        except Exception:
            label = ""
        if label:
            learned.append(label)
    return learned


def retire_scans(items, mode: str):
    """Clear published scans out of the watch folder so the next stack starts clean."""
    retire_mode = {SCAN_DELETE: RETIRE_DELETE, SCAN_KEEP: RETIRE_KEEP}.get(mode, RETIRE_ARCHIVE)
    paths = [p for item in items for p in (item.get("front_path"), item.get("back_path"))]
    return retire_files(paths, retire_mode)


def publish_items(items, scan_mode: str):
    """Update, publish, and report on a batch of cards. Returns True if anything shipped."""
    if not items:
        return False

    st.session_state.pop("publish_failures", None)
    notices.clear("publish")
    current = None   # the card being sent when something raises, for the error report
    try:
        # Only photos turned since they were uploaded go up again. Scans the pipeline
        # already turned upright were uploaded that way.
        rotated_items = [i for i in items
                         if [i["front_rotation"], i["back_rotation"]]
                         != list(i.get("uploaded_rotations") or [0, 0])]
        if rotated_items:
            with st.spinner("Re-uploading {} rotated photo set(s)…".format(len(rotated_items))):
                for item in rotated_items:
                    current = item
                    item["image_urls"] = reupload_rotated_images(
                        item["front_path"], item["back_path"],
                        item["front_rotation"], item["back_rotation"],
                    )
                    item["uploaded_rotations"] = [item["front_rotation"], item["back_rotation"]]
                    session.update_card(item["card_id"], image_urls=item["image_urls"],
                                        uploaded_rotations=item["uploaded_rotations"])

        with st.spinner("Updating {} listing(s)…".format(len(items))):
            for item in items:
                current = item
                # Re-check the category here: eBay's suggester has put non-sport cards in
                # sports (which demands a Sport aspect) and in categories like "Washer &
                # Dryer Parts", both of which fail at publish time.
                fixed_id, fixed_name = ensure_card_category(
                    item["card_data"], item["category_id"], item["category_name"]
                )
                if fixed_id != item["category_id"]:
                    notices.post("publish", "caption", "{}: category corrected to {} ({})".format(
                        item["title"][:40], fixed_name, fixed_id))
                    item["category_id"], item["category_name"] = fixed_id, fixed_name
                    session.update_card(item["card_id"],
                                        category_id=fixed_id, category_name=fixed_name)

                create_or_replace_inventory_item(
                    sku=item["sku"],
                    title=item["title"],
                    description=item["description"],
                    category_id=item["category_id"],
                    sport=item["sport"],
                    league=item["league"],
                    team=item["team"],
                    condition_estimate=item["condition_estimate"],
                    is_graded=item["is_graded"],
                    image_urls=item["image_urls"],
                    price_value=item["price"],
                    card_data=item["card_data"],
                    category_name=item["category_name"],
                    listing_format=item["listing_format"],
                )
                offer_terms = dict(
                    sku=item["sku"],
                    category_id=item["category_id"],
                    price_value=item["price"],
                    best_offer_enabled=item["best_offer_enabled"],
                    min_offer_price=item["min_offer_price"],
                    listing_format=item["listing_format"],
                    auction_start_price=item["auction_start_price"],
                )
                if item["listing_format"] != item["offer_format"]:
                    # eBay will not change an offer's format in place, so the draft is
                    # replaced. The inventory item (photos, specifics) is untouched.
                    delete_draft_offer(item["offer_id"])
                    created = create_draft_offer(**offer_terms)
                    if not created.get("offerId"):
                        raise RuntimeError("Could not recreate the draft for {} as {}: {}".format(
                            item["title"][:40], item["listing_format"], created))
                    item["offer_id"] = created["offerId"]
                    item["offer_format"] = item["listing_format"]
                else:
                    update_offer_full(offer_id=item["offer_id"], **offer_terms)
                session.update_card(
                    item["card_id"],
                    offer_id=item["offer_id"],
                    offer_format=item["offer_format"],
                    listing_format=item["listing_format"],
                    auction_start_price=item["auction_start_price"],
                    title=item["title"],
                    price=item["price"],
                    description=item["description"],
                    best_offer_enabled=item["best_offer_enabled"],
                    min_offer_price=item["min_offer_price"],
                )

        current = None
        offer_ids = [item["offer_id"] for item in items]
        successful_offer_ids = []
        failed_listings = []
        listing_ids = {}

        with st.spinner("Publishing {} offer(s)…".format(len(offer_ids))):
            for batch_start in range(0, len(offer_ids), 25):
                batch = offer_ids[batch_start:batch_start + 25]
                batch_result = bulk_publish_offers(batch)

                for response in batch_result.get("responses", []):
                    offer_id = response.get("offerId")
                    status_code = response.get("statusCode")
                    match = next((i for i in items if i["offer_id"] == offer_id), None)

                    if status_code in (200, 201, 204):
                        successful_offer_ids.append(offer_id)
                        listing_ids[offer_id] = response.get("listingId", "")
                    else:
                        failed_listings.append({
                            "title": match["title"] if match else "Unknown listing",
                            "offer_id": offer_id,
                            "status_code": status_code,
                            "errors": response.get("errors", []),
                        })

        published_items = [i for i in items if i["offer_id"] in successful_offer_ids]
        for item in published_items:
            # Only the card record is touched here. Writing st.session_state["select_…"]
            # would raise, because that checkbox was already drawn during this run.
            session.update_card(item["card_id"], status=STATUS_PUBLISHED)

        if failed_listings:
            # Kept in session state: while scanning, the live_sync poll redraws the page
            # within two seconds and an error written here would vanish with it.
            st.session_state["publish_failures"] = [
                {"title": f["title"], "error": "Offer {} | Status {}: {}".format(
                    f["offer_id"], f["status_code"], ebay_errors_text(f["errors"]))}
                for f in failed_listings]
            notices.post("publish", "warning", "Published {} listing(s); {} failed.".format(
                len(successful_offer_ids), len(failed_listings)))
        else:
            notices.post("publish", "success",
                         "Published all {} listing(s).".format(len(successful_offer_ids)))

        if published_items:
            learned = learn_parallels(published_items)
            if learned:
                notices.post("publish", "caption",
                             "Saved as parallel examples for future scans: {}".format(
                                 ", ".join(sorted(set(learned)))))
            moved, problems = retire_scans(published_items, scan_mode)
            if moved:
                notices.post("publish", "caption", "{} scan file(s) {} the watch folder.".format(
                    moved, "deleted from" if scan_mode == SCAN_DELETE else "moved out of"))
            if problems:
                notices.post("publish", "warning",
                             "Some scans could not be cleared: {}".format(problems))

        discord_rows = []
        for item in published_items:
            listing_url = ""
            try:
                listing_url = get_listing_url(item["offer_id"])
                discord_rows.append(
                    "$ebay view {} 200".format(listing_url) if listing_url
                    else "$ebay view URL_NOT_FOUND_FOR_OFFER_{} 200".format(item["offer_id"])
                )
            except Exception as exc:
                discord_rows.append("ERROR fetching URL for offer {}: {}".format(
                    item["offer_id"], exc))
            live_url = listing_url or webhook.listing_url(listing_ids.get(item["offer_id"]))
            session.update_card(item["card_id"], listing_url=live_url)
            if item["webhook"]:
                webhook.queue(live_url, item["price"], item["title"])

        if discord_rows:
            notices.post("publish", "rows", discord_rows,
                         label="Discord eBay view rows - copy/paste:")

        return True

    except Exception as exc:
        st.session_state["publish_failures"] = [{
            "title": current["title"] if current else "Publish",
            "error": "{} (publishing stopped here; cards after it were not sent)".format(exc),
            "detail": traceback.format_exc()}]

    return False


def ebay_errors_text(errors) -> str:
    """eBay's per-offer error list as one readable line."""
    parts = []
    for error in errors or []:
        params = ", ".join("{}={}".format(p.get("name"), p.get("value"))
                           for p in error.get("parameters") or [] if p.get("value"))
        parts.append("{}: {}{}".format(error.get("errorId", "?"),
                                       error.get("longMessage") or error.get("message", ""),
                                       " ({})".format(params) if params else ""))
    return "; ".join(parts) or "no details from eBay"


def show_publish_failures() -> None:
    failures = st.session_state.get("publish_failures")
    if not failures:
        return
    for failure in failures:
        st.error("**{}** - {}".format(failure["title"], failure["error"]))
        if failure.get("detail"):
            with st.expander("Error details"):
                st.code(failure["detail"])
    if st.button("Dismiss publish errors", key="dismiss_publish_failures"):
        del st.session_state["publish_failures"]
        st.rerun()


ready_to_publish = [
    card for card in cards
    if card.get("status") == STATUS_DRAFT and card.get("offer_id")
]
selected_cards = [
    card for card in ready_to_publish
    if st.session_state.get("select_" + card["id"], False)
]

auto_published = [c for c in cards
                  if c.get("auto_published") and c.get("status") == STATUS_PUBLISHED]
if auto_published:
    with st.expander("Discord rows for {} auto-published card(s) (${:,.2f})".format(
            len(auto_published), sum(float(c.get("price") or 0) for c in auto_published))):
        st.code("\n".join("$ebay view {} 200".format(c["listing_url"])
                          for c in auto_published if c.get("listing_url")))

if ready_to_publish:
  with st.container(border=True):
    st.markdown("**Publish drafts**")

    scan_mode = st.session_state.get("scan_mode", SCAN_ARCHIVE)
    ready_ids = [c["id"] for c in ready_to_publish]
    publish_cols = st.columns(4)
    publish_cols[2].button("Select all ({})".format(len(ready_ids)),
                           on_click=select_for_publish, args=(ready_ids, True),
                           use_container_width=True, disabled=not ready_ids)
    publish_cols[3].button("Clear", on_click=select_for_publish,
                           args=(ready_ids, False), use_container_width=True,
                           disabled=not selected_cards)

    if publish_cols[0].button(
        "Publish selected ({})".format(len(selected_cards)),
        type="primary", disabled=not selected_cards, use_container_width=True,
    ):
        publish_items([collect_publish_item(c) for c in selected_cards], scan_mode)

    # Flagged prices, possible hits (serial, auto, graded...), title warnings and cards
    # over the review line are held back from the bulk path: the point of each is that
    # a human has to look at that card before it sells.
    def must_look(card):
        # A sure-cheap card with fuzzy comps, still set to auction, needs no exact price.
        clearing = (st.session_state.get("format_" + card["id"]) == FORMAT_AUCTION
                    and cheap_clear_out(card.get("price_data"), card.get("price")))
        return bool((card.get("needs_review") and not clearing) or card.get("value_signals")
                    or card.get("title_warnings")
                    or float(card.get("price") or 0) >= settings.AUTO_PUBLISH_MAX)

    confident = [c for c in ready_to_publish if not must_look(c)]
    flagged = [c for c in ready_to_publish if must_look(c)]

    if publish_cols[1].button(
        "Publish all safe ({})".format(len(confident)),
        use_container_width=True, disabled=not confident,
        help="Publishes every draft that needs no checking, ticked or not, with your edits.",
    ):
        publish_items([collect_publish_item(c) for c in confident], scan_mode)

    if flagged:
        st.caption(ui.md(
            "{} draft(s) need your eyes first (possible hit, price or title check, or "
            "${:,.0f}+), so Publish ALL skips them. Tick each one once you've checked it, "
            "then Publish selected.".format(len(flagged), settings.AUTO_PUBLISH_MAX)))

notices.show("publish")
show_publish_failures()


# ------------------------------------------------------------- webhook results

webhooks_waiting = webhook.pending()
if not webhooks_waiting:
    webhook_failures = webhook.take_failures()
    if webhook_failures:
        st.toast(ui.md("Webhook failed for {}: {}. {} still live on eBay. Send again from the "
                       "Webhooks page.".format(
                           webhook_failures[0]["title"][:50] if len(webhook_failures) == 1
                           else "{} listings".format(len(webhook_failures)),
                           webhook_failures[0]["detail"],
                           "It is" if len(webhook_failures) == 1 else "They are")), icon="⚠️")


@st.fragment(run_every=1 if webhooks_waiting else refresh_seconds)
def webhook_sync():
    """Redraws the page once background sends finish, which is when problems are shown."""
    if not webhook.pending() and (webhooks_waiting or webhook.has_failures()):
        st.rerun(scope="app")


webhook_sync()


# ------------------------------------------------------------------- CollX pile

collx_pile = [card for card in cards if card.get("status") == STATUS_COLLX]

if collx_pile or st.session_state.get("last_cdp_export"):
    st.subheader("CollX pile (Card Dealer Pro)")

    if read_template() is None:
        st.caption("No Card Dealer Pro template saved, so the export uses CardFlow's own "
                   "columns and CDP may ask you to match them up. Save CDP's template (Inventory "
                   "-> Import -> Import from CSV -> Get Template) as `{}` to export in its exact "
                   "format.".format(settings.CDP_TEMPLATE_PATH))

    export_cols = st.columns([2, 5])
    if export_cols[0].button("Export {} card(s) for Card Dealer Pro".format(len(collx_pile)),
                             type="primary", disabled=not collx_pile,
                             use_container_width=True):
        items = [collect_collx_item(card) for card in collx_pile]
        try:
            result = write_export(items)
        except Exception as exc:
            notices.post("collx", "error", "Export failed: {}".format(exc))
        else:
            for item in items:
                session.update_card(item["id"], title=item["title"], price=item["price"])
            session.mark_exported([item["id"] for item in items], result["path"])
            st.session_state["last_cdp_export"] = result["path"]
            scan_mode = st.session_state.get("scan_mode", SCAN_ARCHIVE)
            moved, problems = retire_scans(items, scan_mode)
            notices.post("collx", "success", "Wrote {} card(s) to {}.".format(
                result["rows"], result["path"]))
            if result["unmatched_columns"]:
                notices.post("collx", "caption", "Left blank (CardFlow has nothing for them): "
                             + ", ".join(result["unmatched_columns"]))
            if moved:
                notices.post("collx", "caption", "{} scan file(s) {} the watch folder.".format(
                    moved, "deleted from" if scan_mode == SCAN_DELETE else "moved out of"))
            if problems:
                notices.post("collx", "warning", "Some scans could not be cleared: " + problems)
            st.rerun()

    export_cols[1].caption(
        "Then in Card Dealer Pro: Inventory -> Import -> Import from CSV, upload the file, "
        "and send the cards to CollX from there. Exported scans are {}, as with publishing."
        .format({SCAN_KEEP: "left in the folder", SCAN_DELETE: "deleted"}.get(
            st.session_state.get("scan_mode", SCAN_ARCHIVE), "moved to the 'published' subfolder")))

    last_export = st.session_state.get("last_cdp_export")
    if last_export and Path(last_export).exists():
        st.download_button("Download {}".format(Path(last_export).name),
                           Path(last_export).read_bytes(), file_name=Path(last_export).name,
                           mime="text/csv", key="download_cdp_export")

notices.show("collx")


# ---------------------------------------------------------------- activity log

if session.messages:
    with st.expander("Activity log"):
        st.code("\n".join(list(session.messages)[:40]))
