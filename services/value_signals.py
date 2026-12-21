"""Signs a card could be worth far more than its comps say.

Comps price the card the AI THINKS it is. When the AI misses a "/5" stamp or an
autograph, the comps come back tight and confident - for the base card. So a card that
carries any mark of a premium version is held for a human look before it goes live,
however confident its price looks. These are the cards where a wrong read costs
hundreds of dollars rather than a few.
"""

import re
from typing import Any, Dict, List

from services.openai_service import print_run

# Words in the parallel / insert / variant / notes that mark a premium or short-printed
# version. Matched as whole words, case-insensitively.
PREMIUM_TERMS = [
    "ssp", "short print", "case hit", "image variation", "photo variation",
    "superfractor", "printing plate", "patch", "logoman", "laundry tag", "jumbo patch",
    "1st edition", "first edition", "manga", "special illustration", "hyper rare",
    "gold star", "black label", "gem mint 10",
]

TEXT_FIELDS = ("parallel", "variant", "validated_variant", "insert_set", "features",
               "rarity", "finish", "finish_observed", "notes", "speciality", "card_type")


def _text(card_data: Dict[str, Any], title: str = "") -> str:
    parts = [str(card_data.get(field) or "") for field in TEXT_FIELDS]
    parts.append(title or "")
    return " ".join(parts).lower()


def _yes(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("yes", "true", "1", "y")


def value_signals(card_data: Dict[str, Any], title: str = "") -> List[str]:
    """Plain-English reasons this card needs a human before it goes live. Empty = none."""
    card_data = card_data or {}
    signals = []

    run = print_run(card_data)
    if run == "1/1":
        signals.append("one-of-one")
    elif run:
        signals.append("serial-numbered {}".format(run))

    text = _text(card_data, title)
    if _yes(card_data.get("autographed")) or re.search(r"\bauto(graph(ed)?)?\b", text):
        signals.append("autograph")

    if _yes(card_data.get("is_graded")) or str(card_data.get("grade") or "").strip():
        grade = " ".join(str(card_data.get(k) or "").strip()
                         for k in ("grader", "grade")).strip()
        signals.append("graded{}".format(" " + grade if grade else ""))

    for term in PREMIUM_TERMS:
        if re.search(r"\b{}\b".format(re.escape(term)), text):
            signals.append(term)

    # Keep order, drop repeats ("patch" from both the parallel and the title).
    seen = set()
    return [s for s in signals if not (s in seen or seen.add(s))]
