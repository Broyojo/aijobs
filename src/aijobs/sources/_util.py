"""Shared helpers for the custom careers-site adapters."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

CACHE_DIR = Path(__file__).resolve().parents[3] / "data" / "cache"


def get(client: httpx.Client, url: str, **kwargs) -> httpx.Response:
    """GET with retries: a long pause when rate limited, a short one on server errors."""
    attempts = 8
    for attempt in range(attempts):
        last = attempt == attempts - 1
        try:
            resp = client.get(url, **kwargs)
        except httpx.TransportError:
            if last:
                raise
            time.sleep(2**attempt)
            continue
        if resp.status_code == 429 and not last:
            time.sleep(15)
        elif resp.status_code >= 500 and not last:
            time.sleep(min(2**attempt, 30))
        else:
            return resp
    raise AssertionError("unreachable")


class DetailCache:
    """Per-job detail payloads kept between runs.

    Sites that need one request per job would otherwise re-download every
    job on every fetch. Entries not touched in a run are dropped on save.
    The file is also written every CHECKPOINT new entries, so an interrupted
    first run does not have to start over.
    """

    CHECKPOINT = 200

    def __init__(self, name: str) -> None:
        self.path = CACHE_DIR / f"{name}.json"
        self.old: dict = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.new: dict = {}
        self._lock = threading.Lock()
        self._unsaved = 0

    def get(self, key: str):
        with self._lock:
            if key in self.old:
                self.new[key] = self.old[key]
            return self.new.get(key)

    def set(self, key: str, value) -> None:
        with self._lock:
            self.new[key] = value
            self._unsaved += 1
            if self._unsaved >= self.CHECKPOINT:
                self._write(self.old | self.new)

    def get_fresh(self, key: str, max_age_days: int):
        """Return a payload stored with set_dated, unless it is older than max_age_days."""
        entry = self.get(key)
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
        return entry["data"] if entry and entry["at"] > cutoff else None

    def set_dated(self, key: str, data) -> None:
        self.set(key, {"at": datetime.now(timezone.utc).isoformat(), "data": data})

    def save(self) -> None:
        with self._lock:
            self._write(self.new)

    def _write(self, entries: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(entries))
        tmp.replace(self.path)
        self._unsaved = 0
