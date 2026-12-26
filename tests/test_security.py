"""Yerel sunucunun güvenlik sınırları."""

import json
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from kurgu.api import security, server
from kurgu.core import project_store
from kurgu.core.project_store import Project
from kurgu.generate import icons, motion_gfx

PID = "20260101-000000-deneme-ab12"


def _make(folder, pid):
    folder.mkdir(parents=True)
    info = {"id": pid, "name": "deneme", "created": "2026-01-01", "source_file": "source.mp4", "preset": "shorts"}
    (folder / "project.json").write_text(json.dumps(info), encoding="utf-8")
    return folder


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(project_store, "projects_root", lambda: tmp_path / "projects")
    _make(tmp_path / "projects" / PID, PID)
    return tmp_path


@pytest.fixture
def client(root):
    return TestClient(server.app, base_url="http://127.0.0.1:8765", raise_server_exceptions=False)


def test_foreign_host_refused(client, monkeypatch):
    assert client.get("/api/presets").status_code == 200
    assert client.get("/api/presets", headers={"host": "localhost:8765"}).status_code == 200
    for host in ("kotu.example", "127.0.0.1.kotu.example", ""):
        assert client.get("/api/presets", headers={"host": host}).status_code == 403
    monkeypatch.setenv("KURGU_ALLOWED_HOSTS", "evdeki-pc")
    assert client.get("/api/presets", headers={"host": "evdeki-pc:8765"}).status_code == 200


def test_other_site_cannot_send_requests(client):
    url = f"/api/projects/{PID}/undo"
    for origin in ("https://kotu.example", "null", "http://127.0.0.1:9999"):
        assert client.post(url, headers={"origin": origin}).status_code == 403
    assert client.get("/api/presets", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    for origin in ("http://127.0.0.1:8765", "http://localhost:5173"):
        assert client.get("/api/presets", headers={"origin": origin}).status_code == 200


def test_only_exact_project_id_opens(client, root):
    outside = _make(root / "disarida", "x")
    for pid in (str(outside), "..\\disarida", "ab12", "deneme"):
        assert client.delete("/api/projects/" + quote(pid, safe="")).status_code == 404
    assert outside.exists() and (root / "projects" / PID).exists()
    assert client.delete(f"/api/projects/{PID}").status_code == 200


def test_asset_paths_stay_in_project(root):
    p = Project.open_id(PID)
    assert p.abs("assets/a.mp4").name == "a.mp4"
    for rel in ("../../gizli.mp4", str(root / "gizli.mp4")):
        with pytest.raises(ValueError):
            p.abs(rel)


def test_timeline_with_outside_asset_refused(client, root):
    tl = {"preset": "shorts", "source": {"path": "source.mp4", "duration": 5, "width": 10, "height": 10, "fps": 30},
          "output": {"width": 1080, "height": 1920}, "music": {"asset": str(root / "gizli.mp3")}}
    r = client.put(f"/api/projects/{PID}/timeline", json=tl)
    assert r.status_code == 400 and "dışında" in r.text


def test_upload_accepts_only_video(client):
    for name, data in (("betik.exe", b"MZ"), ("liste.mp4", b"#EXTM3U\nhttp://127.0.0.1/x.ts"), ("liste.mp4", b"ffconcat version 1.0")):
        r = client.post("/api/projects", files={"file": (name, data)})
        assert r.status_code == 400, name


def test_security_headers(client):
    h = client.get("/api/presets").headers
    assert h["x-content-type-options"] == "nosniff" and "frame-ancestors 'none'" in h["content-security-policy"]
    assert "script-src 'self';" in security.CSP


def test_animation_text_cannot_run_script(tmp_path):
    tpl = next(iter(motion_gfx.list_templates().values()))
    out = motion_gfx.compose_html(tpl, {"title": "</script><script>alert(1)</script>"}, 2.0, tmp_path / "x.html")
    assert "<script>alert(1)" not in out.read_text(encoding="utf-8")


def test_unsafe_icons_refused():
    assert icons._safe_svg('<svg><path d="M0 0"/><use href="#a"/></svg>')
    for bad in ("<svg onload=alert(1)>", "<svg><script>1</script></svg>", '<svg><image href="http://x"/></svg>'):
        assert not icons._safe_svg(bad)
    assert icons._fetch_svg("tabler:../../gizli") is None
