"""The local HTTP backend (JSON API + static single page frontend)."""

from __future__ import annotations

import io
import json
import os
import re
import string
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import date
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

from berichtsheft import __version__, importer, logic, pdf, store
from berichtsheft.config import BackupManager, Config, documents_dir

STATIC_DIR = Path(__file__).parent / "static"
APP_ID = "bapp-berichtsheft"


class NoFileError(Exception):
    pass


class State:
    """Mutable application state shared by all requests."""

    def __init__(self, config: Config):
        self.config = config
        self.store: store.DataStore | None = None
        self.store_error: str | None = None
        self.backups = BackupManager()
        self.imports: dict[str, tuple[importer.LegacyData, str | None]] = {}
        self.shutdown_callback = None
        self._conflicts_cache: tuple[float, list] = (0.0, [])
        self.lock = threading.RLock()

    def open(self, path: str, create: bool = False, overwrite: bool = False) -> store.DataStore:
        path = os.path.abspath(os.path.expanduser(path.strip().strip('"')))
        if create:
            if not path.lower().endswith(".json"):
                path += ".json"
            s = store.DataStore.create(path, writer=self.config.writer_name, overwrite=overwrite)
        else:
            if not os.path.isfile(path):
                raise store.StoreError("Die Datei wurde nicht gefunden.")
            s = store.DataStore(path, writer=self.config.writer_name)
        s.add_write_listener(lambda _before, p=s.path: self.backups.maybe_backup(p))
        with self.lock:
            self.store = s
            self.store_error = None
            self._conflicts_cache = (0.0, [])
        self.config.set_data_file(str(s.path))
        return s

    def close(self) -> None:
        with self.lock:
            self.store = None
        self.config.set_data_file(None)

    def get_store(self) -> store.DataStore:
        if self.store is None:
            raise NoFileError()
        return self.store

    def conflict_copies(self) -> list[dict]:
        """Find sync conflict copies of the data file (Dropbox, Nextcloud, Syncthing, ...)."""
        if self.store is None:
            return []
        ts, cached = self._conflicts_cache
        if time.monotonic() - ts < 30:
            return cached
        result = []
        path = self.store.path
        try:
            for entry in os.scandir(path.parent):
                name = entry.name
                if (
                    entry.is_file()
                    and name != path.name
                    and name.lower().startswith(path.stem.lower())
                    and name.lower().endswith(".json")
                    and re.search(r"conflict|konflikt", name, re.IGNORECASE)
                ):
                    result.append({"path": entry.path, "name": name})
        except OSError:
            pass
        self._conflicts_cache = (time.monotonic(), result)
        return result


def _json_body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _public_data(data: dict) -> dict:
    return {k: v for k, v in data.items() if k != "tombstones"}


def _pdf_response(content: bytes, filename: str, download: bool):
    return send_file(
        io.BytesIO(content),
        mimetype="application/pdf",
        as_attachment=download,
        download_name=filename,
        max_age=0,
    )


NATIVE_DIALOG_SCRIPT = r"""
import json, sys
import tkinter as tk
from tkinter import filedialog
mode, initial = sys.argv[1], sys.argv[2]
root = tk.Tk()
root.withdraw()
root.attributes("-topmost", True)
root.update()
kw = {"parent": root, "initialdir": initial or None}
if mode == "save":
    path = filedialog.asksaveasfilename(title="Neue Berichtsheft-Datei anlegen", defaultextension=".json",
        initialfile="berichtsheft.json", filetypes=[("Berichtsheft-Datei", "*.json"), ("Alle Dateien", "*.*")], **kw)
elif mode == "legacy":
    path = filedialog.askopenfilename(title="Daten der alten bApp auswählen",
        filetypes=[("Datenbank oder JSON-Dump", "*.sqlite3 *.sqlite *.db *.json"), ("Alle Dateien", "*.*")], **kw)
else:
    path = filedialog.askopenfilename(title="Berichtsheft-Datei öffnen",
        filetypes=[("Berichtsheft-Datei", "*.json"), ("Alle Dateien", "*.*")], **kw)
root.destroy()
print(json.dumps(path or ""))
"""


def native_dialog_available() -> bool:
    import importlib.util

    if importlib.util.find_spec("tkinter") is None:
        return False
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    return True


def create_app(config: Config, allowed_hosts: set[str] | None = None) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
    state = State(config)
    app.config["STATE"] = state

    if config.data_file and os.path.isfile(config.data_file):
        try:
            state.open(config.data_file)
        except store.StoreError as e:
            state.store_error = f"Die zuletzt verwendete Datei konnte nicht geöffnet werden: {e}"
    elif config.data_file:
        state.store_error = f"Die zuletzt verwendete Datei wurde nicht gefunden: {config.data_file}"

    # ------------------------------------------------------------------ security
    @app.before_request
    def guard():
        # Protect against DNS rebinding: only accept requests for localhost.
        if allowed_hosts is not None and request.host not in allowed_hosts:
            abort(403)
        # Require a custom header for API requests. Browsers do not send it
        # cross-origin without a CORS preflight (which we never allow), so other
        # websites cannot talk to this local API. PDF links (GET) are exempt.
        if request.path.startswith("/api/") and request.path != "/api/ping":
            is_pdf_get = request.method == "GET" and request.path.endswith("/pdf")
            if not is_pdf_get and request.headers.get("X-Bapp") != "1":
                abort(403)

    # ------------------------------------------------------------------ errors
    @app.errorhandler(NoFileError)
    def no_file(_e):
        return jsonify(error="no_file", message="Es ist keine Berichtsheft-Datei geöffnet."), 409

    @app.errorhandler(logic.ValidationError)
    def validation(e):
        return jsonify(error="validation", message="Bitte die markierten Felder prüfen.", errors=e.errors), 400

    @app.errorhandler(store.ConflictError)
    def conflict(e):
        return jsonify(error="conflict", message=str(e), current=e.current), 409

    @app.errorhandler(store.NotFoundError)
    def not_found(e):
        return jsonify(error="not_found", message=str(e)), 404

    @app.errorhandler(store.LockTimeoutError)
    def locked(e):
        return jsonify(error="locked", message=str(e)), 503

    @app.errorhandler(store.StoreError)
    def store_error(e):
        return jsonify(error="store", message=str(e)), 400

    @app.errorhandler(importer.ImportError_)
    def import_error(e):
        return jsonify(error="import", message=str(e)), 400

    @app.errorhandler(OSError)
    def os_error(e):
        return jsonify(
            error="file_unavailable",
            message=f"Auf die Datei kann nicht zugegriffen werden ({e.strerror or e}). "
            "Ist das Netzlaufwerk / der Sync-Ordner verfügbar?",
        ), 503

    # ------------------------------------------------------------------ frontend
    @app.get("/")
    def index():
        return send_from_directory(STATIC_DIR, "index.html", max_age=0)

    @app.get("/static/<path:filename>")
    def static_files(filename):
        return send_from_directory(STATIC_DIR, filename, max_age=0)

    # ------------------------------------------------------------------ status
    @app.get("/api/ping")
    def ping():
        return jsonify(app=APP_ID, version=__version__)

    @app.get("/api/status")
    def status():
        s = state.store
        if s is None:
            return jsonify(file=None, error=state.store_error, version=__version__)
        try:
            data = s.data()
        except FileNotFoundError:
            return jsonify(
                file=str(s.path),
                name=s.path.name,
                unavailable=True,
                error="Die Datei ist nicht (mehr) erreichbar. Ist das Laufwerk verbunden?",
                version=__version__,
            )
        return jsonify(
            file=str(s.path),
            name=s.path.name,
            revision=data["revision"],
            last_writer=data.get("last_writer"),
            updated_at=data.get("updated_at"),
            client=config.writer_name,
            conflict_copies=state.conflict_copies(),
            version=__version__,
        )

    @app.post("/api/shutdown")
    def shutdown():
        if state.shutdown_callback:
            threading.Timer(0.3, state.shutdown_callback).start()
        return jsonify(ok=True)

    # ------------------------------------------------------------------ setup / file selection
    @app.get("/api/setup/info")
    def setup_info():
        return jsonify(
            recent=config.recent(),
            documents=str(documents_dir()),
            native_dialog=native_dialog_available(),
            error=state.store_error,
            current=str(state.store.path) if state.store else None,
        )

    @app.post("/api/setup/open")
    def setup_open():
        body = _json_body()
        path = str(body.get("path") or "")
        if not path:
            raise store.StoreError("Bitte einen Dateipfad angeben.")
        s = state.open(path)
        return jsonify(file=str(s.path))

    @app.post("/api/setup/create")
    def setup_create():
        body = _json_body()
        path = str(body.get("path") or "")
        if not path:
            raise store.StoreError("Bitte einen Dateipfad angeben.")
        s = state.open(path, create=True, overwrite=bool(body.get("overwrite")))
        return jsonify(file=str(s.path))

    @app.post("/api/setup/close")
    def setup_close():
        state.close()
        return jsonify(ok=True)

    @app.post("/api/setup/forget")
    def setup_forget():
        config.remove_recent(str(_json_body().get("path") or ""))
        return jsonify(recent=config.recent())

    # ------------------------------------------------------------------ file system browser
    @app.get("/api/fs/list")
    def fs_list():
        raw = request.args.get("path") or str(documents_dir())
        path = Path(os.path.expanduser(raw))
        if path.is_file():
            path = path.parent
        if not path.is_dir():
            raise store.StoreError("Der Ordner existiert nicht.")
        dirs, files = [], []
        try:
            entries = list(os.scandir(path))
        except PermissionError:
            raise store.StoreError("Keine Berechtigung, diesen Ordner zu lesen.")
        for entry in entries:
            name = entry.name
            if name.startswith(".") or name.endswith((".lock", ".tmp")):
                continue
            try:
                if entry.is_dir():
                    dirs.append({"name": name, "path": entry.path})
                elif entry.is_file():
                    st = entry.stat()
                    files.append({"name": name, "path": entry.path, "size": st.st_size, "mtime": st.st_mtime})
            except OSError:
                continue
        dirs.sort(key=lambda e: e["name"].lower())
        files.sort(key=lambda e: e["name"].lower())
        parent = str(path.parent) if path.parent != path else None
        roots = []
        if sys.platform == "win32":
            roots = [f"{c}:\\" for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")]
        else:
            roots = ["/"]
        places = [{"name": "Persönlicher Ordner", "path": str(Path.home())}]
        for name, p in (("Dokumente", documents_dir()), ("Desktop", Path.home() / "Desktop")):
            if p.is_dir():
                places.append({"name": name, "path": str(p)})
        return jsonify(
            path=str(path.resolve()), parent=parent, dirs=dirs, files=files, roots=roots, places=places, sep=os.sep
        )

    @app.post("/api/fs/mkdir")
    def fs_mkdir():
        body = _json_body()
        parent = Path(str(body.get("path") or ""))
        name = str(body.get("name") or "").strip()
        if not name or any(c in name for c in '<>:"/\\|?*'):
            raise store.StoreError("Ungültiger Ordnername.")
        target = parent / name
        try:
            target.mkdir(parents=False, exist_ok=False)
        except FileExistsError:
            raise store.StoreError("Ein Ordner mit diesem Namen existiert bereits.")
        return jsonify(path=str(target))

    @app.post("/api/fs/native")
    def fs_native():
        if not native_dialog_available():
            return jsonify(error="unavailable", message="Systemdialog nicht verfügbar."), 501
        body = _json_body()
        mode = body.get("mode") if body.get("mode") in ("open", "save", "legacy") else "open"
        initial = str(body.get("initial") or "")
        if initial and not os.path.isdir(initial):
            initial = os.path.dirname(initial)
        try:
            proc = subprocess.run(
                [sys.executable, "-c", NATIVE_DIALOG_SCRIPT, mode, initial],
                capture_output=True,
                text=True,
                timeout=900,
            )
            path = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else ""
        except (subprocess.SubprocessError, json.JSONDecodeError, IndexError, OSError):
            return jsonify(error="unavailable", message="Systemdialog konnte nicht geöffnet werden."), 501
        return jsonify(path=os.path.normpath(path) if path else "")

    # ------------------------------------------------------------------ data
    @app.get("/api/data")
    def get_data():
        return jsonify(_public_data(state.get_store().data()))

    @app.get("/api/overview")
    def overview():
        data = state.get_store().data()
        today = date.today()
        current = logic.current_report(data, today)
        reports = sorted(logic.active(data["reports"]), key=logic.report_sort_key, reverse=True)
        recent = [r for r in reports if not current or r["id"] != current["id"]][:3]
        missing = [{"start": s.isoformat(), "end": e.isoformat()} for s, e in logic.missing_periods(data, today)]
        period = logic.period_for(today, data["profile"].get("interval"))
        return jsonify(
            current=current,
            current_period=[period[0].isoformat(), period[1].isoformat()] if period else None,
            recent=recent,
            missing=missing,
        )

    @app.get("/api/reports/defaults")
    def report_defaults():
        data = state.get_store().data()
        d = request.args.get("date")
        if d:
            try:
                initial = logic.defaults_for_date(data, logic.parse_date(d))
            except ValueError:
                raise logic.ValidationError({"date": "Ungültiges Datum"})
            base = logic.new_report_defaults(data)
            base.update(initial)
            return jsonify(base)
        return jsonify(logic.new_report_defaults(data))

    # Reports ------------------------------------------------------------------
    @app.post("/api/reports")
    def report_create():
        s = state.get_store()
        body = _json_body()

        def op(data):
            return store.create_record(data, "reports", logic.clean_report(body, data))

        return jsonify(s.transaction(op)), 201

    @app.put("/api/reports/<rid>")
    def report_update(rid):
        s = state.get_store()
        body = _json_body()

        def op(data):
            cleaned = logic.clean_report(body, data)
            return store.update_record(data, "reports", rid, cleaned, body.get("base_rev"), bool(body.get("force")))

        return jsonify(s.transaction(op))

    @app.post("/api/reports/<rid>/finish")
    def report_finish(rid):
        s = state.get_store()
        body = _json_body()

        def op(data):
            rec = store.find(data, "reports", rid)
            if body.get("eingereicht_bei"):
                rec["eingereicht_bei"] = str(body["eingereicht_bei"]).strip()[:100]
            rec["fertig"] = rec["unterschrieben"] = True
            store.touch(rec)
            return rec

        return jsonify(s.transaction(op))

    @app.post("/api/reports/bulk")
    def report_bulk():
        """Set status flags for several reports at once."""
        s = state.get_store()
        body = _json_body()
        ids = set(body.get("ids") or [])
        changes = {k: bool(v) for k, v in (body.get("set") or {}).items() if k in ("fertig", "unterschrieben")}
        if "eingereicht_bei" in (body.get("set") or {}):
            changes["eingereicht_bei"] = str(body["set"]["eingereicht_bei"] or "").strip()[:100]

        def op(data):
            n = 0
            for rec in data["reports"]:
                if rec["id"] in ids:
                    rec.update(changes)
                    store.touch(rec)
                    n += 1
            return n

        return jsonify(updated=s.transaction(op))

    # Departments --------------------------------------------------------------
    @app.post("/api/departments")
    def department_create():
        s = state.get_store()
        body = _json_body()

        def op(data):
            cleaned = logic.clean_department(body)
            for d in data["departments"]:
                if not d.get("deleted_at") and d["name"].strip().lower() == cleaned["name"].lower():
                    raise logic.ValidationError({"name": "Eine Abteilung mit diesem Namen existiert bereits."})
            return store.create_record(data, "departments", cleaned)

        return jsonify(s.transaction(op)), 201

    @app.put("/api/departments/<rid>")
    def department_update(rid):
        s = state.get_store()
        body = _json_body()

        def op(data):
            return store.update_record(
                data, "departments", rid, logic.clean_department(body), body.get("base_rev"), bool(body.get("force"))
            )

        return jsonify(s.transaction(op))

    # Shared: soft delete / restore / hard delete -------------------------------
    collections = {"reports": "reports", "departments": "departments"}

    @app.delete("/api/<coll>/<rid>")
    def record_delete(coll, rid):
        if coll not in collections:
            abort(404)
        rec = state.get_store().transaction(lambda data: store.soft_delete(data, coll, rid))
        return jsonify(rec)

    @app.post("/api/<coll>/<rid>/restore")
    def record_restore(coll, rid):
        if coll not in collections:
            abort(404)
        rec = state.get_store().transaction(lambda data: store.restore(data, coll, rid))
        return jsonify(rec)

    @app.delete("/api/<coll>/<rid>/hard")
    def record_hard_delete(coll, rid):
        if coll not in collections:
            abort(404)

        def op(data):
            rec = store.find(data, coll, rid)
            if not rec.get("deleted_at"):
                raise store.StoreError("Nur Einträge im Papierkorb können endgültig gelöscht werden.")
            store.hard_delete(data, coll, rid)

        state.get_store().transaction(op)
        return jsonify(ok=True)

    @app.post("/api/trash/empty")
    def trash_empty():
        n = state.get_store().transaction(store.empty_trash)
        return jsonify(deleted=n)

    # Profile ------------------------------------------------------------------
    @app.put("/api/profile")
    def profile_update():
        s = state.get_store()
        body = _json_body()

        def op(data):
            data["profile"].update(logic.clean_profile(body))
            data["profile"]["updated_at"] = store.now_iso()
            return data["profile"]

        return jsonify(s.transaction(op))

    @app.post("/api/profile/signature")
    def signature_upload():
        s = state.get_store()
        f = request.files.get("file")
        if not f:
            raise store.StoreError("Keine Datei hochgeladen.")
        data_url = importer.image_to_data_url(f.read())

        def op(data):
            data["profile"]["signature"] = data_url
            data["profile"]["updated_at"] = store.now_iso()
            return data["profile"]

        return jsonify(s.transaction(op))

    @app.delete("/api/profile/signature")
    def signature_delete():
        def op(data):
            data["profile"]["signature"] = None
            data["profile"]["updated_at"] = store.now_iso()
            return data["profile"]

        return jsonify(state.get_store().transaction(op))

    # ------------------------------------------------------------------ PDF
    def _mode(value) -> str:
        return value if value in logic.PDF_MODES else None

    @app.get("/api/reports/<rid>/pdf")
    def report_pdf(rid):
        data = state.get_store().data()
        report = store.find(data, "reports", rid)
        mode = _mode(request.args.get("mode")) or data["profile"].get("pdf_mode", "a4")
        content, _ = pdf.render([report], data, mode, title=pdf.report_title(report))
        return _pdf_response(content, pdf.report_filename(report), request.args.get("download") == "1")

    @app.post("/api/pdf")
    def reports_pdf():
        body = _json_body()
        data = state.get_store().data()
        ids = body.get("ids") or []
        by_id = {r["id"]: r for r in data["reports"]}
        reports = [by_id[i] for i in ids if i in by_id]
        if not reports:
            raise store.StoreError("Keine Nachweise ausgewählt.")
        reports.sort(key=logic.report_sort_key)
        mode = _mode(body.get("mode")) or data["profile"].get("pdf_mode", "a4")
        content, _ = pdf.render(reports, data, mode, title="Ausbildungsnachweise")
        if len(reports) == 1:
            filename = pdf.report_filename(reports[0])
        else:
            filename = f"Nachweise_{reports[0].get('nummer', '')}-{reports[-1].get('nummer', '')}.pdf"
        return _pdf_response(content, filename, bool(body.get("download")))

    def _draft_report(body: dict) -> dict:
        r = dict(body.get("report") or {})
        r.setdefault("id", "preview")
        return r

    @app.post("/api/pdf/preview")
    def preview_pdf():
        body = _json_body()
        data = state.get_store().data()
        report = _draft_report(body)
        mode = _mode(body.get("mode")) or data["profile"].get("pdf_mode", "a4")
        overrides = body.get("profile")
        if isinstance(overrides, dict):
            # Preview unsaved profile settings (e.g. signature placement) without writing them.
            allowed = {"apply_signature", "signature_place", *logic.SIGNATURE_LIMITS}
            profile = {**data["profile"], **logic.clean_profile({k: v for k, v in overrides.items() if k in allowed})}
            data = {**data, "profile": profile}
        content, _ = pdf.render([report], data, mode, title=pdf.report_title(report))
        return _pdf_response(content, pdf.report_filename(report), False)

    @app.post("/api/pdf/pages")
    def preview_pages():
        body = _json_body()
        data = state.get_store().data()
        _, pages = pdf.render([_draft_report(body)], data, "a4")
        return jsonify(pages=pages)

    # ------------------------------------------------------------------ import & merge
    @app.post("/api/import/inspect")
    def import_inspect():
        tmp_path = None
        if "file" in request.files:
            upload = request.files["file"]
            fd, tmp_path = tempfile.mkstemp(prefix="bapp-import-", suffix=Path(upload.filename or "").suffix)
            with os.fdopen(fd, "wb") as f:
                upload.save(f)
            path = tmp_path
        else:
            path = str(_json_body().get("path") or "")
            if not path:
                raise importer.ImportError_("Bitte eine Datei auswählen.")
        try:
            legacy = importer.load(path)
        except Exception:
            if tmp_path:
                os.unlink(tmp_path)
            raise
        token = uuid.uuid4().hex
        state.imports[token] = (legacy, tmp_path)
        return jsonify(token=token, kind=legacy.kind, users=legacy.summary(), uploaded=bool(tmp_path))

    @app.post("/api/import/run")
    def import_run():
        body = _json_body()
        entry = state.imports.get(str(body.get("token") or ""))
        if not entry:
            raise importer.ImportError_("Die Import-Sitzung ist abgelaufen. Bitte die Datei erneut auswählen.")
        legacy, tmp_path = entry
        s = state.get_store()
        stats = s.transaction(
            lambda data: importer.import_user(
                data,
                legacy,
                body.get("user_id"),
                include_deleted=bool(body.get("include_deleted", True)),
                import_profile=bool(body.get("import_profile", True)),
            )
        )
        state.imports.pop(body["token"], None)
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return jsonify(stats)

    @app.post("/api/merge")
    def merge_file():
        body = _json_body()
        path = str(body.get("path") or "")
        s = state.get_store()
        if not path or not os.path.isfile(path):
            raise store.StoreError("Die Datei wurde nicht gefunden.")
        if os.path.normcase(os.path.abspath(path)) == os.path.normcase(str(s.path)):
            raise store.StoreError("Das ist die aktuell geöffnete Datei.")
        other = store.read_data_file(Path(path))
        stats = s.transaction(lambda data: store.merge(data, other))
        state._conflicts_cache = (0.0, [])
        if body.get("delete_after"):
            try:
                os.remove(path)
                stats["deleted"] = True
            except OSError:
                stats["deleted"] = False
        return jsonify(stats)

    return app
