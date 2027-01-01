"""Live scanning session: folder watcher -> duplex pairing -> background identification.

Owned by a single cached Streamlit resource. Worker threads never touch
st.session_state; the UI reads immutable snapshots and watches `version` to know
when something changed.
"""

import json
import os
import tempfile
import threading
import time
import traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import settings
from core.batch_processor import (ROUTE_COLLX, auto_publish_holds, create_ebay_draft,
                                  process_scanned_card)
from core.scan_ledger import lookup as ledger_lookup, record as ledger_record
from core.scan_watcher import FolderWatcher
from core.scanned_image import ScannedImage
from services import webhook
from services.ebay_auction import publish_offer
from services.parallel_refs import learn_from_published

STATUS_PROCESSING = "processing"
STATUS_DRAFT = "draft"
STATUS_PUBLISHED = "published"
STATUS_ERROR = "error"
# Priced under COLLX_UNDER: no eBay draft, waiting for the Card Dealer Pro export.
STATUS_COLLX = "collx"
# In a Card Dealer Pro export file; CDP imports it and sends it to CollX.
STATUS_EXPORTED = "exported"

# What happens to a published card's scan files (the UI's "scan files" setting).
RETIRE_ARCHIVE = "archive"   # moved to a 'published' subfolder
RETIRE_DELETE = "delete"
RETIRE_KEEP = "keep"


def retire_files(paths, mode: str):
    """Move (or delete) published scans out of the watch folder. Returns (count, problems).

    Archiving is the default because the originals are the only full-resolution copy
    left once a card is listed.
    """
    if mode == RETIRE_KEEP:
        return 0, ""
    moved, problems = 0, []
    for path_value in paths:
        if not path_value:
            continue
        source = Path(path_value)
        if not source.exists():
            continue
        try:
            if mode == RETIRE_DELETE:
                source.unlink()
            else:
                archive = source.parent / "published"
                archive.mkdir(parents=True, exist_ok=True)
                target = archive / source.name
                if target.exists():
                    target = archive / "{}_{}{}".format(
                        source.stem, int(time.time() * 1000), source.suffix)
                source.replace(target)
            moved += 1
        except OSError as exc:
            problems.append("{}: {}".format(source.name, exc))
    return moved, "; ".join(problems[:3])


class ScanSession:
    """Holds every card scanned in the current session plus the intake machinery."""

    def __init__(self, persist_path: str = ""):
        self._lock = threading.RLock()
        # Where the card list is saved after every change, so a restart, crash or code
        # reload does not throw away cards that were already identified (their scans are
        # in the ledger by then, so a rescan would skip them). Blank keeps it in memory.
        self._persist_path = persist_path
        self._executor: Optional[ThreadPoolExecutor] = None
        self._watcher: Optional[FolderWatcher] = None

        self.cards: List[Dict[str, Any]] = []
        self._cards_by_id: Dict[str, Dict[str, Any]] = {}
        self.backlog: deque = deque()

        self.folder = settings.SCAN_INBOX_DIR
        self.max_cards = settings.MAX_CARDS_PER_SESSION
        self.workers = settings.SCAN_WORKERS

        self.thumbnail_dir = Path(tempfile.gettempdir()) / "ebay_card_lister_thumbs"
        self.messages: deque = deque(maxlen=60)
        self.active_jobs = 0
        self.paused_for_cap = False
        self.skipped_duplicates = 0
        self.version = 0
        # Auto-publish: confident cards go live the moment they are identified. The UI
        # keeps these two in step with its sidebar controls.
        self.auto_publish = settings.AUTO_PUBLISH
        self.retire_mode = RETIRE_ARCHIVE
        self._restore()

    # ------------------------------------------------------------------ helpers

    def _bump(self) -> None:
        self.version += 1
        self._save()

    def _save(self) -> None:
        if not self._persist_path:
            return
        with self._lock:
            temp = self._persist_path + ".tmp"
            try:
                os.makedirs(os.path.dirname(self._persist_path) or ".", exist_ok=True)
                with open(temp, "w", encoding="utf-8") as handle:
                    json.dump({"cards": self.cards}, handle, default=str)
                os.replace(temp, self._persist_path)
            except (OSError, TypeError, ValueError):
                pass  # losing the save file must never stop scanning

    def _restore(self) -> None:
        if not self._persist_path:
            return
        try:
            with open(self._persist_path, "r", encoding="utf-8") as handle:
                cards = json.load(handle).get("cards") or []
        except (OSError, ValueError, AttributeError):
            return
        for card in cards:
            if card.get("status") == STATUS_PROCESSING:
                # Its worker died with the old process; Retry identifies it again.
                card["status"] = STATUS_ERROR
                card["error"] = "Interrupted by a restart before it was identified."
        self.cards = cards
        self._cards_by_id = {card["id"]: card for card in cards}
        if cards:
            self._log("Restored {} card(s) from the last session.".format(len(cards)))

    def _log(self, message: str) -> None:
        self.messages.appendleft("{}  {}".format(time.strftime("%H:%M:%S"), message))

    def _ensure_executor(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=self.workers, thread_name_prefix="card-identify"
            )
        return self._executor

    # ----------------------------------------------------------------- control

    @property
    def is_scanning(self) -> bool:
        return bool(self._watcher and self._watcher.is_running)

    def pending_folder_count(self) -> int:
        if not self._watcher:
            return 0
        try:
            return self._watcher.unseen_count()
        except Exception:
            return 0

    def start(self, folder: str, max_cards: int, workers: int, import_existing: bool) -> None:
        with self._lock:
            folder_path = Path(folder).expanduser()
            folder_path.mkdir(parents=True, exist_ok=True)

            self.folder = str(folder_path)
            self.max_cards = int(max_cards)

            if workers != self.workers:
                old_executor = self._executor
                self.workers = int(workers)
                self._executor = None
                if old_executor is not None:
                    # Let in-flight cards finish on the old pool.
                    old_executor.shutdown(wait=False)

            if self._watcher is not None:
                self._watcher.stop()

            watcher = FolderWatcher(
                folder_path, self._on_new_files, poll_seconds=settings.SCAN_POLL_SECONDS
            )

            skipped = 0
            if not import_existing:
                skipped = watcher.mark_existing_as_seen()

            watcher.start()
            self._watcher = watcher
            self._ensure_executor()

            self._log("Watching {}".format(folder_path))
            if skipped:
                self._log("Ignoring {} file(s) already in the folder".format(skipped))
            self._bump()

    def stop(self) -> None:
        with self._lock:
            if self._watcher is not None:
                self._watcher.stop()
                self._log("Stopped watching. In-flight cards will still finish.")
            self._bump()

    def reset(self) -> None:
        with self._lock:
            self.stop()
            self.cards = []
            self._cards_by_id = {}
            self.backlog.clear()
            self.paused_for_cap = False
            self.skipped_duplicates = 0
            self._watcher = None
            self._log("Session cleared.")
            self._bump()

    def set_max_cards(self, max_cards: int) -> None:
        with self._lock:
            self.max_cards = int(max_cards)
            self._drain_locked()
            self._bump()

    # ------------------------------------------------------------------- intake

    def _on_new_files(self, paths) -> None:
        with self._lock:
            for path in paths:
                self.backlog.append(Path(path))
            self._drain_locked()
            self._bump()

    def enqueue_paths(self, paths) -> None:
        """Intake path for manually added images (no scanner involved)."""
        self._on_new_files(paths)

    def _drain_locked(self) -> None:
        while len(self.backlog) >= 2:
            if len(self.cards) >= self.max_cards:
                break
            front = self.backlog.popleft()
            back = self.backlog.popleft()

            # A scan that already became a listing must not become a second one. The
            # watcher only remembers files while it lives, and Start builds a new one.
            previous = ledger_lookup(front)
            if previous:
                self.skipped_duplicates += 1
                self._log("Skipped {} - already listed as {}".format(
                    front.name, previous.get("title") or previous.get("sku") or "a card"))
                continue

            self._submit_locked(front, back)

        self.paused_for_cap = len(self.cards) >= self.max_cards and len(self.backlog) > 0
        if self.paused_for_cap:
            self._log(
                "Card cap of {} reached. {} image(s) held in the queue.".format(
                    self.max_cards, len(self.backlog)
                )
            )

    def flush_single_sided(self) -> bool:
        """Turn a leftover unpaired scan into a front-only card (dropped back sheet)."""
        with self._lock:
            if not self.backlog or len(self.cards) >= self.max_cards:
                return False
            front = self.backlog.popleft()
            self._submit_locked(front, None)
            self._log("Queued {} as a single-sided card.".format(front.name))
            self._bump()
            return True

    def drop_backlog(self) -> int:
        """Discard queued-but-unpaired images, e.g. after a misfeed."""
        with self._lock:
            dropped = len(self.backlog)
            self.backlog.clear()
            self.paused_for_cap = False
            if dropped:
                self._log("Dropped {} queued image(s).".format(dropped))
                self._bump()
            return dropped

    def _submit_locked(self, front_path: Path, back_path: Optional[Path]) -> None:
        index = len(self.cards)
        # Restored cards keep their ids, so count on from the highest rather than the length.
        number = max([int(c["id"][4:]) for c in self.cards if c.get("id", "")[4:].isdigit()] or [0])
        card = {
            "id": "card{:04d}".format(number + 1),
            "index": index,
            "status": STATUS_PROCESSING,
            "error": "",
            "traceback": "",
            "front_path": str(front_path),
            "back_path": str(back_path) if back_path else "",
            "front_name": front_path.name,
            "back_name": back_path.name if back_path else "",
            "thumb_path": "",
            "back_thumb_path": "",
            "front_rotation": 0,
            "back_rotation": 0,
            "scanned_at": time.time(),
            "title": "",
            "card_name": "",
            "sku": "",
            "offer_id": "",
        }

        self.cards.append(card)
        self._cards_by_id[card["id"]] = card
        self.active_jobs += 1
        self._save()

        self._ensure_executor().submit(
            self._process, card["id"], str(front_path), str(back_path) if back_path else ""
        )

    def retry(self, card_id: str) -> bool:
        with self._lock:
            card = self._cards_by_id.get(card_id)
            if not card or not card.get("front_path"):
                return False
            card["status"] = STATUS_PROCESSING
            card["error"] = ""
            card["traceback"] = ""
            self.active_jobs += 1
            self._ensure_executor().submit(
                self._process, card_id, card["front_path"], card.get("back_path", "")
            )
            self._bump()
            return True

    # ---------------------------------------------------------------- processing

    def _process(self, card_id: str, front_path: str, back_path: str) -> None:
        try:
            front = ScannedImage(front_path)
            back = ScannedImage(back_path) if back_path else None

            try:
                previews = {"thumb_path": front.write_thumbnail(self.thumbnail_dir)}
                if back is not None:
                    previews["back_thumb_path"] = back.write_thumbnail(self.thumbnail_dir)
                self.update_card(card_id, **previews)
            except Exception:
                pass  # a missing preview must not stop identification

            result = process_scanned_card(front, back)
            # Previews were cut before the scan was turned upright; recut the turned ones.
            for side, image, key in (("front", front, "thumb_path"),
                                     ("back", back, "back_thumb_path")):
                rotation = result.get(side + "_rotation") or 0
                if image is not None and rotation:
                    try:
                        result[key] = image.write_thumbnail(self.thumbnail_dir,
                                                            rotation=rotation)
                    except Exception:
                        pass
            result["status"] = (STATUS_COLLX if result.get("route") == ROUTE_COLLX
                                else STATUS_DRAFT)
            self.update_card(card_id, **result)

            # Only the front is remembered. It identifies the card, and recording backs
            # too would let a blank-ish back collide with some future card's front and
            # wrongly skip it.
            ledger_record(front_path, sku=result.get("sku", ""),
                          title=result.get("title", ""),
                          offer_id=result.get("offer_id", "") or "")
            self._log("Identified {}{}".format(
                result.get("title") or front.name,
                " - under ${:.0f}, to the CollX pile".format(settings.COLLX_UNDER)
                if result["status"] == STATUS_COLLX else ""))

            if result["status"] == STATUS_DRAFT:
                self._maybe_auto_publish(card_id)

        except Exception as exc:
            self.update_card(
                card_id,
                status=STATUS_ERROR,
                error=str(exc),
                traceback=traceback.format_exc(),
            )
            self._log("Failed {}: {}".format(Path(front_path).name, exc))

        finally:
            with self._lock:
                self.active_jobs = max(0, self.active_jobs - 1)
                self._bump()

    def _maybe_auto_publish(self, card_id: str) -> None:
        """Publish a freshly drafted card straight to eBay when every check agrees.

        A held card stays a draft with its reasons in `auto_hold`, so the review screen
        can say exactly why it is waiting. A failed publish is a hold too, never an error:
        the draft is intact and can be published by hand.
        """
        card = self.get_card(card_id) or {}
        holds = auto_publish_holds(card)
        if not self.auto_publish:
            holds = ["auto-publish is off"] + holds
        if holds:
            self.update_card(card_id, auto_hold=holds)
            return

        try:
            response = publish_offer(card["offer_id"])
            listing_id = response.get("listingId", "")
            if not listing_id:
                errors = response.get("errors") or response
                raise RuntimeError(str(errors)[:300])
        except Exception as exc:
            self.update_card(card_id, auto_hold=["auto-publish failed: {}".format(exc)])
            self._log("Auto-publish failed for {}: {}".format(card.get("title", card_id), exc))
            return

        self.update_card(card_id, status=STATUS_PUBLISHED, auto_published=True,
                         auto_hold=[], listing_id=listing_id,
                         listing_url="https://www.ebay.com/itm/{}".format(listing_id),
                         published_at=time.time())
        self._log("Auto-published {} at ${:,.2f}".format(
            card.get("title", card_id), float(card.get("price") or 0)))
        if webhook.wanted(card.get("price")):
            webhook.queue(webhook.listing_url(listing_id), card.get("price"),
                          card.get("title", ""))

        try:
            learn_from_published(card.get("title", ""), card.get("card_data") or {},
                                 card.get("front_path", ""), card.get("front_rotation", 0),
                                 source=card.get("sku", ""))
        except Exception:
            pass   # a parallel example is a bonus; it must never undo a publish
        _, problems = retire_files([card.get("front_path"), card.get("back_path")],
                                   self.retire_mode)
        if problems:
            self._log("Could not clear scans: {}".format(problems))

    def rotate_card_image(self, card_id: str, side: str, degrees: int) -> int:
        """Turn one side of a card by `degrees` clockwise and re-cut its preview.

        Local only: the corrected photo is uploaded when the listing is published.
        Returns the side's new total rotation.
        """
        if side not in ("front", "back"):
            return 0

        with self._lock:
            card = self._cards_by_id.get(card_id)
            if card is None:
                return 0

            rotation_key = "front_rotation" if side == "front" else "back_rotation"
            path_key = "front_path" if side == "front" else "back_path"
            thumb_key = "thumb_path" if side == "front" else "back_thumb_path"

            source = card.get(path_key)
            if not source:
                return 0

            rotation = (int(card.get(rotation_key, 0)) + degrees) % 360
            card[rotation_key] = rotation

            try:
                card[thumb_key] = ScannedImage(source).write_thumbnail(
                    self.thumbnail_dir, rotation=rotation
                )
            except Exception:
                pass

            # Deliberately no _bump(): rotating is a local view change, and bumping the
            # version makes the live-sync fragment redraw the entire page.
            self._save()
            return rotation

    def move_to_ebay(self, card_id: str) -> bool:
        """Take a card out of the CollX pile and give it an eBay draft after all.

        Runs on the caller's thread: it is one card, and the result has to be on screen
        when the button press finishes.
        """
        with self._lock:
            card = self._cards_by_id.get(card_id)
            if card is None or card.get("status") not in (STATUS_COLLX, STATUS_EXPORTED):
                return False
            snapshot = dict(card)

        fields = create_ebay_draft(snapshot)
        if not fields.get("offer_id"):
            raise RuntimeError("eBay did not return a draft offer for {}".format(
                snapshot.get("title") or card_id))
        fields["status"] = STATUS_DRAFT
        fields["collx_exported_at"] = ""
        self.update_card(card_id, **fields)
        self._log("Moved {} from the CollX pile to eBay".format(snapshot.get("title") or card_id))
        return True

    def mark_exported(self, card_ids, export_path: str) -> None:
        with self._lock:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            for card_id in card_ids:
                card = self._cards_by_id.get(card_id)
                if card is not None and card.get("status") == STATUS_COLLX:
                    card.update(status=STATUS_EXPORTED, collx_exported_at=stamp,
                                collx_export_file=export_path)
            self._log("Exported {} card(s) for Card Dealer Pro: {}".format(
                len(card_ids), Path(export_path).name))
            self._bump()

    def update_card(self, card_id: str, **fields) -> None:
        with self._lock:
            card = self._cards_by_id.get(card_id)
            if card is None:
                return
            card.update(fields)
            self._bump()

    # ------------------------------------------------------------------ reading

    def get_card(self, card_id: str) -> Optional[Dict[str, Any]]:
        """A copy of one card's current state, for redrawing it on its own."""
        with self._lock:
            card = self._cards_by_id.get(card_id)
            return dict(card) if card else None

    def snapshot(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(card) for card in self.cards]

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            counts = {
                STATUS_PROCESSING: 0,
                STATUS_DRAFT: 0,
                STATUS_PUBLISHED: 0,
                STATUS_ERROR: 0,
                STATUS_COLLX: 0,
                STATUS_EXPORTED: 0,
            }
            for card in self.cards:
                status = card.get("status", STATUS_PROCESSING)
                counts[status] = counts.get(status, 0) + 1

            return {
                "total": len(self.cards),
                "processing": counts[STATUS_PROCESSING],
                "drafts": counts[STATUS_DRAFT],
                "published": counts[STATUS_PUBLISHED],
                "errors": counts[STATUS_ERROR],
                "collx": counts[STATUS_COLLX],
                "collx_exported": counts[STATUS_EXPORTED],
                "backlog": len(self.backlog),
                "skipped_duplicates": self.skipped_duplicates,
                "active_jobs": self.active_jobs,
                "max_cards": self.max_cards,
                "paused_for_cap": self.paused_for_cap,
                "capacity_left": max(0, self.max_cards - len(self.cards)),
                "watcher_error": self._watcher.last_error if self._watcher else "",
            }
