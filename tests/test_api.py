from pathlib import Path
from fastapi.testclient import TestClient

from renpy_tr.server import create_app
from renpy_tr.storage import Storage


def test_api_smoke(tmp_path: Path):
    db = Storage(tmp_path / "api.db")
    app = create_app(db)
    client = TestClient(app)

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "Ren'Py" in r_root.text
    assert "no-store" in r_root.headers.get("cache-control", "")

    r_js = client.get("/static/app.js")
    assert r_js.status_code == 200
    assert "no-store" in r_js.headers.get("cache-control", "")

    r_eng = client.get("/api/engines/status")
    assert r_eng.status_code == 200
    data = r_eng.json()
    assert data["google"]["ready"] is True
    assert "ollama" in data

    r_proj = client.get("/api/projects")
    assert r_proj.status_code == 200
    assert r_proj.json()["projects"] == []

    r_scan = client.get("/api/scan-games")
    assert r_scan.status_code == 200
    assert isinstance(r_scan.json()["games"], list)

    r_browse = client.get("/api/browse-dir")
    assert r_browse.status_code == 200
    bdata = r_browse.json()
    assert "current" in bdata and "dirs" in bdata and "bookmarks" in bdata
