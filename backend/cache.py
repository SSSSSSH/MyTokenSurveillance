"""
Snapshot cache: the in-memory store of the latest CollectorResult per
source, mirrored to a JSON file on disk so a restart still has
last-known values to show instead of a blank dashboard.

Usage:
    cache = SnapshotCache(path)
    cache.load()                 # on startup, best-effort
    cache.update(result)         # after each collector run
    cache.all()                  # -> {source: dict} for the API response
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import threading
from typing import Any, Dict, Optional, Tuple

from .collectors.base import CollectorResult

logger = logging.getLogger("mytokensurveillance.cache")


def _sanitize_finite(value: Any) -> Tuple[Any, bool]:
    """Recursively replace non-finite floats (NaN/Inf) with None.

    Python's json module happily loads/dumps NaN/Infinity, but FastAPI's
    JSONResponse (and browsers) cannot serialize them. Sanitizing here means
    a corrupted cache or collector value can never make /api/status return
    HTTP 500 forever.
    """
    if isinstance(value, float):
        if math.isfinite(value):
            return value, False
        return None, True
    if isinstance(value, dict):
        changed = False
        out = {}
        for key, item in value.items():
            clean, item_changed = _sanitize_finite(item)
            out[key] = clean
            changed = changed or item_changed
        return out, changed
    if isinstance(value, (list, tuple)):
        changed = False
        items = []
        for item in value:
            clean, item_changed = _sanitize_finite(item)
            items.append(clean)
            changed = changed or item_changed
        return items, changed
    return value, False


def sanitize_snapshot(snapshot: Any) -> Tuple[dict, bool]:
    """Return a JSON-safe copy of one source snapshot plus whether it changed."""
    if not isinstance(snapshot, dict):
        return {}, True
    original_value = snapshot.get("value")
    non_finite_value = isinstance(original_value, float) and not math.isfinite(original_value)
    clean, changed = _sanitize_finite(snapshot)
    if not isinstance(clean, dict):
        return {}, True
    if non_finite_value:
        clean["value"] = None
        clean["status"] = "error"
        clean["error"] = "non-finite numeric value discarded (invalid reading)"
        changed = True
    return clean, changed


class SnapshotCache:
    """Thread-safe in-memory snapshot store, mirrored to a JSON file."""

    def __init__(self, file_path: str):
        self._file_path = file_path
        self._lock = threading.Lock()
        self._snapshots: Dict[str, dict] = {}

    def load(self) -> None:
        """Best-effort load of the last-known snapshots from disk."""
        if not os.path.exists(self._file_path):
            return
        try:
            with open(self._file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cleaned: Dict[str, dict] = {}
                changed = False
                for source, snapshot in data.items():
                    clean, snapshot_changed = sanitize_snapshot(snapshot)
                    if clean:
                        cleaned[source] = clean
                    changed = changed or snapshot_changed or not clean
                with self._lock:
                    self._snapshots = cleaned
                logger.info("Loaded %d cached snapshot(s) from %s", len(cleaned), self._file_path)
                if changed:
                    logger.warning(
                        "Discarded non-finite/invalid value(s) from the cached snapshot at %s; "
                        "rewriting a clean cache file",
                        self._file_path,
                    )
                    self._write_to_disk(dict(cleaned))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not load snapshot cache from %s: %s", self._file_path, exc)

    def update(self, result: CollectorResult) -> None:
        """Store a fresh result and persist the whole cache to disk."""
        clean, _ = sanitize_snapshot(result.to_dict())
        with self._lock:
            self._snapshots[result.source] = clean
            snapshot_copy = dict(self._snapshots)
        self._write_to_disk(snapshot_copy)

    def all(self) -> Dict[str, dict]:
        """Return a shallow copy of every current snapshot, keyed by source."""
        with self._lock:
            return {source: sanitize_snapshot(snapshot)[0] for source, snapshot in self._snapshots.items()}

    def get(self, source: str) -> Optional[dict]:
        with self._lock:
            snapshot = self._snapshots.get(source)
            if snapshot is None:
                return None
            return sanitize_snapshot(snapshot)[0]

    def _write_to_disk(self, snapshots: Dict[str, dict]) -> None:
        """Atomically write the cache file so a crash mid-write can't corrupt it."""
        directory = os.path.dirname(self._file_path) or "."
        clean_snapshots = {
            source: sanitize_snapshot(snapshot)[0]
            for source, snapshot in snapshots.items()
        }
        try:
            os.makedirs(directory, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".snapshot_", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(clean_snapshots, f, indent=2, default=str, allow_nan=False)
                os.replace(tmp_path, self._file_path)
            except Exception:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
                raise
        except (OSError, ValueError) as exc:
            logger.warning("Could not persist snapshot cache to %s: %s", self._file_path, exc)
