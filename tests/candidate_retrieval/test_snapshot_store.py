from pathlib import Path

import pytest

from candidate_retrieval.snapshot import SnapshotMiss, SnapshotMode, SnapshotStore


class Counter:
    """Stands in for a live HTTP call so refetches are visible."""

    def __init__(self, value=None):
        self.calls = 0
        self.value = value if value is not None else {"ok": True}

    def __call__(self):
        self.calls += 1
        return self.value


def store(tmp_path: Path, mode: SnapshotMode, snapshot_id: str = "2026-09-13") -> SnapshotStore:
    return SnapshotStore(root=tmp_path, snapshot_id=snapshot_id, mode=mode)


class TestLiveMode:
    def test_always_calls_through_and_records_nothing(self, tmp_path):
        fetcher = Counter()
        live = store(tmp_path, SnapshotMode.LIVE)

        assert live.fetch("osv", "requests", fetcher) == {"ok": True}
        assert live.fetch("osv", "requests", fetcher) == {"ok": True}

        assert fetcher.calls == 2
        assert not any(tmp_path.rglob("*.json"))


class TestRecordMode:
    def test_fetches_once_then_serves_from_disk(self, tmp_path):
        fetcher = Counter()
        recorder = store(tmp_path, SnapshotMode.RECORD)

        recorder.fetch("osv", "requests", fetcher)
        second = recorder.fetch("osv", "requests", fetcher)

        assert fetcher.calls == 1
        assert second == {"ok": True}

    def test_a_fresh_store_object_still_reuses_the_recording(self, tmp_path):
        store(tmp_path, SnapshotMode.RECORD).fetch("osv", "requests", Counter())

        fetcher = Counter()
        store(tmp_path, SnapshotMode.RECORD).fetch("osv", "requests", fetcher)

        assert fetcher.calls == 0

    def test_keys_and_sources_are_kept_apart(self, tmp_path):
        recorder = store(tmp_path, SnapshotMode.RECORD)

        recorder.fetch("osv", "requests", Counter({"from": "osv"}))
        recorder.fetch("pypi", "requests", Counter({"from": "pypi"}))
        other_key = recorder.fetch("osv", "flask", Counter({"from": "osv-flask"}))

        assert recorder.fetch("pypi", "requests", Counter()) == {"from": "pypi"}
        assert other_key == {"from": "osv-flask"}

    def test_snapshots_do_not_leak_into_each_other(self, tmp_path):
        store(tmp_path, SnapshotMode.RECORD, "old").fetch("osv", "requests", Counter())

        fetcher = Counter()
        store(tmp_path, SnapshotMode.RECORD, "new").fetch("osv", "requests", fetcher)

        assert fetcher.calls == 1


class TestReplayMode:
    def test_serves_recorded_values_without_calling_through(self, tmp_path):
        store(tmp_path, SnapshotMode.RECORD).fetch("osv", "requests", Counter({"v": 1}))

        fetcher = Counter()
        replayed = store(tmp_path, SnapshotMode.REPLAY).fetch("osv", "requests", fetcher)

        assert replayed == {"v": 1}
        assert fetcher.calls == 0

    def test_a_miss_fails_loudly_instead_of_going_live(self, tmp_path):
        fetcher = Counter()
        replay = store(tmp_path, SnapshotMode.REPLAY)

        with pytest.raises(SnapshotMiss, match="osv"):
            replay.fetch("osv", "never-recorded", fetcher)

        assert fetcher.calls == 0


class TestIntegrity:
    def test_values_survive_a_round_trip_unchanged(self, tmp_path):
        payload = {"a": [1, 2, {"b": None}], "c": "ü", "d": True}
        store(tmp_path, SnapshotMode.RECORD).fetch("osv", "k", Counter(payload))

        assert store(tmp_path, SnapshotMode.REPLAY).fetch("osv", "k", Counter()) == payload

    def test_content_hashes_pin_what_a_run_read(self, tmp_path):
        recorder = store(tmp_path, SnapshotMode.RECORD)
        recorder.fetch("osv", "requests", Counter({"v": 1}))
        recorder.fetch("pypi", "requests", Counter({"v": 2}))

        hashes = recorder.content_hashes()

        assert set(hashes) == {"osv", "pypi"}
        assert all(len(digest) == 64 for digest in hashes.values())
        assert store(tmp_path, SnapshotMode.REPLAY).content_hashes() == hashes

    def test_hashes_change_when_the_recorded_data_changes(self, tmp_path):
        first = store(tmp_path, SnapshotMode.RECORD)
        first.fetch("osv", "requests", Counter({"v": 1}))
        before = first.content_hashes()["osv"]

        first.fetch("osv", "flask", Counter({"v": 2}))

        assert first.content_hashes()["osv"] != before
