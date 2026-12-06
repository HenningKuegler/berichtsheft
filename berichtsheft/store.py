"""
File based storage for the Berichtsheft data.

All data (profile, departments, reports) lives in a single JSON file. The file
can be placed in a shared/synced folder (network drive, Nextcloud, Dropbox,
OneDrive, ...) so that several clients can work with the same data.

Concurrency strategy:

* Every write is a short *read-modify-write transaction*: a lock file is
  acquired, the data file is re-read from disk, the change is applied to that
  fresh data and the result is written atomically (temp file + rename). Changes
  made by other clients in the meantime are therefore never overwritten.
* Every record carries a revision counter (`rev`). Clients send the revision
  they based an edit on; if the record was changed elsewhere in the meantime,
  the edit is rejected with a conflict that the user can resolve.
* Records that are removed for good leave a tombstone, so that merging an
  older copy of the file (for example a sync conflict copy) does not bring
  them back.
"""

from __future__ import annotations

import copy
import json
import os
import random
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

FORMAT_ID = "bapp-berichtsheft"
SCHEMA_VERSION = 1

COLLECTIONS = ("reports", "departments")


class StoreError(Exception):
    """Base class for errors of the data store."""


class InvalidFileError(StoreError):
    """The file is not a valid Berichtsheft data file."""


class LockTimeoutError(StoreError):
    """The lock on the data file could not be acquired in time."""


class NotFoundError(StoreError):
    """The requested record does not exist."""


class ConflictError(StoreError):
    """A record was modified by another client since the edit started."""

    def __init__(self, current: dict):
        super().__init__("Der Datensatz wurde inzwischen von einem anderen Client geändert.")
        self.current = current


def now_iso() -> str:
    """Return the current UTC time as an ISO 8601 string (sortable)."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_id() -> str:
    return str(uuid.uuid4())


def default_profile() -> dict:
    return {
        "first_name": "",
        "last_name": "",
        "start_date": None,
        "interval": "weekly",
        "apply_signature": False,
        "signature": None,  # data URL of the signature image
        "signature_place": "",
        "signature_scale": 100,  # percent
        "signature_rotation": 0,  # degrees, clockwise
        "signature_offset_x": 0,  # mm, to the right
        "signature_offset_y": 0,  # mm, upwards
        "pdf_mode": "a4",
        "updated_at": now_iso(),
    }


def empty_data() -> dict:
    ts = now_iso()
    return {
        "format": FORMAT_ID,
        "schema_version": SCHEMA_VERSION,
        "revision": 0,
        "created_at": ts,
        "updated_at": ts,
        "last_writer": None,
        "profile": default_profile(),
        "departments": [],
        "reports": [],
        "tombstones": {},
    }


def normalize(data: Any) -> dict:
    """Validate the loaded JSON and fill in missing keys (forward compatible)."""
    if not isinstance(data, dict) or data.get("format") != FORMAT_ID:
        raise InvalidFileError("Die Datei ist keine gültige Berichtsheft-Datei.")
    if int(data.get("schema_version", 1)) > SCHEMA_VERSION:
        raise InvalidFileError(
            "Die Datei wurde mit einer neueren Version der Anwendung erstellt. Bitte die Anwendung aktualisieren."
        )
    base = empty_data()
    for key, value in base.items():
        if key not in data:
            data[key] = value
    profile = default_profile()
    profile.update(data.get("profile") or {})
    data["profile"] = profile
    for coll in COLLECTIONS:
        if not isinstance(data.get(coll), list):
            data[coll] = []
    if not isinstance(data.get("tombstones"), dict):
        data["tombstones"] = {}
    return data


class FileLock:
    """
    A simple cross-platform lock based on exclusively creating a lock file next
    to the data file. Works across processes and across machines on a shared
    folder. Locks older than `stale_after` seconds are considered abandoned.
    """

    def __init__(self, path: Path, timeout: float = 15.0, stale_after: float = 20.0):
        self.lock_path = path.with_name(path.name + ".lock")
        self.timeout = timeout
        self.stale_after = stale_after

    def acquire(self) -> None:
        deadline = time.monotonic() + self.timeout
        info = json.dumps({"host": socket.gethostname(), "pid": os.getpid(), "time": now_iso()}).encode()
        while True:
            try:
                fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    age = time.time() - os.path.getmtime(self.lock_path)
                except OSError:
                    continue  # lock vanished in the meantime -> retry immediately
                if age > self.stale_after:
                    try:
                        os.remove(self.lock_path)
                    except OSError:
                        pass
                    continue
                if time.monotonic() > deadline:
                    raise LockTimeoutError(
                        "Die Datei ist gerade durch einen anderen Client gesperrt. Bitte später erneut versuchen."
                    )
                time.sleep(0.05 + random.random() * 0.1)
            except PermissionError:
                # Windows can raise this while another client deletes the lock.
                if time.monotonic() > deadline:
                    raise LockTimeoutError("Die Sperrdatei konnte nicht angelegt werden.")
                time.sleep(0.1)
            else:
                try:
                    os.write(fd, info)
                finally:
                    os.close(fd)
                return

    def release(self) -> None:
        try:
            os.remove(self.lock_path)
        except OSError:
            pass

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


def _retry(func: Callable, attempts: int = 8, delay: float = 0.1):
    """
    Retry an OS operation that may fail temporarily on Windows (e.g. while a
    sync client or virus scanner holds the file open).
    """
    for i in range(attempts):
        try:
            return func()
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(delay * (i + 1))


def read_data_file(path: Path) -> dict:
    def _read():
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    raw = _retry(_read)
    if not raw.strip():
        raise InvalidFileError("Die Datei ist leer.")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise InvalidFileError(f"Die Datei enthält kein gültiges JSON: {e}") from e
    return normalize(data)


def write_data_file(path: Path, data: dict) -> None:
    """Write the data atomically: write a temp file, then replace the target."""
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        _retry(lambda: os.replace(tmp, path), attempts=15)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


class DataStore:
    """Access to one Berichtsheft data file."""

    def __init__(self, path: str | os.PathLike, writer: str = ""):
        self.path = Path(path).resolve()
        self.writer = writer or socket.gethostname()
        self._mutex = threading.RLock()
        self._data: dict | None = None
        self._sig: tuple | None = None
        self._listeners: list[Callable[[dict], None]] = []
        # Load once to validate the file:
        self.data()

    @classmethod
    def create(cls, path: str | os.PathLike, writer: str = "", overwrite: bool = False) -> "DataStore":
        path = Path(path).resolve()
        if path.exists() and not overwrite:
            raise StoreError("Die Datei existiert bereits.")
        if not path.parent.is_dir():
            raise StoreError("Der Ordner existiert nicht.")
        write_data_file(path, empty_data())
        return cls(path, writer=writer)

    def add_write_listener(self, func: Callable[[dict], None]) -> None:
        """Register a callable that is called (with the old data) before every write."""
        self._listeners.append(func)

    def _stat_sig(self) -> tuple:
        st = os.stat(self.path)
        return (st.st_mtime_ns, st.st_size)

    def data(self) -> dict:
        """Return the current data, re-reading the file if it changed on disk."""
        with self._mutex:
            sig = self._stat_sig()
            if self._data is None or sig != self._sig:
                self._data = read_data_file(self.path)
                self._sig = sig
            return self._data

    def snapshot(self) -> dict:
        return copy.deepcopy(self.data())

    @property
    def revision(self) -> int:
        return self.data()["revision"]

    def transaction(self, func: Callable[[dict], Any]) -> Any:
        """
        Run `func` on the freshly loaded data under the file lock and write the
        result. If `func` raises, nothing is written.
        """
        with self._mutex, FileLock(self.path):
            data = read_data_file(self.path)
            before = copy.deepcopy(data)
            result = func(data)
            for listener in self._listeners:
                try:
                    listener(before)
                except Exception:  # pragma: no cover - backups must never block writes
                    pass
            data["revision"] = int(data.get("revision", 0)) + 1
            data["updated_at"] = now_iso()
            data["last_writer"] = self.writer
            write_data_file(self.path, data)
            self._data = data
            self._sig = self._stat_sig()
            return result


################################################################################
# Record operations. These are applied to a data dict inside a transaction.
################################################################################


def find(data: dict, coll: str, record_id: str) -> dict:
    for rec in data[coll]:
        if rec.get("id") == record_id:
            return rec
    raise NotFoundError("Der Datensatz wurde nicht gefunden (evtl. auf einem anderen Client gelöscht).")


def create_record(data: dict, coll: str, fields: dict) -> dict:
    ts = now_iso()
    rec = {
        **fields,
        "id": fields.get("id") or new_id(),
        "rev": 1,
        "created_at": ts,
        "updated_at": ts,
        "deleted_at": fields.get("deleted_at"),
    }
    data[coll].append(rec)
    return rec


def update_record(
    data: dict, coll: str, record_id: str, fields: dict, base_rev: int | None = None, force: bool = False
) -> dict:
    rec = find(data, coll, record_id)
    if base_rev is not None and not force and int(rec.get("rev", 0)) != int(base_rev):
        raise ConflictError(copy.deepcopy(rec))
    protected = {"id", "rev", "created_at", "updated_at", "deleted_at"}
    rec.update({k: v for k, v in fields.items() if k not in protected})
    touch(rec)
    return rec


def touch(rec: dict) -> None:
    rec["rev"] = int(rec.get("rev", 0)) + 1
    rec["updated_at"] = now_iso()


def soft_delete(data: dict, coll: str, record_id: str) -> dict:
    rec = find(data, coll, record_id)
    rec["deleted_at"] = now_iso()
    touch(rec)
    return rec


def restore(data: dict, coll: str, record_id: str) -> dict:
    rec = find(data, coll, record_id)
    rec["deleted_at"] = None
    touch(rec)
    return rec


def hard_delete(data: dict, coll: str, record_id: str) -> None:
    rec = find(data, coll, record_id)
    data[coll].remove(rec)
    data["tombstones"][record_id] = now_iso()
    if coll == "departments":
        # Equivalent of on_delete=SET_NULL
        for report in data["reports"]:
            if report.get("department_id") == record_id:
                report["department_id"] = None
                touch(report)


def empty_trash(data: dict) -> int:
    count = 0
    for coll in COLLECTIONS:
        for rec in [r for r in data[coll] if r.get("deleted_at")]:
            hard_delete(data, coll, rec["id"])
            count += 1
    return count


def merge(target: dict, other: dict) -> dict:
    """
    Merge the data of another Berichtsheft file (e.g. a sync conflict copy)
    into `target`. The most recently changed version of each record wins;
    records that were deleted for good stay deleted.
    """
    other = normalize(copy.deepcopy(other))
    stats = {"added": 0, "updated": 0, "removed": 0}
    tombstones = target["tombstones"]
    for rid, ts in other["tombstones"].items():
        if rid not in tombstones or ts > tombstones[rid]:
            tombstones[rid] = ts
    for coll in COLLECTIONS:
        by_id = {r["id"]: r for r in target[coll]}
        for rec in other[coll]:
            rid = rec.get("id")
            if not rid or rid in tombstones:
                continue
            cur = by_id.get(rid)
            if cur is None:
                target[coll].append(rec)
                by_id[rid] = rec
                stats["added"] += 1
            elif rec.get("updated_at", "") > cur.get("updated_at", ""):
                cur.clear()
                cur.update(rec)
                stats["updated"] += 1
        before = len(target[coll])
        target[coll] = [r for r in target[coll] if r.get("id") not in tombstones]
        stats["removed"] += before - len(target[coll])
    if other["profile"].get("updated_at", "") > target["profile"].get("updated_at", ""):
        target["profile"] = other["profile"]
        stats["profile"] = True
    return stats
