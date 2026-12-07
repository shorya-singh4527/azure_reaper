import os
import stat

import pytest
from storage.file_store import FileStore
from storage.lock import LockHeldError, ScanLock
from utils.retry import RetryPolicy, call_with_retry


def test_atomic_write_permissions_and_roundtrip(tmp_path):
    s = FileStore(tmp_path / "d")
    p = s.write_json("findings/2026-12-01.json", {"findings": [], "a": 1})
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(p.parent).st_mode) == 0o700
    assert s.read_json("findings/2026-12-01.json") == ({"findings": [], "a": 1}, "ok")
    assert not [f for f in p.parent.iterdir() if f.name.startswith(".tmp-")]


def test_corrupt_snapshot_quarantined_and_older_baseline_used(tmp_path):
    s = FileStore(tmp_path)
    s.write_json("findings/2026-11-24.json", {"findings": [{"finding_id": "x"}]})
    (tmp_path / "findings").mkdir(exist_ok=True)
    (tmp_path / "findings" / "2026-12-01.json").write_text("{not json")
    prev, date, note = s.previous_findings("2026-12-08")
    assert date == "2026-11-24" and prev[0]["finding_id"] == "x" and "unreadable" in note
    assert list((tmp_path / "findings").glob("*.corrupt-*"))


def test_missing_baseline(tmp_path):
    assert FileStore(tmp_path).previous_findings("2026-12-08")[0] is None


def test_path_traversal_blocked(tmp_path):
    with pytest.raises(ValueError):
        FileStore(tmp_path).write_text("../evil.txt", "x")


def test_lock_blocks_second_holder(tmp_path):
    with ScanLock(tmp_path / "l"):
        with pytest.raises(LockHeldError):
            with ScanLock(tmp_path / "l"):
                pass
    with ScanLock(tmp_path / "l"):
        pass


class Flaky(Exception):
    transient = True
    retry_after = None


def test_retry_succeeds_after_transient():
    calls, sleeps = [], []

    def fn():
        calls.append(1)
        if len(calls) < 3:
            raise Flaky("429")
        return "ok"
    assert call_with_retry(fn, RetryPolicy(5, 1.0), sleep=sleeps.append, jitter=lambda: 0) == "ok"
    assert sleeps == [1.0, 2.0]


def test_retry_gives_up_and_skips_non_transient():
    with pytest.raises(Flaky):
        call_with_retry(lambda: (_ for _ in ()).throw(Flaky("x")), RetryPolicy(2), sleep=lambda s: None)
    n = []
    with pytest.raises(ValueError):
        call_with_retry(lambda: (n.append(1), (_ for _ in ()).throw(ValueError("no")))[1],
                        RetryPolicy(5), sleep=lambda s: None)
    assert len(n) == 1
