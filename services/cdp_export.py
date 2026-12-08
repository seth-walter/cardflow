"""CSV export of the CollX pile for Card Dealer Pro's inventory import.

Card Dealer Pro (Inventory -> Import -> Import from CSV) imports a CSV, then sends the
cards to CollX from its Listings tab. CollX itself has no public API, so this file is
the hand-off.

CDP publishes its column layout only as a template inside the account. When a copy of
that template is saved at CDP_TEMPLATE_PATH, the export uses its header row exactly and
fills each column it recognises; anything it does not recognise is left blank and
reported. Without the template it writes DEFAULT_COLUMNS, which CDP's importer may ask
you to map by hand.
"""

import csv
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from config import settings
from utils.file_utils import clean_value

# CDP caps a CSV import at 5,000 rows.
MAX_ROWS = 5000

# Each field CardFlow can fill, with the header names a template might use for it.
# Headers are compared lower-cased with punctuation dropped ("Card #" -> "card").
FIELD_ALIASES: Dict[str, Tuple[str, ...]] = {
    "title": ("title", "listing title", "item title"),
    "player": ("player", "player name", "name", "card name", "character", "subject",
               "athlete"),
    "year": ("year", "season", "card year"),
    "set": ("set", "set name", "product", "card set"),
    "brand": ("brand", "manufacturer"),
    "card_number": ("card number", "number", "card", "card no", "cardnumber"),
    "parallel": ("parallel", "variant", "variation", "parallel variety", "insert"),
    "serial": ("serial", "serial number", "numbered", "print run"),
    "sport": ("sport", "category", "game"),
    "team": ("team",),
    "rookie": ("rookie", "rc", "rookie card"),
    "autograph": ("auto", "autograph", "autographed"),
    "graded": ("graded", "is graded"),
    "grader": ("grader", "grading company", "grading service"),
    "grade": ("grade",),
    "cert": ("cert", "cert number", "certification number", "certification"),
    "condition": ("condition", "raw condition"),
    "price": ("price", "list price", "asking price", "sale price", "listing price"),
    "quantity": ("quantity", "qty"),
    "sku": ("sku", "custom label", "custom sku"),
    "front_image": ("front image", "front image url", "image 1", "image url", "front",
                    "image front", "front photo"),
    "back_image": ("back image", "back image url", "image 2", "back", "image back",
                   "back photo"),
    "description": ("description", "notes"),
}

DEFAULT_COLUMNS: List[Tuple[str, str]] = [
    ("Title", "title"), ("Player", "player"), ("Year", "year"), ("Set", "set"),
    ("Brand", "brand"), ("Card Number", "card_number"), ("Parallel", "parallel"),
    ("Serial Number", "serial"), ("Sport", "sport"), ("Team", "team"),
    ("Rookie", "rookie"), ("Autograph", "autograph"), ("Graded", "graded"),
    ("Grader", "grader"), ("Grade", "grade"), ("Cert Number", "cert"),
    ("Condition", "condition"), ("Price", "price"), ("Quantity", "quantity"),
    ("SKU", "sku"), ("Front Image URL", "front_image"), ("Back Image URL", "back_image"),
]


def _normal(header: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", (header or "").lower())).strip()


_ALIAS_TO_FIELD = {_normal(alias): field for field, aliases in FIELD_ALIASES.items()
                   for alias in aliases}


def _yes_no(value: Any) -> str:
    if isinstance(value, str):
        value = value.strip().lower() in ("yes", "true", "y", "1")
    return "Yes" if value else "No"


def card_fields(card: Dict[str, Any]) -> Dict[str, str]:
    """Every exportable field for one card, as text."""
    data = card.get("card_data") or {}

    def first(*keys: str) -> str:
        for key in keys:
            value = clean_value(data.get(key), "")
            if value and value.lower() not in ("unknown", "n/a", "na", "none", "null"):
                return value
        return ""

    images = card.get("image_urls") or []
    graded = bool(card.get("is_graded") or data.get("is_graded"))
    return {
        "title": card.get("title") or "",
        "player": first("player_athlete", "character", "name", "card_name")
        or (card.get("card_name") or ""),
        "year": first("year", "season", "year_manufactured") or (card.get("year") or ""),
        "set": first("card_set", "set", "pokemon_set") or (card.get("set") or ""),
        "brand": first("manufacturer", "brand"),
        "card_number": first("card_number", "number"),
        "parallel": first("parallel_variety", "validated_variant", "variant", "finish"),
        "serial": first("serial_number"),
        "sport": first("sport", "game", "card_category") or (card.get("sport") or ""),
        "team": first("team") or (card.get("team") or ""),
        "rookie": _yes_no(data.get("rookie")),
        "autograph": _yes_no(data.get("autographed")),
        "graded": _yes_no(graded),
        "grader": first("professional_grader", "grader") if graded else "",
        "grade": first("grade") if graded else "",
        "cert": first("certification_number", "cert_number") if graded else "",
        "condition": "" if graded else (card.get("condition_estimate")
                                        or first("condition_estimate")),
        "price": "{:.2f}".format(float(card.get("price") or 0)),
        "quantity": "1",
        "sku": card.get("sku") or "",
        "front_image": images[0] if len(images) > 0 else "",
        "back_image": images[1] if len(images) > 1 else "",
        "description": card.get("description") or "",
    }


def read_template(path: Optional[str] = None) -> Optional[List[str]]:
    """The header row of CDP's template, or None when no template has been saved."""
    path = path if path is not None else settings.CDP_TEMPLATE_PATH
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            header = next(csv.reader(handle), None)
    except OSError:
        return None
    header = [column.strip() for column in header or []]
    return header if any(header) else None


def plan_columns(template: Optional[List[str]]) -> Tuple[List[Tuple[str, str]], List[str]]:
    """(header, field) pairs to write, and the template headers nothing fills."""
    if not template:
        return list(DEFAULT_COLUMNS), []
    columns, unmatched = [], []
    for header in template:
        field = _ALIAS_TO_FIELD.get(_normal(header), "")
        columns.append((header, field))
        if not field and header:
            unmatched.append(header)
    return columns, unmatched


def write_export(cards: Iterable[Dict[str, Any]], out_dir: Optional[str] = None,
                 template_path: Optional[str] = None) -> Dict[str, Any]:
    """Write one CDP import CSV for these cards.

    Returns the file path, row count, whether CDP's template was used, and which
    template columns were left blank.
    """
    cards = list(cards)
    if not cards:
        raise ValueError("No cards to export.")
    if len(cards) > MAX_ROWS:
        raise ValueError("Card Dealer Pro imports at most {} rows per file; got {}.".format(
            MAX_ROWS, len(cards)))

    template = read_template(template_path)
    columns, unmatched = plan_columns(template)

    folder = Path(out_dir or settings.COLLX_EXPORT_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "cdp_import_{}.csv".format(time.strftime("%Y%m%d_%H%M%S"))
    if path.exists():
        path = folder / "cdp_import_{}.csv".format(int(time.time() * 1000))

    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([header for header, _ in columns])
        for card in cards:
            values = card_fields(card)
            writer.writerow([values.get(field, "") if field else "" for _, field in columns])

    return {
        "path": str(path),
        "rows": len(cards),
        "used_template": bool(template),
        "unmatched_columns": unmatched,
    }
