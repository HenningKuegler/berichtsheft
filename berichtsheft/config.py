"""Per-machine settings (last opened data file, recent files, backups)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import sys
import uuid
from datetime import date
from pathlib import Path

APP_DIR_NAME = "bApp-Berichtsheft"


def config_dir() -> Path:
    override = os.environ.get("BAPP_CONFIG_DIR")
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / APP_DIR_NAME
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / APP_DIR_NAME
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP_DIR_NAME.lower()
    base.mkdir(parents=True, exist_ok=True)
    return base


def documents_dir() -> Path:
    for candidate in (Path.home() / "Documents", Path.home() / "Dokumente"):
        if candidate.is_dir():
            return candidate
    return Path.home()


class Config:
    def __init__(self, path: Path | None = None):
        self.path = path or config_dir() / "config.json"
        self.values = {"data_file": None, "recent": [], "client_id": None}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                self.values.update(json.load(f))
        except (OSError, json.JSONDecodeError):
            pass
        if not self.values.get("client_id"):
            self.values["client_id"] = uuid.uuid4().hex[:12]
            self.save()

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.values, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    @property
    def data_file(self) -> str | None:
        return self.values.get("data_file")

    @property
    def writer_name(self) -> str:
        return f"{socket.gethostname()} ({self.values['client_id'][:6]})"

    def set_data_file(self, path: str | None) -> None:
        self.values["data_file"] = path
        if path:
            recent = [p for p in self.values.get("recent", []) if os.path.normcase(p) != os.path.normcase(path)]
            self.values["recent"] = [path, *recent][:8]
        self.save()

    def recent(self) -> list[dict]:
        result = []
        for p in self.values.get("recent", []):
            result.append({"path": p, "name": os.path.basename(p), "exists": os.path.isfile(p)})
        return result

    def remove_recent(self, path: str) -> None:
        self.values["recent"] = [p for p in self.values.get("recent", []) if p != path]
        self.save()


class BackupManager:
    """
    Keep a local daily backup of the data file (outside of the synced folder),
    written before the first change of each day. The last `keep` backups per
    data file are kept.
    """

    def __init__(self, keep: int = 14):
        self.keep = keep
        self._done: set[tuple[str, str]] = set()

    def backup_dir(self) -> Path:
        d = config_dir() / "backups"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def maybe_backup(self, data_file: Path) -> None:
        today = date.today().isoformat()
        key = (str(data_file), today)
        if key in self._done:
            return
        self._done.add(key)
        stem = data_file.stem.replace(" ", "_")
        tag = hashlib.sha1(os.path.normcase(str(data_file)).encode()).hexdigest()[:6]
        target = self.backup_dir() / f"{stem}-{tag}-{today}.json"
        if target.exists():
            return
        try:
            shutil.copy2(data_file, target)
        except OSError:
            return
        backups = sorted(self.backup_dir().glob(f"{stem}-{tag}-*.json"))
        for old in backups[: -self.keep]:
            try:
                old.unlink()
            except OSError:
                pass
