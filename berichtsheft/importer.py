"""
Import data from the old Django based bApp.

Supported sources:

* the SQLite database of the old application (``db/db.sqlite3``)
* a JSON dump created with ``manage.py dumpdata`` (the documented backup
  format of the old application, e.g. ``backup.json``)

The old application had several users; the user to import is selected by the
caller. Imported records remember their origin (``legacy_id``), so running the
import a second time does not create duplicates.
"""

from __future__ import annotations

import base64
import io
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from berichtsheft import store
from berichtsheft.logic import parse_date


class ImportError_(Exception):
    pass


@dataclass
class LegacyData:
    source: Path
    kind: str
    users: dict = field(default_factory=dict)  # id -> {username, first_name, last_name}
    profiles: dict = field(default_factory=dict)  # user id -> profile fields
    departments: list = field(default_factory=list)
    reports: list = field(default_factory=list)

    def summary(self) -> list[dict]:
        result = []
        for uid, user in sorted(self.users.items()):
            result.append(
                {
                    "id": uid,
                    "username": user.get("username", ""),
                    "name": " ".join(p for p in (user.get("first_name"), user.get("last_name")) if p),
                    "reports": sum(1 for r in self.reports if r["user"] == uid and not r.get("deleted_at")),
                    "reports_deleted": sum(1 for r in self.reports if r["user"] == uid and r.get("deleted_at")),
                    "departments": sum(1 for d in self.departments if d.get("user") in (uid, None)),
                    "has_signature": bool(self.profiles.get(uid, {}).get("signature")),
                }
            )
        return result


def detect_kind(path: Path) -> str:
    with open(path, "rb") as f:
        head = f.read(16)
    if head.startswith(b"SQLite format 3"):
        return "sqlite"
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):  # UTF-16 (e.g. PowerShell redirect)
        head = head.decode("utf-16", errors="ignore").encode("utf-8")
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith((b"[", b"{")):
        return "json"
    raise ImportError_("Unbekanntes Dateiformat. Erwartet wird die SQLite-Datenbank oder ein JSON-Dump der alten App.")


def load(path: str | Path) -> LegacyData:
    path = Path(path)
    if not path.is_file():
        raise ImportError_("Die Datei wurde nicht gefunden.")
    kind = detect_kind(path)
    data = LegacyData(source=path, kind=kind)
    if kind == "sqlite":
        _load_sqlite(path, data)
    else:
        _load_json(path, data)
    if not data.users:
        # Very old databases / partial dumps: create a pseudo user for orphans.
        uids = {r["user"] for r in data.reports}
        for uid in uids:
            data.users[uid] = {"username": f"Benutzer {uid}", "first_name": "", "last_name": ""}
    if not data.users:
        raise ImportError_("In der Datei wurden keine Benutzer oder Nachweise gefunden.")
    return data


def decode_text(raw: bytes) -> str:
    """
    Decode a text file of unknown encoding. `dumpdata` output on Windows may be
    UTF-16 (PowerShell redirect) or in the ANSI code page (cp1252).
    """
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _load_json(path: Path, data: LegacyData) -> None:
    try:
        raw = json.loads(decode_text(path.read_bytes()))
    except (UnicodeError, json.JSONDecodeError) as e:
        raise ImportError_(f"Die JSON-Datei konnte nicht gelesen werden: {e}") from e
    if isinstance(raw, dict) and raw.get("format") == store.FORMAT_ID:
        raise ImportError_(
            "Das ist bereits eine Datei der neuen App. Bitte stattdessen 'Andere Berichtsheft-Datei zusammenführen' nutzen."
        )
    if not isinstance(raw, list):
        raise ImportError_("Die JSON-Datei hat nicht das Format von 'manage.py dumpdata'.")
    for obj in raw:
        if not isinstance(obj, dict):
            continue
        model = str(obj.get("model", "")).lower()
        pk = obj.get("pk")
        fields = obj.get("fields") or {}
        if model == "web.user":
            data.users[pk] = {
                "username": fields.get("username", ""),
                "first_name": fields.get("first_name", ""),
                "last_name": fields.get("last_name", ""),
            }
        elif model == "web.userprofile":
            data.profiles[fields.get("user")] = dict(fields)
        elif model == "web.abteilung":
            data.departments.append(
                {"pk": pk, "name": fields.get("name", ""), "user": fields.get("user"), "deleted_at": fields.get("deleted_at")}
            )
        elif model == "web.nachweis":
            data.reports.append({**fields, "pk": pk, "abteilung": fields.get("abteilung")})


def _rows(conn: sqlite3.Connection, table: str) -> list[dict]:
    exists = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    if not exists:
        return []
    return [dict(r) for r in conn.execute(f'SELECT * FROM "{table}"')]


def _load_sqlite(path: Path, data: LegacyData) -> None:
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as e:  # pragma: no cover
        raise ImportError_(f"Die Datenbank konnte nicht geöffnet werden: {e}") from e
    conn.row_factory = sqlite3.Row
    try:
        if not _rows(conn, "web_nachweis") and not _rows(conn, "web_user"):
            raise ImportError_("Die Datenbank enthält keine Tabellen der alten bApp.")
        for row in _rows(conn, "web_user"):
            data.users[row["id"]] = {
                "username": row.get("username", ""),
                "first_name": row.get("first_name", ""),
                "last_name": row.get("last_name", ""),
            }
        for row in _rows(conn, "web_userprofile"):
            data.profiles[row.get("user_id")] = row
        for row in _rows(conn, "web_abteilung"):
            data.departments.append(
                {"pk": row["id"], "name": row.get("name", ""), "user": row.get("user_id"), "deleted_at": row.get("deleted_at")}
            )
        for row in _rows(conn, "web_nachweis"):
            data.reports.append({**row, "pk": row["id"], "user": row.get("user_id"), "abteilung": row.get("abteilung_id")})
    except sqlite3.Error as e:
        raise ImportError_(f"Fehler beim Lesen der Datenbank: {e}") from e
    finally:
        conn.close()


def _find_signature(legacy: LegacyData, rel_path: str) -> bytes | None:
    """Look for the signature image in the media folder of the old app."""
    if not rel_path:
        return None
    src = legacy.source.resolve().parent
    candidates = [src / "media", src.parent / "media", src.parent.parent / "media", src]
    for base in candidates:
        p = base / rel_path
        if p.is_file():
            try:
                return p.read_bytes()
            except OSError:
                return None
    return None


def image_to_data_url(raw: bytes, max_size: int = 800) -> str:
    """Normalize an image to a (downscaled) PNG data URL."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
            if img.mode not in ("RGB", "RGBA", "L", "LA"):
                img = img.convert("RGBA")
            img.thumbnail((max_size, max_size))
            out = io.BytesIO()
            img.save(out, format="PNG", optimize=True)
    except Exception as e:
        raise ImportError_("Das Bild konnte nicht gelesen werden.") from e
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def _bool(value) -> bool:
    if isinstance(value, str):
        return value.lower() in ("1", "true", "t", "yes")
    return bool(value)


def _int(value, default=0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _date(value) -> str | None:
    try:
        d = parse_date(value)
    except ValueError:
        return None
    return d.isoformat() if d else None


def import_user(
    data: dict,
    legacy: LegacyData,
    user_id,
    include_deleted: bool = True,
    import_profile: bool = True,
) -> dict:
    """Import the data of one legacy user into the (new) data dict."""
    if user_id not in legacy.users:
        # JSON keys may arrive as strings:
        matches = [u for u in legacy.users if str(u) == str(user_id)]
        if not matches:
            raise ImportError_("Unbekannter Benutzer.")
        user_id = matches[0]
    stats = {"reports": 0, "reports_skipped": 0, "departments": 0, "departments_reused": 0, "profile": False}
    prefix = f"legacy:{user_id}:"

    # Departments --------------------------------------------------------------
    dep_map = {}
    existing_by_legacy = {d.get("legacy_id"): d for d in data["departments"] if d.get("legacy_id")}
    existing_by_name = {d["name"].strip().lower(): d for d in data["departments"] if not d.get("deleted_at")}
    for dep in legacy.departments:
        if dep.get("user") not in (user_id, None):
            continue
        if dep.get("deleted_at") and not include_deleted:
            continue
        legacy_id = f"{prefix}dep:{dep['pk']}"
        match = existing_by_legacy.get(legacy_id) or existing_by_name.get(str(dep["name"]).strip().lower())
        if match:
            dep_map[dep["pk"]] = match["id"]
            stats["departments_reused"] += 1
            continue
        rec = store.create_record(
            data,
            "departments",
            {
                "name": str(dep["name"]),
                "legacy_id": legacy_id,
                "deleted_at": store.now_iso() if dep.get("deleted_at") else None,
            },
        )
        dep_map[dep["pk"]] = rec["id"]
        existing_by_name.setdefault(rec["name"].strip().lower(), rec)
        stats["departments"] += 1

    # Reports ------------------------------------------------------------------
    existing_reports = {r.get("legacy_id") for r in data["reports"] if r.get("legacy_id")}
    for rep in sorted(legacy.reports, key=lambda r: (str(r.get("datum_start")), _int(r.get("nummer")))):
        if rep.get("user") != user_id:
            continue
        if rep.get("deleted_at") and not include_deleted:
            continue
        legacy_id = f"{prefix}rep:{rep['pk']}"
        if legacy_id in existing_reports:
            stats["reports_skipped"] += 1
            continue
        start = _date(rep.get("datum_start"))
        store.create_record(
            data,
            "reports",
            {
                "nummer": _int(rep.get("nummer")),
                "ausbildungswoche": _int(rep.get("ausbildungswoche")),
                "jahr": _int(rep.get("jahr")),
                "kalenderwoche": _int(rep.get("kalenderwoche")),
                "datum_start": start,
                "datum_ende": _date(rep.get("datum_ende")) or start,
                "department_id": dep_map.get(rep.get("abteilung")),
                "betrieb": str(rep.get("betrieb") or ""),
                "schule": str(rep.get("schule") or ""),
                "fertig": _bool(rep.get("fertig")),
                "eingereicht_bei": str(rep.get("eingereicht_bei") or ""),
                "unterschrieben": _bool(rep.get("unterschrieben")),
                "legacy_id": legacy_id,
                "deleted_at": store.now_iso() if rep.get("deleted_at") else None,
            },
        )
        stats["reports"] += 1

    # Profile ------------------------------------------------------------------
    if import_profile:
        profile = data["profile"]
        user = legacy.users[user_id]
        legacy_profile = legacy.profiles.get(user_id) or {}
        updates = {
            "first_name": user.get("first_name") or "",
            "last_name": user.get("last_name") or "",
            "start_date": _date(legacy_profile.get("start_date")),
            "interval": legacy_profile.get("interval") or None,
            "signature_place": legacy_profile.get("signature_place") or "",
        }
        for key, value in updates.items():
            if value:
                profile[key] = value
        if "apply_signature" in legacy_profile:
            profile["apply_signature"] = _bool(legacy_profile["apply_signature"])
        raw = _find_signature(legacy, legacy_profile.get("signature") or "")
        if raw:
            try:
                profile["signature"] = image_to_data_url(raw)
                stats["signature"] = True
            except ImportError_:
                pass
        elif legacy_profile.get("signature"):
            stats["signature_missing"] = True
        profile["updated_at"] = store.now_iso()
        stats["profile"] = True
    return stats
