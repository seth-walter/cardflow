"""Which way up a scan goes, decided by showing the model all four turns of it.

Asking a vision model "how many degrees is this card rotated?" was wrong too often
(1 in 6 to 4 in 6 on real scans). Asking it to PICK the upright one out of the same
scan turned four ways is a much easier question: 30 of 30 real fi-7160 scans right,
including sideways and upside-down horizontal F1 fronts that PaperStream's text-based
auto-rotation got wrong. The four turns are shuffled so a habit of answering "A" cannot
pass for a decision.
"""

import base64
import io
import random
from typing import Tuple

from PIL import Image

from services import openai_service as vision
from utils.json_utils import try_parse_json

ROTATIONS = (0, 90, 180, 270)
LABELS = "ABCD"
CANDIDATE_EDGE = 700

PROMPT = (
    "These four images are the SAME trading card scan, each turned a different way. "
    "Exactly one shows the card the right way up, the way the card was designed to be "
    "held and shown in a listing photo: the main printed text reads left-to-right "
    "horizontally (some designs print the player name vertically along an edge - judge "
    "by the main text, logos and the people instead), people stand or sit with their "
    "heads up, and the card number and brand logo are upright. Some cards are horizontal "
    "(landscape) designs. Answer JSON only: "
    '{"upright": "A|B|C|D", "confidence": "high|medium|low", "why": "short"}'
)


def _data_url(img: Image.Image) -> str:
    buffer = io.BytesIO()
    img.save(buffer, format="JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("utf-8")


def detect_rotation(scan, model: str = "", seed=None) -> Tuple[int, str]:
    """(clockwise degrees to turn the scan upright, confidence) for a ScannedImage.

    Never raises: a failed call answers (0, "unchecked"), which keeps the scan as it
    came and tells the caller nobody checked it.
    """
    try:
        img = scan._oriented(0)
        img.thumbnail((CANDIDATE_EDGE, CANDIDATE_EDGE), Image.LANCZOS)
        order = list(ROTATIONS)
        random.Random(seed if seed is not None else getattr(scan, "name", "")).shuffle(order)

        content = []
        for label, degrees in zip(LABELS, order):
            turned = img.rotate(-degrees, expand=True) if degrees else img
            content.append(vision._text("Image {}:".format(label)))
            content.append(vision._image(_data_url(turned)))
        content.append(vision._text(PROMPT))

        answer = try_parse_json(vision.complete(content, model)) or {}
        label = str(answer.get("upright", "")).strip().upper()[:1]
        if label not in LABELS:
            return 0, "unchecked"
        confidence = str(answer.get("confidence", "")).strip().lower() or "low"
        return order[LABELS.index(label)], confidence
    except Exception:
        return 0, "unchecked"
