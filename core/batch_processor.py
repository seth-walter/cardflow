import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from config import settings
from core.image_pairing import uploaded_file_to_data_url
from core.listing_builder import build_comp_query, build_description, is_tcg_card
from services.card_aspects import is_non_sport_card
from core.scanned_image import ScannedImage
from services.ebay_auction import cheap_clear_out, choose_listing_format
from services.ebay_inventory import create_or_replace_inventory_item
from services.ebay_offers import create_draft_offer, suggested_min_offer
from services.ebay_taxonomy import get_category_suggestions
from services.image_service import upload_card_images
from services.orientation import detect_rotation
from services.openai_service import build_seo_title, generate_card_data, title_warnings
from services.onepiece_lookup import enrich_one_piece_card_data
from services.pokemon_lookup import enrich_pokemon_card_data
from services.parallel_catalog import apply_catalog
from services.serial_check import recheck_serial
from services.sports_lookup import enrich_sports_card_data
from services.pricing_service import get_price_estimate
from services.value_signals import value_signals
from utils.file_utils import clean_value
from utils.json_utils import try_parse_json

# Verified against eBay's taxonomy API (get_category_suggestions).
TCG_CATEGORY = ("183454", "CCG Individual Cards")
NON_SPORT_CATEGORY = ("183050", "Trading Card Singles")   # Collectibles > Non-Sport
SPORTS_CATEGORY = ("261328", "Trading Card Singles")      # Sports Mem > Sports Cards

# Where an identified card is headed: an eBay draft, or the CollX pile (Card Dealer Pro).
ROUTE_EBAY = "ebay"
ROUTE_COLLX = "collx"


def preferred_category(card_data):
    """The trading-card category this card belongs in, decided from the card itself."""
    if is_tcg_card(card_data):
        return TCG_CATEGORY
    if is_non_sport_card(card_data):
        return NON_SPORT_CATEGORY
    return SPORTS_CATEGORY


# Kept as the old name so any caller expecting a fallback still works.
fallback_category = preferred_category


def resolve_category(card_data, suggestions=None):
    """Pick the listing category, trusting eBay's suggestion only when it agrees.

    eBay's category suggester is keyword-driven and unreliable for card queries: it has
    answered "Other Disney Pins & Patches" and even "Washer & Dryer Parts" for Topps
    Disney cards, and routinely offers the sports category for non-sport cards, which
    then fails to publish because it demands a Sport aspect. The card's own type decides
    the category; a suggestion is honoured only when it matches that decision.
    """
    preferred_id, preferred_name = preferred_category(card_data)

    for suggestion in suggestions or []:
        category = suggestion.get("category", {}) or {}
        if category.get("categoryId") == preferred_id:
            return preferred_id, category.get("categoryName") or preferred_name

    return preferred_id, preferred_name


def ensure_card_category(card_data, category_id, category_name):
    """Publish-time guard for cards whose category was chosen before validation existed."""
    preferred_id, preferred_name = preferred_category(card_data)

    if category_id == preferred_id:
        return category_id, category_name or preferred_name

    return preferred_id, preferred_name


def _vision_data_url(image, rotation: int = 0) -> str:
    """Scanned images provide a downscaled URL; Streamlit uploads fall back to raw bytes."""
    if hasattr(image, "vision_data_url"):
        return image.vision_data_url(rotation)
    return uploaded_file_to_data_url(image)


def detect_orientation(front_file, back_file=None) -> Dict[str, Any]:
    """Turn each scanned side upright before anything reads or uploads it.

    PaperStream's own auto-rotation reads text, so text-heavy backs come out right and
    art-heavy fronts (horizontal F1 cards especially) come out sideways or upside down.
    Both sides are checked at once. Streamlit uploads and AUTO_ORIENT=0 are left as they
    came, with no confidence recorded.
    """
    sides = [("front", front_file), ("back", back_file)]
    sides = [(name, f) for name, f in sides if f is not None and hasattr(f, "_oriented")]
    found = {"front_rotation": 0, "back_rotation": 0, "orientation": {}}
    if not settings.AUTO_ORIENT or not sides:
        return found
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(lambda side: detect_rotation(side[1]), sides))
    for (name, _), (degrees, confidence) in zip(sides, answers):
        found[name + "_rotation"] = degrees
        found["orientation"][name] = confidence
    return found


def reupload_rotated_images(front_path, back_path, front_rotation: int, back_rotation: int):
    """Re-upload a card's scans turned by the rotations chosen in the UI.

    Always starts from the original scan, so applying it twice is harmless.
    """
    front = ScannedImage(front_path)
    back = ScannedImage(back_path) if back_path else None

    return upload_card_images(
        front, back, front_rotation=front_rotation, back_rotation=back_rotation
    )


def process_scanned_card(front_file, back_file=None) -> Dict[str, Any]:
    """Identify one card, price it, and create its eBay draft offer.

    Cards under COLLX_UNDER stop before the draft and come back routed to CollX.

    Runs on a background worker thread, so it must never touch Streamlit state.
    `back_file` is optional to support single-sided scans.
    """
    turns = detect_orientation(front_file, back_file)
    front_rotation, back_rotation = turns["front_rotation"], turns["back_rotation"]

    front_data_url = _vision_data_url(front_file, front_rotation)
    back_data_url = _vision_data_url(back_file, back_rotation) if back_file else ""

    # Enlarged close-ups of the front: serials and card codes are too small to read at
    # whole-card scale. Uploads without a scan on disk go without them.
    front_tiles = (front_file.vision_tiles(front_rotation)
                   if hasattr(front_file, "vision_tiles") else None)

    raw_card_json = generate_card_data(front_data_url, back_data_url, front_tiles=front_tiles)
    card_data = try_parse_json(raw_card_json)

    if not card_data:
        raise ValueError("Could not parse card JSON for {}".format(getattr(front_file, "name", "scan")))

    # Validate and enrich card data before title/pricing/category creation.
    # Pokemon uses PokemonTCG lookup when confident; sports uses eBay active-listing
    # consensus only when multiple matching listings agree.
    card_data = enrich_pokemon_card_data(card_data)
    card_data = enrich_one_piece_card_data(card_data, front_data_url)
    card_data = enrich_sports_card_data(card_data)
    # The serial's print run against the product checklist: fills a parallel only one
    # parallel could be, and flags names the run contradicts.
    card_data = apply_catalog(card_data)
    # Doubtful serials (missing on a numbered parallel, or off the checklist) get a
    # second, zoomed-in read. Most cards skip this.
    card_data = recheck_serial(card_data, front_file, back_file)

    # Title first: it names the parallel, the print run and the grade, which is what a
    # sold-comp search has to match. Pricing off a looser query prices the wrong card.
    title = build_seo_title(card_data, {})
    card_data["comp_query_override"] = title

    price_data = get_price_estimate(card_data)
    suggested_price = float(price_data["estimated_price"])

    description = build_description(card_data, price_data)

    category_suggestions = get_category_suggestions(build_comp_query(card_data))

    category_id, category_name = resolve_category(card_data, category_suggestions)

    sku = "card-{}".format(uuid.uuid4().hex[:12])

    # Uploaded the way detect_orientation turned them. The UI's rotate buttons still
    # correct a wrong call; the card is then re-uploaded from the original scan.
    image_urls = upload_card_images(front_file, back_file, front_rotation=front_rotation,
                                    back_rotation=back_rotation)

    result = {
        "sku": sku,
        "offer_id": "",
        "route": ROUTE_EBAY,
        "title": title,
        "description": description,
        "price": suggested_price,
        "price_source": price_data.get("source", "unknown"),
        "price_basis": price_data.get("basis", "ask"),
        "price_confidence": price_data.get("confidence", "low"),
        "needs_review": bool(price_data.get("needs_review", False)),
        "review_reasons": price_data.get("review_reasons", []),
        "title_warnings": title_warnings(card_data),
        "value_signals": value_signals(card_data, title),
        "price_detail": price_data.get("detail", ""),
        "category_id": category_id,
        "category_name": category_name,
        "card_name": clean_value(card_data.get("name"), "Unknown"),
        "set": clean_value(card_data.get("set"), ""),
        "year": clean_value(card_data.get("year"), ""),
        "sport": clean_value(card_data.get("sport"), ""),
        "league": clean_value(card_data.get("league"), ""),
        "team": clean_value(card_data.get("team"), ""),
        "condition_estimate": clean_value(card_data.get("condition_estimate"), ""),
        "is_graded": bool(card_data.get("is_graded", False)),
        "card_data": card_data,
        "price_data": price_data,
        "image_urls": image_urls,
        "front_rotation": front_rotation,
        "back_rotation": back_rotation,
        # What the hosted photos already carry, so publishing doesn't upload them again.
        "uploaded_rotations": [front_rotation, back_rotation],
        "orientation": turns["orientation"],
    }

    if goes_to_collx(result):
        # No eBay inventory item or draft: the card waits in the CollX pile. Photos are
        # still uploaded above, because the Card Dealer Pro export carries their URLs.
        result["route"] = ROUTE_COLLX
        return result

    result.update(create_ebay_draft(result))
    return result


def goes_to_collx(card: Dict[str, Any]) -> bool:
    """Cheap, confidently priced cards go to CollX instead of eBay.

    A flagged price stays on eBay: the flag means nobody has checked that number, and a
    misidentified card can price far under what it is worth.
    """
    threshold = settings.COLLX_UNDER
    if threshold <= 0 or card.get("needs_review"):
        return False
    return float(card.get("price") or 0) < threshold


def create_ebay_draft(card: Dict[str, Any]) -> Dict[str, Any]:
    """Create the eBay inventory item and draft offer for an identified card.

    Used by the scan pipeline, and later for a card moved out of the CollX pile.
    Returns the fields to merge into the card.
    """
    card_data = card.get("card_data") or {}
    price_data = card.get("price_data") or {}
    price = float(card["price"])
    # The format decides the parcel as well as the offer: an auction may be bid past
    # the envelope limit, so a $15+ auction goes up boxed (see ships_boxed).
    listing_plan = choose_listing_format(price_data, price,
                                         signals=card.get("value_signals") or [])

    create_or_replace_inventory_item(
        sku=card["sku"],
        title=card["title"],
        description=card["description"],
        category_id=card["category_id"],
        sport=clean_value(card_data.get("sport")),
        league=clean_value(card_data.get("league")),
        team=clean_value(card_data.get("team")),
        condition_estimate=clean_value(card_data.get("condition_estimate")),
        is_graded=bool(card_data.get("is_graded", False)),
        image_urls=card.get("image_urls") or [],
        price_value=price,
        card_data=card_data,
        category_name=card.get("category_name", ""),
        listing_format=listing_plan["format"],
    )

    best_offer_enabled = listing_plan["format"] != "AUCTION"
    min_offer_price = suggested_min_offer(price)

    offer_result = create_draft_offer(
        sku=card["sku"],
        category_id=card["category_id"],
        price_value=price,
        best_offer_enabled=best_offer_enabled,
        min_offer_price=min_offer_price,
        listing_format=listing_plan["format"],
        auction_start_price=listing_plan.get("start_price"),
        auction_duration=listing_plan.get("duration", ""),
    )

    return {
        "route": ROUTE_EBAY,
        "offer_id": offer_result.get("offerId"),
        "best_offer_enabled": best_offer_enabled,
        "min_offer_price": min_offer_price,
        "listing_format": listing_plan["format"],
        "offer_format": listing_plan["format"],     # what the eBay draft was created as
        "auction_start_price": listing_plan.get("start_price"),
        "auction_reason": listing_plan.get("reason", ""),
    }


def auto_publish_holds(card: Dict[str, Any]) -> List[str]:
    """Why this card must wait for a human instead of going live by itself. Empty = go.

    Auto-publish is only for cards where every check agrees: a price from real sold
    comps that nothing flagged, a title with no warnings, no sign of a premium version,
    and a price low enough that a mistake is small. Anything else is a draft for review.
    """
    holds: List[str] = []
    if card.get("route") != ROUTE_EBAY or not card.get("offer_id"):
        return ["no eBay draft"]
    # A sure-cheap card going up as an auction doesn't need an exact price: the bidding
    # sets it. Any other card needs sold comps nothing flagged.
    clearing = (card.get("listing_format") == "AUCTION"
                and cheap_clear_out(card.get("price_data"), card.get("price")))
    if not clearing:
        if card.get("price_basis") != "sold":
            holds.append("priced from asking prices, not sold comps")
        if card.get("needs_review") or card.get("price_confidence") != "high":
            holds.append("price needs review")
    if card.get("title_warnings"):
        holds.append("title warning")
    unsure = [side for side, confidence in (card.get("orientation") or {}).items()
              if confidence != "high"]
    if unsure:
        holds.append("check the {} photo is upright".format(" and ".join(unsure)))
    holds += card.get("value_signals") or []
    try:
        price = float(card.get("price") or 0)
    except (TypeError, ValueError):
        price = 0.0
    if price <= 0:
        holds.append("no price")
    elif price >= settings.AUTO_PUBLISH_MAX:
        holds.append("${:,.2f} is at or over your ${:,.0f} review line".format(
            price, settings.AUTO_PUBLISH_MAX))
    return holds


# Backwards-compatible alias for the old upload-driven flow.
def process_single_card(front_file, back_file: Optional[Any] = None) -> Dict[str, Any]:
    return process_scanned_card(front_file, back_file)
