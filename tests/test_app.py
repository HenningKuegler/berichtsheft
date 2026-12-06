import pytest

from berichtsheft import store
from berichtsheft.app import create_app
from berichtsheft.config import Config

H = {"X-Bapp": "1"}


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("BAPP_CONFIG_DIR", str(tmp_path / "cfg"))
    return Config()


@pytest.fixture
def client(config):
    app = create_app(config, allowed_hosts={"localhost"})
    return app.test_client()


@pytest.fixture
def opened(client, tmp_path):
    r = client.post("/api/setup/create", json={"path": str(tmp_path / "data" / "bh")}, headers=H)
    assert r.status_code == 400  # folder does not exist
    (tmp_path / "data").mkdir()
    r = client.post("/api/setup/create", json={"path": str(tmp_path / "data" / "bh")}, headers=H)
    assert r.status_code == 200, r.json
    assert r.json["file"].endswith("bh.json")
    return client


REPORT = {
    "nummer": 1,
    "jahr": 2025,
    "kalenderwoche": 2,
    "ausbildungswoche": 1,
    "datum_start": "2025-01-06",
    "datum_ende": "2025-01-10",
    "betrieb": "Tätigkeit",
    "schule": "",
}


def test_security_guards(client):
    assert client.get("/api/status").status_code == 403  # missing header
    assert client.get("/api/status", headers={**H, "Host": "evil.example"}).status_code == 403
    assert client.get("/api/status", headers=H).status_code == 200


def test_no_file(client):
    r = client.get("/api/status", headers=H)
    assert r.json["file"] is None
    r = client.get("/api/data", headers=H)
    assert r.status_code == 409 and r.json["error"] == "no_file"


def test_file_is_remembered(opened, config):
    assert config.data_file.endswith("bh.json")
    app2 = create_app(Config(), allowed_hosts={"localhost"})
    assert app2.test_client().get("/api/status", headers=H).json["file"] == config.data_file


def test_report_crud_flow(opened):
    c = opened
    r = c.post("/api/reports", json={**REPORT, "nummer": ""}, headers=H)
    assert r.status_code == 400 and "nummer" in r.json["errors"]
    rep = c.post("/api/reports", json=REPORT, headers=H).json
    assert rep["rev"] == 1
    upd = c.put(f"/api/reports/{rep['id']}", json={**REPORT, "betrieb": "neu", "base_rev": 1}, headers=H)
    assert upd.status_code == 200 and upd.json["rev"] == 2
    stale = c.put(f"/api/reports/{rep['id']}", json={**REPORT, "betrieb": "alt", "base_rev": 1}, headers=H)
    assert stale.status_code == 409 and stale.json["current"]["betrieb"] == "neu"
    fin = c.post(f"/api/reports/{rep['id']}/finish", json={"eingereicht_bei": "Frau X"}, headers=H).json
    assert fin["fertig"] and fin["unterschrieben"] and fin["eingereicht_bei"] == "Frau X"
    assert c.delete(f"/api/reports/{rep['id']}/hard", headers=H).status_code == 400  # not in trash
    c.delete(f"/api/reports/{rep['id']}", headers=H)
    assert c.get("/api/data", headers=H).json["reports"][0]["deleted_at"]
    c.post(f"/api/reports/{rep['id']}/restore", headers=H)
    c.delete(f"/api/reports/{rep['id']}", headers=H)
    assert c.post("/api/trash/empty", headers=H).json["deleted"] == 1
    data = c.get("/api/data", headers=H).json
    assert data["reports"] == [] and "tombstones" not in data


def test_departments_and_profile(opened):
    c = opened
    dep = c.post("/api/departments", json={"name": "IT"}, headers=H).json
    assert c.post("/api/departments", json={"name": "it "}, headers=H).status_code == 400  # duplicate
    r = c.post("/api/reports", json={**REPORT, "department_id": "nope"}, headers=H)
    assert r.status_code == 400
    c.post("/api/reports", json={**REPORT, "department_id": dep["id"]}, headers=H)
    p = c.put("/api/profile", json={"first_name": "Erika", "start_date": "2025-01-01", "interval": "weekly"}, headers=H)
    assert p.json["first_name"] == "Erika"
    assert c.put("/api/profile", json={"interval": "yearly"}, headers=H).status_code == 400
    ov = c.get("/api/overview", headers=H).json
    assert "missing" in ov and "recent" in ov


def test_pdf_endpoints(opened):
    c = opened
    rep = c.post("/api/reports", json=REPORT, headers=H).json
    r = c.get(f"/api/reports/{rep['id']}/pdf?mode=pageless")  # GET pdf works without header (links)
    assert r.status_code == 200 and r.data.startswith(b"%PDF") and r.mimetype == "application/pdf"
    r = c.get(f"/api/reports/{rep['id']}/pdf?mode=a4&download=1")
    assert "attachment" in r.headers["Content-Disposition"] and "001.pdf" in r.headers["Content-Disposition"]
    r = c.post("/api/pdf", json={"ids": [rep["id"]], "mode": "a4"}, headers=H)
    assert r.data.startswith(b"%PDF")
    r = c.post("/api/pdf/preview", json={"report": {**REPORT, "betrieb": "x\n" * 200}, "mode": "a4"}, headers=H)
    assert r.data.startswith(b"%PDF")
    assert c.post("/api/pdf/pages", json={"report": {**REPORT, "betrieb": "x\n" * 200}}, headers=H).json["pages"] > 1


def test_two_clients_on_same_file(opened, tmp_path, config):
    """Two app instances (= two computers) working on the same file."""
    other = create_app(Config(), allowed_hosts={"localhost"}).test_client()
    path = opened.get("/api/status", headers=H).json["file"]
    other.post("/api/setup/open", json={"path": path}, headers=H)
    a = opened.post("/api/reports", json=REPORT, headers=H).json
    b = other.post("/api/reports", json={**REPORT, "nummer": 2}, headers=H).json
    for c in (opened, other):
        ids = {r["id"] for r in c.get("/api/data", headers=H).json["reports"]}
        assert ids == {a["id"], b["id"]}


def test_merge_endpoint(opened, tmp_path):
    c = opened
    copy_path = str(tmp_path / "data" / "bh (conflicted copy).json")  # Dropbox/Nextcloud style name
    s = store.DataStore.create(copy_path)
    s.transaction(lambda d: store.create_record(d, "reports", {**REPORT, "nummer": 9}))
    status = c.get("/api/status", headers=H).json
    assert [x["name"] for x in status["conflict_copies"]] == ["bh (conflicted copy).json"]
    r = c.post("/api/merge", json={"path": copy_path, "delete_after": True}, headers=H).json
    assert r["added"] == 1 and r["deleted"]
    assert [x["nummer"] for x in c.get("/api/data", headers=H).json["reports"]] == [9]


def test_fs_list(opened, tmp_path):
    r = opened.get(f"/api/fs/list?path={tmp_path / 'data'}", headers=H).json
    assert [f["name"] for f in r["files"]] == ["bh.json"]
    assert r["parent"]


def test_signature_placement_settings(opened):
    c = opened
    p = c.put("/api/profile", json={"signature_scale": 150, "signature_rotation": -12.5, "signature_offset_x": 3}, headers=H)
    assert p.status_code == 200
    assert (p.json["signature_scale"], p.json["signature_rotation"], p.json["signature_offset_x"]) == (150, -12.5, 3)
    bad = c.put("/api/profile", json={"signature_scale": 5000}, headers=H)
    assert bad.status_code == 400 and "signature_scale" in bad.json["errors"]
    r = c.post(
        "/api/pdf/preview",
        json={"report": REPORT, "mode": "a4", "profile": {"signature_scale": 50, "first_name": "nope"}},
        headers=H,
    )
    assert r.data.startswith(b"%PDF")
    prof = c.get("/api/data", headers=H).json["profile"]
    assert prof["signature_scale"] == 150 and prof["first_name"] == ""  # preview did not save anything
