"""Tells a local automation service about a live listing: POST {"url": ..., "price": ...}.

Sent from here rather than the browser, so there is no CORS to get past. Publishing uses
queue(), which hands the request to a background thread and never raises: a webhook that
is down must not slow or fail a publish. The Webhooks page uses send() and waits.

Every result is kept in data/webhook_log.json by listing, so a listing that was sent by
either route is not sent again, even after a restart.
"""

import json
import os
import re
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List
from urllib.parse import urlsplit

import requests

from config import settings
from utils.env_utils import save_env_value

SENDING = "sending"
SENT = "sent"
SKIPPED = "skipped"
ERROR = "error"
# The service has the listing: sending it again would be a duplicate.
DONE = (SENT, SKIPPED)

# Seconds to connect, then to answer.
TIMEOUT = (3, 10)

_lock = threading.RLock()
_log: Dict[str, Dict[str, Any]] = {}
_log_path = ""           # the file _log was read from
_sending: set = set()    # listings with a request in flight
_queued = 0
_failures: List[Dict[str, Any]] = []
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="webhook")


# -------------------------------------------------------------------- settings

def enabled() -> bool:
    return bool(settings.WEBHOOK_URL)


def wanted(price) -> bool:
    """Whether a listing at this price is sent unless told otherwise."""
    return enabled() and float(price or 0) >= settings.WEBHOOK_MIN_PRICE


def check_url(url: str) -> str:
    """What is wrong with a webhook URL, or "" when it is usable. Blank turns it off."""
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        parts.port   # raises on a bad port
    except ValueError:
        return "That is not a valid URL."
    if re.search(r"\s", url) or parts.scheme not in ("http", "https") or not parts.hostname:
        return "The webhook URL must look like http://127.0.0.1:3000/enqueue."
    return ""


def save_setting(key: str, value) -> None:
    """Use a webhook setting now and keep it in .env for the next launch."""
    setattr(settings, key, value)
    text = "{:g}".format(value) if isinstance(value, float) else str(value)
    os.environ[key] = text
    save_env_value(key, text)


# ------------------------------------------------------------------------- log

def listing_url(listing_id) -> str:
    return "https://www.ebay.com/itm/{}".format(listing_id) if listing_id else ""


def listing_key(url: str) -> str:
    """The listing number in an eBay URL, so every form of a link counts as one listing."""
    match = re.search(r"/itm/(?:[^/?#]+/)?(\d+)", url or "")
    return match.group(1) if match else (url or "")


def _load_locked() -> Dict[str, Dict[str, Any]]:
    global _log, _log_path
    if _log_path != settings.WEBHOOK_LOG_PATH:
        _log_path = settings.WEBHOOK_LOG_PATH
        try:
            with open(_log_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            data = {}
        _log = data if isinstance(data, dict) else {}
    return _log


def _record(key: str, entry: Dict[str, Any]) -> None:
    with _lock:
        log = _load_locked()
        log[key] = entry
        temp_path = ""
        try:
            folder = os.path.dirname(os.path.abspath(_log_path))
            os.makedirs(folder, exist_ok=True)
            handle, temp_path = tempfile.mkstemp(prefix="webhook_log.", suffix=".tmp", dir=folder)
            with os.fdopen(handle, "w", encoding="utf-8") as f:
                json.dump(log, f, indent=2)
            for attempt in range(10):
                try:
                    os.replace(temp_path, _log_path)
                    break
                except PermissionError:
                    # Windows refuses while OneDrive has the file open.
                    if attempt == 9:
                        raise
                    time.sleep(0.1)
        except OSError:
            # Still remembered until CardFlow closes.
            if temp_path and os.path.exists(temp_path):
                os.remove(temp_path)


def result_for(url: str) -> Dict[str, Any]:
    """The last result for a listing: {"status", "detail", ...}, or {} if never sent."""
    key = listing_key(url)
    with _lock:
        if key in _sending:
            return {"status": SENDING, "detail": ""}
        return dict(_load_locked().get(key) or {})


# --------------------------------------------------------------------- sending

def _post(url: str, price: float) -> Dict[str, str]:
    target = settings.WEBHOOK_URL
    try:
        # A redirect would turn the POST into a GET and look like a success.
        response = requests.post(target, json={"url": url, "price": price},
                                 timeout=TIMEOUT, allow_redirects=False)
    except requests.ConnectionError:
        return {"status": ERROR, "detail": "nothing is answering at {}".format(target)}
    except requests.Timeout:
        return {"status": ERROR, "detail": "the webhook took too long to answer, so it may "
                                           "or may not have the listing"}
    except requests.RequestException as exc:
        return {"status": ERROR, "detail": str(exc)[:200]}

    try:
        body = response.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    if response.status_code == 409 or (response.ok and (
            body.get("skipped") is True or body.get("status") == SKIPPED)):
        return {"status": SKIPPED, "detail": "the webhook said it does not need this one"}
    if 200 <= response.status_code < 300:
        return {"status": SENT, "detail": ""}
    return {"status": ERROR, "detail": "the webhook answered HTTP {} {}".format(
        response.status_code, response.text[:120]).strip()}


def send(url: str, price, title: str = "") -> Dict[str, Any]:
    """Send one listing and wait for the answer. Never raises, never sends one twice."""
    if not enabled():
        return {"status": ERROR, "detail": "no webhook URL is set"}
    if not url:
        return {"status": ERROR, "detail": "eBay gave no link for this listing"}

    key = listing_key(url)
    with _lock:
        if key in _sending or (_load_locked().get(key) or {}).get("status") in DONE:
            return {"status": SKIPPED, "detail": "already sent"}
        _sending.add(key)
    try:
        price = round(float(price or 0), 2)
        entry = dict(_post(url, price), url=url, price=price, title=title,
                     at=time.strftime("%Y-%m-%d %H:%M:%S"))
        _record(key, entry)
        return entry
    except Exception as exc:
        return {"status": ERROR, "detail": str(exc)[:200]}
    finally:
        with _lock:
            _sending.discard(key)


def queue(url: str, price, title: str = "") -> None:
    """Send in the background. Problems wait in take_failures() for the page to show."""
    global _queued
    if not enabled():
        return

    def work():
        global _queued
        result = send(url, price, title)
        with _lock:
            if result["status"] == ERROR:
                _failures.append({"title": title, "detail": result["detail"]})
            _queued -= 1

    with _lock:
        _queued += 1
    try:
        _executor.submit(work)
    except RuntimeError:   # CardFlow is shutting down
        with _lock:
            _queued -= 1


def pending() -> int:
    """Background sends not finished yet."""
    with _lock:
        return _queued


def has_failures() -> bool:
    with _lock:
        return bool(_failures)


def take_failures() -> List[Dict[str, Any]]:
    """Background sends that failed since the last call."""
    with _lock:
        taken = list(_failures)
        _failures.clear()
        return taken
