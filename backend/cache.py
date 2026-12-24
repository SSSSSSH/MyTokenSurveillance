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
import os
import tempfile
import threading
from typing import Dict, Optional

from .collectors.base import CollectorResult

logger = logging.getLogger("mytokensurveillance.cache")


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
                with self._lock:
                    self._snapshots = data
                logger.info("Loaded %d cached snapshot(s) from %s", len(data), self._file_path)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not load snapshot cache from %s: %s", self._file_path, exc)

    def update(self, result: CollectorResult) -> None:
        """Store a fresh result and persist the whole cache to disk."""
        with self._lock:
            self._snapshots[result.source] = result.to_dict()
            snapshot_copy = dict(self._snapshots)
        self._write_to_disk(snapshot_copy)

    def all(self) -> Dict[str, dict]:
        """Return a shallow copy of every current snapshot, keyed by source."""
        with self._lock:
            return dict(self._snapshots)

    def get(self, source: str) -> Optional[dict]:
        with self._lock:
            return self._snapshots.get(source)

    def _write_to_disk(self, snapshots: Dict[str, dict]) -> None:
        """Atomically write the cache file so a crash mid-write can't corrupt it."""
        directory = os.path.dirname(self._file_path) or "."
        try:
            os.makedirs(directory, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".snapshot_", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(snapshots, f, indent=2, default=str)
                os.replace(tmp_path, self._file_path)
            except Exception:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
                raise
        except OSError as exc:
            logger.warning("Could not persist snapshot cache to %s: %s", self._file_path, exc)
