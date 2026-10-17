"""Record/replay store for every external lookup a run performs.

A run is reproducible only if the data it read is fixed. `SnapshotStore` puts one
seam in front of every registry, advisory and metadata call: `LIVE` always calls
through, `RECORD` calls through once and keeps the answer, `REPLAY` serves only
what was recorded and raises on anything else, so a run can never silently go to
the network and produce numbers nobody can reproduce.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from tools.search_backend import NotRecorded

logger = logging.getLogger(__name__)


class SnapshotMode(str, Enum):
    LIVE = "live"
    RECORD = "record"
    REPLAY = "replay"


class SnapshotMiss(NotRecorded):
    """A replay run asked for something the snapshot does not contain."""


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class SnapshotStore:
    def __init__(self, *, root: Path | str, snapshot_id: str, mode: SnapshotMode):
        self._base = Path(root) / snapshot_id
        self._snapshot_id = snapshot_id
        self._mode = mode

    @property
    def mode(self) -> SnapshotMode:
        return self._mode

    @property
    def snapshot_id(self) -> str:
        return self._snapshot_id

    def _entry_path(self, source: str, key: str) -> Path:
        return self._base / source / f"{_digest(key)}.json"

    def fetch(self, source: str, key: str, fetcher: Callable[[], Any]) -> Any:
        """Value for `key` under `source`, honouring the store's mode."""
        if self._mode is SnapshotMode.LIVE:
            return fetcher()

        path = self._entry_path(source, key)
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))["value"]

        if self._mode is SnapshotMode.REPLAY:
            raise SnapshotMiss(
                f"snapshot {self._snapshot_id!r} has no {source!r} entry for {key!r}"
            )

        value = fetcher()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "key": key,
                    "value": value,
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        logger.debug("Recorded %s/%s", source, key)
        return value

    def content_hashes(self) -> dict[str, str]:
        """One digest per source, pinning exactly what this snapshot holds."""
        if not self._base.is_dir():
            return {}

        hashes: dict[str, str] = {}
        for source_dir in sorted(p for p in self._base.iterdir() if p.is_dir()):
            entries = sorted(source_dir.glob("*.json"))
            combined = "".join(_digest(entry.read_text(encoding="utf-8")) for entry in entries)
            hashes[source_dir.name] = _digest(combined)
        return hashes
