import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# openai | gemini. Picks the default models below; a model set explicitly in .env wins.
# Gemini usage is paid from the Google AI Pro plan's monthly Cloud credit.
VISION_PROVIDER = (os.getenv("VISION_PROVIDER") or "gemini").strip().lower()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
# Optional key from a Google project with billing off. Used only once the paid key runs
# out of credit (402): rate-limited, and Google may train on free-tier requests.
GEMINI_FREE_API_KEY = os.getenv("GEMINI_FREE_API_KEY", "")
# The free tier may not offer GEMINI_MODEL; blank means the same model.
GEMINI_FREE_MODEL = os.getenv("GEMINI_FREE_MODEL", "")

# Card identification. The small model missed parallels, print runs and promo stamps on
# most cards (measured with tools/eval_titles.py against hand-corrected live titles).
# gpt-5.4-mini scored as well as gpt-5.5 on the eval set at a fraction of the cost.
VISION_MODEL = os.getenv("VISION_MODEL", GEMINI_MODEL if VISION_PROVIDER == "gemini"
                         else "gpt-5.4-mini")
# none | low | medium | high. Applies to the serial check too. Low is the cost choice:
# medium beat it only slightly on paired eval runs (token F1 0.906/0.902 vs 0.893/0.875
# on the Topps cards) for several times the reasoning tokens. "none" was never
# measured and reading foil serials needs some reasoning.
VISION_REASONING = os.getenv("VISION_REASONING", "low").strip().lower()
# Reads the digits of a located serial stamp (services/serial_check.py). One small call,
# only on cards whose serial is doubtful. gpt-5.5 was the only model to read a sideways
# 112/399 exactly; mini and gpt-5.4 read 11/399.
SERIAL_READ_MODEL = os.getenv("SERIAL_READ_MODEL", GEMINI_MODEL if VISION_PROVIDER == "gemini"
                              else "gpt-5.5")
# Which sports cards get the zoomed serial check: "all" (every card with no serial
# read: up to two extra calls per card) or "doubtful" (only cards with warnings or a
# parallel but no serial). "all" scored no better on the eval set (13 vs 14 exact).
SERIAL_CHECK = os.getenv("SERIAL_CHECK", "doubtful").strip().lower()

EBAY_CLIENT_ID = os.getenv("EBAY_CLIENT_ID", "")
EBAY_CLIENT_SECRET = os.getenv("EBAY_CLIENT_SECRET", "")
EBAY_USER_TOKEN = os.getenv("EBAY_USER_TOKEN", "")
EBAY_REFRESH_TOKEN = os.getenv("EBAY_REFRESH_TOKEN", "")
# What the refresh token was granted. A refresh asking for anything more fails outright
# (invalid_scope), so tools/ebay_consent.py rewrites this when it grants new scopes.
EBAY_SCOPES = (os.getenv("EBAY_SCOPES") or " ".join(
    "https://api.ebay.com/oauth/api_scope" + suffix
    for suffix in ("", "/sell.inventory", "/sell.inventory.readonly", "/sell.account.readonly")
)).split()

EBAY_MARKETPLACE_ID = os.getenv("EBAY_MARKETPLACE_ID", "EBAY_US")
EBAY_MERCHANT_LOCATION_KEY = os.getenv("EBAY_MERCHANT_LOCATION_KEY", "home_us")
EBAY_PAYMENT_POLICY_ID = os.getenv("EBAY_PAYMENT_POLICY_ID", "")
EBAY_RETURN_POLICY_ID = os.getenv("EBAY_RETURN_POLICY_ID", "")
EBAY_FULFILLMENT_POLICY_ID_UNDER_20 = os.getenv("EBAY_FULFILLMENT_POLICY_ID_UNDER_20", "")
EBAY_FULFILLMENT_POLICY_ID_OVER_20 = os.getenv("EBAY_FULFILLMENT_POLICY_ID_OVER_20", "")

CLOUDINARY_CLOUD_NAME = os.getenv("CLOUDINARY_CLOUD_NAME", "")
CLOUDINARY_UPLOAD_PRESET = os.getenv("CLOUDINARY_UPLOAD_PRESET", "")

# Live scanning (fi-7160 -> PaperStream Capture -> watched folder)
SCAN_INBOX_DIR = os.getenv("SCAN_INBOX_DIR", r"D:\Scans\CardScans")
MAX_CARDS_PER_SESSION = int(os.getenv("MAX_CARDS_PER_SESSION", "150"))
SCAN_WORKERS = int(os.getenv("SCAN_WORKERS", "3"))
SCAN_POLL_SECONDS = float(os.getenv("SCAN_POLL_SECONDS", "1.0"))
# The card list survives restarts here. "Clear all cards" in the sidebar empties it.
SESSION_STATE_PATH = os.getenv("SESSION_STATE_PATH", str(Path(__file__).resolve().parents[1]
                                                          / "data" / "session_cards.json"))

# --- pricing -----------------------------------------------------------------
# Paid sold-comp provider (PriceCharting / SportsCardsPro share one token).
PRICECHARTING_TOKEN = os.getenv("PRICECHARTING_TOKEN", "")

# Active listings are asking prices and run high. Set this from your own realised
# sales (tools/calibrate_prices.py) once you have the data; 1.0 means "no correction".
ASK_TO_SOLD_FACTOR = float(os.getenv("ASK_TO_SOLD_FACTOR", "1.0"))

# A card is flagged NEEDS PRICE REVIEW below this many comps, or above this spread.
MIN_COMPS_FOR_CONFIDENCE = int(os.getenv("MIN_COMPS_FOR_CONFIDENCE", "3"))
MAX_SPREAD_RATIO = float(os.getenv("MAX_SPREAD_RATIO", "2.5"))

# SoldComps (sold-comps.com), the backup to CompsAPI below: real eBay completed sales via a third-party API.
SOLDCOMPS_API_KEY = os.getenv("SOLDCOMPS_API_KEY", "")
SOLDCOMPS_DAYS = int(os.getenv("SOLDCOMPS_DAYS", "90"))
SOLDCOMPS_CACHE_DAYS = int(os.getenv("SOLDCOMPS_CACHE_DAYS", "7"))
SOLDCOMPS_MIN_COMPS = int(os.getenv("SOLDCOMPS_MIN_COMPS", "2"))
# Extra pages are fetched only when a card comes back with few comps. Each page costs
# one request from the monthly quota, so this stays at 1 unless you raise it.
SOLDCOMPS_MAX_PAGES = int(os.getenv("SOLDCOMPS_MAX_PAGES", "1"))
SOLDCOMPS_ENOUGH_COMPS = int(os.getenv("SOLDCOMPS_ENOUGH_COMPS", "8"))
# eBay pads a thin search with "results matching fewer words", so a query for a True
# Gold /50 comes back full of base cards. Items must share this fraction of the query's
# words to count as a comp. Measured on real listings: 0.8 separates parallels cleanly.
SOLDCOMPS_MIN_RELEVANCE = float(os.getenv("SOLDCOMPS_MIN_RELEVANCE", "0.8"))

# Best Offer floor: offers below this share of the asking price are auto-declined.
# 0.20 lets almost anything through, which is the point - a low offer is still a sale.
MIN_OFFER_RATIO = float(os.getenv("MIN_OFFER_RATIO", "0.20"))
# eBay will not accept a floor under a dollar.
MIN_OFFER_ABSOLUTE = float(os.getenv("MIN_OFFER_ABSOLUTE", "0.99"))

# Accepted offers only count when the amount really paid is known (see
# SOLDCOMPS_REAL_OFFERS_FROM). "include" counts them alongside Buy It Now
# sales, "exclude" ignores them, "prefer" uses them alone when there are enough.
SOLDCOMPS_OFFER_MODE = os.getenv("SOLDCOMPS_OFFER_MODE", "include").strip().lower()

# Look up what accepted offers really paid on cards asking this much or more. Costs a
# second search when there are any. 0 turns it off, and offers are then ignored.
SOLDCOMPS_REAL_OFFERS_FROM = float(os.getenv("SOLDCOMPS_REAL_OFFERS_FROM", "40"))

# compsapi.com: real eBay completed sales, the main sold-price source. SoldComps is the
# backup. The SOLDCOMPS_* filter settings above (days, cache, relevance) apply to both.
COMPSAPI_KEY = os.getenv("COMPSAPI_KEY", "")

# Paid searches are for new cards. Listings already on eBay are repriced from saved
# searches up to this many days old, then free asking prices, unless you choose to pay.
SAVED_SALES_MAX_AGE_DAYS = int(os.getenv("SAVED_SALES_MAX_AGE_DAYS", "30"))

# A scanned card skips the paid sold search when at least this many live copies match it
# exactly and three quarters of them ask under this price. 0 always does the sold search.
CHEAP_ASKS_UNDER = float(os.getenv("CHEAP_ASKS_UNDER", "15"))
CHEAP_ASKS_MIN = int(os.getenv("CHEAP_ASKS_MIN", "3"))

# --- price safety checks ------------------------------------------------------
# A sold price is held for review when live listings of the exact same search ask this
# many times more (after ASK_TO_SOLD_FACTOR) - the sold comps may be for another
# version of the card. 0 turns the check off.
CROSSCHECK_ASK_RATIO = float(os.getenv("CROSSCHECK_ASK_RATIO", "3"))
# ...and only when the gap is at least this many dollars, so $1 vs $3 cards don't trip it.
CROSSCHECK_MIN_GAP = float(os.getenv("CROSSCHECK_MIN_GAP", "10"))

# --- photo orientation ---------------------------------------------------------
# Each scanned side is shown to the vision model turned all four ways and the upright
# one is used for identification and the listing photos (about 0.1 cent a side).
# A side it is not sure about holds the card from auto-publishing. 0 = upload as scanned.
AUTO_ORIENT = os.getenv("AUTO_ORIENT", "1").strip().lower() in ("1", "true", "yes", "on")

# --- auto-publish ---------------------------------------------------------------
# On: a scanned card goes live on eBay the moment it is identified, with no click, but
# ONLY when its price comes from real sold comps, nothing about its identity or price
# is flagged, it shows no sign of a premium version (serial number, auto, patch, graded,
# 1/1, SSP...), and it is priced under AUTO_PUBLISH_MAX. Everything else waits as a
# draft for you. The sidebar toggle can switch it off for a session.
AUTO_PUBLISH = os.getenv("AUTO_PUBLISH", "1").strip().lower() in ("1", "true", "yes", "on")
AUTO_PUBLISH_MAX = float(os.getenv("AUTO_PUBLISH_MAX", "100"))

# --- auctions ----------------------------------------------------------------
# New drafts priced under this go up as auctions instead of Buy It Now. 0 turns it off.
AUCTION_UNDER = float(os.getenv("AUCTION_UNDER", "50"))
AUCTION_DURATION = os.getenv("AUCTION_DURATION", "DAYS_7")
# The lowest opening bid you will accept, whatever the comps say. Set it to what a
# card costs you to list, sell and ship so no auction can lose money.
AUCTION_MIN_START = float(os.getenv("AUCTION_MIN_START", "0.99"))
# Every auction opens here by default (new drafts, Repricer and Promote suggestions),
# instead of a share of the comps. A low opener draws bidders and lets the market set
# the price. 0 goes back to opening from the comps (25-90% of market value).
AUCTION_DEFAULT_START = float(os.getenv("AUCTION_DEFAULT_START", "1.99"))
# Auctions for cards worth at least this get the boxed (OVER_20) shipping policy from
# the start. eBay will not let shipping be raised once an auction has a bid, so a card
# that might be bid past $20 - where eBay Standard Envelope stops - has to list boxed.
# Buy It Now keeps the plain $20 line: it cannot sell above its price.
AUCTION_BOXED_FROM = float(os.getenv("AUCTION_BOXED_FROM", "15"))
# Sales above this need tracked, boxed shipping (eBay Standard Envelope's item limit).
ENVELOPE_MAX_SALE = float(os.getenv("ENVELOPE_MAX_SALE", "20"))

# Relisting auctions that ended unsold or unpaid (Ended Auctions page).
RELIST_PRICE_CUT_PCT = float(os.getenv("RELIST_PRICE_CUT_PCT", "20"))
RELIST_LOOKBACK_DAYS = int(os.getenv("RELIST_LOOKBACK_DAYS", "30"))
# eBay cancels an unpaid order after 4 days; until then the buyer can still pay.
UNPAID_AFTER_DAYS = int(os.getenv("UNPAID_AFTER_DAYS", "4"))
RELIST_HISTORY_PATH = os.getenv("RELIST_HISTORY_PATH", str(
    Path(__file__).resolve().parents[1] / "data" / "relist_history.json"))

# Repricer: a listing that has sat this long at its price without selling is "sitting".
# The market has already answered - comps that say raise it are wrong for this card -
# so a sitting listing is never raised, only cut by STALE_CUT_PCT (or more if comps
# say lower). Past STALE_AUCTION_AFTER_DAYS it is also suggested for an auction.
STALE_AFTER_DAYS = int(os.getenv("STALE_AFTER_DAYS", "21"))
STALE_CUT_PCT = float(os.getenv("STALE_CUT_PCT", "15"))
STALE_AUCTION_AFTER_DAYS = int(os.getenv("STALE_AUCTION_AFTER_DAYS", "45"))

# eBay's trading-card final value fee, used to show what an opening bid nets.
EBAY_FEE_RATE = float(os.getenv("EBAY_FEE_RATE", "0.1325"))
EBAY_FEE_FIXED = float(os.getenv("EBAY_FEE_FIXED", "0.40"))

# --- CollX via Card Dealer Pro --------------------------------------------------
# Cards priced under this skip eBay: no draft is created, and they wait in the CollX
# pile for a CSV export that Card Dealer Pro imports and sends to CollX. 0 turns it off.
# Cards flagged NEEDS PRICE REVIEW always stay on eBay, so a misread $80 card cannot
# slip into the cheap pile on a bad price.
COLLX_UNDER = float(os.getenv("COLLX_UNDER", "0"))
# Where the exports are written. A copy of CDP's own template here (Inventory -> Import
# -> Import from CSV -> Get Template) makes the export use its exact columns.
COLLX_EXPORT_DIR = os.getenv("COLLX_EXPORT_DIR", str(Path(__file__).resolve().parents[1]
                                                      / "data" / "collx_exports"))
CDP_TEMPLATE_PATH = os.getenv("CDP_TEMPLATE_PATH", str(Path(__file__).resolve().parents[1]
                                                        / "config" / "cdp_template.csv"))

# --- webhook --------------------------------------------------------------------
# Listings at WEBHOOK_MIN_PRICE or more are POSTed as {"url", "price"} to WEBHOOK_URL when
# they go live, and can be sent by hand on the Webhooks page (which edits both of these).
# A blank URL turns webhooks off.
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "http://127.0.0.1:3000/enqueue").strip()
WEBHOOK_MIN_PRICE = float(os.getenv("WEBHOOK_MIN_PRICE") or "20")
# What was sent, so no listing is sent twice.
WEBHOOK_LOG_PATH = os.getenv("WEBHOOK_LOG_PATH", str(Path(__file__).resolve().parents[1]
                                                      / "data" / "webhook_log.json"))

# --- optional lookups ----------------------------------------------------------
# pokemontcg.io works without a key, at a lower rate limit.
POKEMONTCG_API_KEY = os.getenv("POKEMONTCG_API_KEY", "")


def missing_required() -> list:
    """The .env values CardFlow cannot run without, for the setup message on launch."""
    gemini = VISION_MODEL.startswith("gemini")
    required = {
        "GEMINI_API_KEY" if gemini else "OPENAI_API_KEY": GEMINI_API_KEY if gemini else OPENAI_API_KEY,
        "EBAY_CLIENT_ID": EBAY_CLIENT_ID,
        "EBAY_CLIENT_SECRET": EBAY_CLIENT_SECRET,
        "EBAY_REFRESH_TOKEN": EBAY_REFRESH_TOKEN,
        "EBAY_PAYMENT_POLICY_ID": EBAY_PAYMENT_POLICY_ID,
        "EBAY_RETURN_POLICY_ID": EBAY_RETURN_POLICY_ID,
        "EBAY_FULFILLMENT_POLICY_ID_UNDER_20": EBAY_FULFILLMENT_POLICY_ID_UNDER_20,
        "EBAY_FULFILLMENT_POLICY_ID_OVER_20": EBAY_FULFILLMENT_POLICY_ID_OVER_20,
        "CLOUDINARY_CLOUD_NAME": CLOUDINARY_CLOUD_NAME,
        "CLOUDINARY_UPLOAD_PRESET": CLOUDINARY_UPLOAD_PRESET,
    }
    return [key for key, value in required.items() if not value]


# --- daily markdowns (Markdowns page, tools/build_markdowns.py) ------------------
# A fixed-price listing unsold this many days at its current price is offered a cut.
MARKDOWN_STALE_DAYS = int(os.getenv("MARKDOWN_STALE_DAYS", "14"))
# The most one markdown takes off a listing. With the cooldown below, that is at most
# this much per week.
MARKDOWN_MAX_CUT_PCT = float(os.getenv("MARKDOWN_MAX_CUT_PCT", "10"))
# Never cut below this share of the card's sold-comp value (or of the current price
# when there is no sold-comp value). $0.99 is the hard minimum either way.
MARKDOWN_FLOOR_RATIO = float(os.getenv("MARKDOWN_FLOOR_RATIO", "0.80"))
# A listing repriced more recently than this is left alone.
MARKDOWN_COOLDOWN_DAYS = float(os.getenv("MARKDOWN_COOLDOWN_DAYS", "7"))
# Listings priced at or above this are listed but left unticked.
MARKDOWN_REVIEW_FROM = float(os.getenv("MARKDOWN_REVIEW_FROM", "100"))
# Cached sold-comps.com results this old still count as a sold-comp value for the floor.
# The daily plan never spends the monthly request quota; it only reads the cache.
MARKDOWN_COMP_MAX_AGE_DAYS = int(os.getenv("MARKDOWN_COMP_MAX_AGE_DAYS", "60"))
