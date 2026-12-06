import json
import multiprocessing
import os
import time

import pytest

from berichtsheft import store


@pytest.fixture
def path(tmp_path):
    p = tmp_path / "bh.json"
    store.DataStore.create(p)
    return p


def test_create_and_reopen(path):
    s = store.DataStore(path)
    assert s.data()["format"] == store.FORMAT_ID
    assert s.revision == 0
    with pytest.raises(store.StoreError):
        store.DataStore.create(path)


def test_invalid_files(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(store.InvalidFileError):
        store.DataStore(bad)
    empty = tmp_path / "empty.json"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(store.InvalidFileError):
        store.DataStore(empty)
    newer = tmp_path / "newer.json"
    newer.write_text(json.dumps({"format": store.FORMAT_ID, "schema_version": 99}), encoding="utf-8")
    with pytest.raises(store.InvalidFileError):
        store.DataStore(newer)


def test_transaction_writes_and_bumps_revision(path):
    s = store.DataStore(path, writer="pc1")
    rec = s.transaction(lambda d: store.create_record(d, "departments", {"name": "IT"}))
    assert rec["rev"] == 1
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["revision"] == 1
    assert on_disk["last_writer"] == "pc1"
    assert on_disk["departments"][0]["name"] == "IT"
    # no temp or lock files left behind
    assert sorted(os.listdir(path.parent)) == ["bh.json"]


def test_failed_transaction_writes_nothing(path):
    s = store.DataStore(path)

    def boom(d):
        store.create_record(d, "departments", {"name": "x"})
        raise RuntimeError

    with pytest.raises(RuntimeError):
        s.transaction(boom)
    assert store.DataStore(path).data()["departments"] == []
    assert not path.with_name("bh.json.lock").exists()


def test_two_clients_do_not_overwrite_each_other(path):
    a = store.DataStore(path, writer="a")
    b = store.DataStore(path, writer="b")
    a.data(), b.data()  # both have loaded the (empty) file
    a.transaction(lambda d: store.create_record(d, "reports", {"nummer": 1}))
    b.transaction(lambda d: store.create_record(d, "reports", {"nummer": 2}))
    assert sorted(r["nummer"] for r in a.data()["reports"]) == [1, 2]  # a picks up b's change
    assert a.revision == b.revision == 2


def test_conflict_detection(path):
    a = store.DataStore(path)
    b = store.DataStore(path)
    rec = a.transaction(lambda d: store.create_record(d, "reports", {"nummer": 1, "betrieb": "x"}))
    base = rec["rev"]
    a.transaction(lambda d: store.update_record(d, "reports", rec["id"], {"betrieb": "von A"}, base))
    with pytest.raises(store.ConflictError) as exc:
        b.transaction(lambda d: store.update_record(d, "reports", rec["id"], {"betrieb": "von B"}, base))
    assert exc.value.current["betrieb"] == "von A"
    b.transaction(lambda d: store.update_record(d, "reports", rec["id"], {"betrieb": "von B"}, base, force=True))
    assert store.find(a.data(), "reports", rec["id"])["betrieb"] == "von B"


def test_soft_delete_restore_hard_delete(path):
    s = store.DataStore(path)
    dep = s.transaction(lambda d: store.create_record(d, "departments", {"name": "IT"}))
    rep = s.transaction(lambda d: store.create_record(d, "reports", {"nummer": 1, "department_id": dep["id"]}))
    s.transaction(lambda d: store.soft_delete(d, "departments", dep["id"]))
    assert store.find(s.data(), "departments", dep["id"])["deleted_at"]
    s.transaction(lambda d: store.restore(d, "departments", dep["id"]))
    assert not store.find(s.data(), "departments", dep["id"])["deleted_at"]
    s.transaction(lambda d: store.soft_delete(d, "departments", dep["id"]))
    assert s.transaction(store.empty_trash) == 1
    data = s.data()
    assert data["departments"] == []
    assert dep["id"] in data["tombstones"]
    assert store.find(data, "reports", rep["id"])["department_id"] is None  # SET_NULL


def test_merge_conflict_copy(path, tmp_path):
    s = store.DataStore(path)
    keep = s.transaction(lambda d: store.create_record(d, "reports", {"nummer": 1, "betrieb": "alt"}))
    gone = s.transaction(lambda d: store.create_record(d, "reports", {"nummer": 2}))
    # simulate a conflict copy made now (another client continues working on it)
    copy_data = s.snapshot()
    time.sleep(0.01)
    store.update_record(copy_data, "reports", keep["id"], {"betrieb": "neu in Kopie"})
    store.create_record(copy_data, "reports", {"nummer": 3})
    # meanwhile the original deletes report 2 for good
    s.transaction(lambda d: store.hard_delete(d, "reports", gone["id"]))
    stats = s.transaction(lambda d: store.merge(d, copy_data))
    data = s.data()
    assert stats["added"] == 1 and stats["updated"] == 1
    assert sorted(r["nummer"] for r in data["reports"]) == [1, 3]  # 2 stays deleted
    assert store.find(data, "reports", keep["id"])["betrieb"] == "neu in Kopie"


def test_stale_lock_is_broken(path):
    lock = path.with_name(path.name + ".lock")
    lock.write_text("{}")
    old = time.time() - 60
    os.utime(lock, (old, old))
    s = store.DataStore(path)
    s.transaction(lambda d: store.create_record(d, "departments", {"name": "x"}))
    assert not lock.exists()


def test_fresh_lock_times_out(path):
    lock = path.with_name(path.name + ".lock")
    lock.write_text("{}")
    s = store.DataStore(path)
    fl = store.FileLock(s.path, timeout=0.3)
    with pytest.raises(store.LockTimeoutError):
        fl.acquire()


def _worker(path, n, name):
    s = store.DataStore(path, writer=name)
    for i in range(n):
        s.transaction(lambda d, i=i: store.create_record(d, "reports", {"nummer": i, "by": name}))


def test_concurrent_processes(path):
    """Several processes (= clients) writing simultaneously must not lose any change."""
    procs = [multiprocessing.Process(target=_worker, args=(str(path), 15, f"p{i}")) for i in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
        assert p.exitcode == 0
    data = store.DataStore(path).data()
    assert len(data["reports"]) == 60
    assert data["revision"] == 60
