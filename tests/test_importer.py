"""
Tests for the import from the old Django bApp. The SQLite schema below is the
exact schema created by the old app's migrations (0001-0008).
"""

import io
import json
import sqlite3

import pytest
from PIL import Image

from berichtsheft import importer, store

LEGACY_SCHEMA = """
CREATE TABLE "web_user" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT, "password" varchar(128) NOT NULL, "last_login" datetime NULL, "is_superuser" bool NOT NULL, "username" varchar(150) NOT NULL UNIQUE, "first_name" varchar(150) NOT NULL, "last_name" varchar(150) NOT NULL, "email" varchar(254) NOT NULL, "is_staff" bool NOT NULL, "is_active" bool NOT NULL, "date_joined" datetime NOT NULL);
CREATE TABLE "web_abteilung" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT, "name" varchar NOT NULL, "deleted_at" datetime NULL, "restored_at" datetime NULL, "transaction_id" char(32) NULL, "user_id" bigint NOT NULL REFERENCES "web_user" ("id") DEFERRABLE INITIALLY DEFERRED);
CREATE TABLE "web_nachweis" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT, "betrieb" text NOT NULL, "schule" text NOT NULL, "nummer" smallint unsigned NOT NULL CHECK ("nummer" >= 0), "ausbildungswoche" smallint unsigned NOT NULL CHECK ("ausbildungswoche" >= 0), "jahr" smallint unsigned NOT NULL CHECK ("jahr" >= 0), "kalenderwoche" smallint unsigned NOT NULL CHECK ("kalenderwoche" >= 0), "datum_start" date NOT NULL, "datum_ende" date NOT NULL, "fertig" bool NOT NULL, "eingereicht_bei" varchar(100) NOT NULL, "unterschrieben" bool NOT NULL, "user_id" bigint NOT NULL REFERENCES "web_user" ("id") DEFERRABLE INITIALLY DEFERRED, "deleted_at" datetime NULL, "restored_at" datetime NULL, "transaction_id" char(32) NULL, "abteilung_id" bigint NULL REFERENCES "web_abteilung" ("id") DEFERRABLE INITIALLY DEFERRED);
CREATE TABLE "web_userprofile" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT, "start_date" date NULL, "user_id" bigint NOT NULL UNIQUE REFERENCES "web_user" ("id") DEFERRABLE INITIALLY DEFERRED, "interval" varchar(10) NOT NULL, "apply_signature" bool NOT NULL, "signature" varchar(100) NULL, "signature_place" varchar(100) NOT NULL);
"""


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (120, 40), (0, 0, 255, 255)).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def legacy_db(tmp_path):
    """An old installation: <root>/db/db.sqlite3 and <root>/media/user_1/signatur.png"""
    (tmp_path / "db").mkdir()
    (tmp_path / "media" / "user_1").mkdir(parents=True)
    (tmp_path / "media" / "user_1" / "signatur.png").write_bytes(_png())
    path = tmp_path / "db" / "db.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript(LEGACY_SCHEMA)
    user = "INSERT INTO web_user VALUES (?, 'x', NULL, 0, ?, ?, ?, '', 0, 1, '2024-01-01 00:00:00')"
    conn.execute(user, (1, "azubi1", "Erika", "Mustermann"))
    conn.execute(user, (2, "azubi2", "Max", "Müller"))
    conn.execute("INSERT INTO web_userprofile VALUES (1, '2024-08-01', 1, 'weekly', 1, 'user_1/signatur.png', 'Unna')")
    conn.execute("INSERT INTO web_abteilung VALUES (1, 'IT-Service', NULL, NULL, NULL, 1)")
    conn.execute("INSERT INTO web_abteilung VALUES (2, 'Alt', '2024-09-01 10:00:00', NULL, NULL, 1)")
    conn.execute("INSERT INTO web_abteilung VALUES (3, 'Fremd', NULL, NULL, NULL, 2)")
    rep = "INSERT INTO web_nachweis VALUES (?, ?, 'Schule', ?, ?, 2024, 32, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)"
    conn.execute(rep, (1, "Tätigkeit äöü", 1, 1, "2024-08-05", "2024-08-09", 1, "Herr Schmidt", 1, 1, None, 1))
    conn.execute(rep, (2, "gelöscht", 2, 2, "2024-08-12", "2024-08-16", 0, "", 0, 1, "2024-09-01 10:00:00", None))
    conn.execute(rep, (3, "anderer user", 1, 1, "2025-01-06", "2025-01-06", 0, "", 0, 2, None, 3))
    conn.commit()
    conn.close()
    return path


def test_sqlite_summary(legacy_db):
    legacy = importer.load(legacy_db)
    assert legacy.kind == "sqlite"
    users = {u["username"]: u for u in legacy.summary()}
    assert users["azubi1"]["reports"] == 1 and users["azubi1"]["reports_deleted"] == 1
    assert users["azubi1"]["has_signature"]
    assert users["azubi2"]["name"] == "Max Müller"


def test_sqlite_import(legacy_db):
    data = store.empty_data()
    stats = importer.import_user(data, importer.load(legacy_db), 1)
    assert stats["reports"] == 2 and stats["departments"] == 2 and stats.get("signature")
    by_nr = {r["nummer"]: r for r in data["reports"]}
    r1 = by_nr[1]
    assert r1["betrieb"] == "Tätigkeit äöü"
    assert r1["fertig"] is True and r1["unterschrieben"] is True and r1["eingereicht_bei"] == "Herr Schmidt"
    assert r1["datum_start"] == "2024-08-05" and r1["deleted_at"] is None
    assert next(d for d in data["departments"] if d["id"] == r1["department_id"])["name"] == "IT-Service"
    assert by_nr[2]["deleted_at"]  # trashed stays trashed
    p = data["profile"]
    assert (p["first_name"], p["last_name"], p["start_date"], p["interval"]) == ("Erika", "Mustermann", "2024-08-01", "weekly")
    assert p["apply_signature"] is True and p["signature_place"] == "Unna"
    assert p["signature"].startswith("data:image/png;base64,")


def test_import_is_idempotent_and_options(legacy_db):
    legacy = importer.load(legacy_db)
    data = store.empty_data()
    importer.import_user(data, legacy, 1, include_deleted=False, import_profile=False)
    assert len(data["reports"]) == 1
    assert data["profile"]["first_name"] == ""
    stats = importer.import_user(data, legacy, "1")  # user id as string (from JSON)
    assert stats["reports"] == 1 and stats["reports_skipped"] == 1
    assert len(data["reports"]) == 2


def _dump(legacy_db_path):
    """Build a dumpdata-like fixture (same structure as `manage.py dumpdata`)."""
    return [
        {"model": "web.user", "pk": 1, "fields": {"username": "azubi1", "first_name": "Erika", "last_name": "Mustermann"}},
        {
            "model": "web.userprofile",
            "pk": 1,
            "fields": {
                "user": 1,
                "start_date": "2024-08-01",
                "interval": "weekly",
                "apply_signature": True,
                "signature": "user_1/signatur.png",
                "signature_place": "Unna",
            },
        },
        {"model": "web.abteilung", "pk": 1, "fields": {"deleted_at": None, "name": "IT-Service", "user": 1}},
        {
            "model": "web.nachweis",
            "pk": 1,
            "fields": {
                "deleted_at": None,
                "betrieb": "Tätigkeit äöü",
                "schule": "Schule",
                "nummer": 1,
                "ausbildungswoche": 1,
                "jahr": 2024,
                "kalenderwoche": 32,
                "datum_start": "2024-08-05",
                "datum_ende": "2024-08-09",
                "abteilung": 1,
                "fertig": True,
                "eingereicht_bei": "Herr Schmidt",
                "unterschrieben": True,
                "user": 1,
            },
        },
    ]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "cp1252"])
def test_json_dump_import(tmp_path, legacy_db, encoding):
    # place the dump in the old project root, next to media/
    path = legacy_db.parent.parent / "backup.json"
    path.write_bytes(json.dumps(_dump(legacy_db), ensure_ascii=False, indent=2).encode(encoding))
    legacy = importer.load(path)
    assert legacy.kind == "json"
    data = store.empty_data()
    stats = importer.import_user(data, legacy, 1)
    assert stats["reports"] == 1 and stats.get("signature")
    assert data["reports"][0]["betrieb"] == "Tätigkeit äöü"
    assert data["departments"][0]["name"] == "IT-Service"


def test_rejects_new_format_and_garbage(tmp_path):
    new = tmp_path / "new.json"
    new.write_text(json.dumps(store.empty_data()), encoding="utf-8")
    with pytest.raises(importer.ImportError_, match="zusammenführen"):
        importer.load(new)
    garbage = tmp_path / "x.bin"
    garbage.write_bytes(b"\x00\x01garbage")
    with pytest.raises(importer.ImportError_):
        importer.load(garbage)
