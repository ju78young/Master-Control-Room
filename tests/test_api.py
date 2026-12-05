"""API·화면 서버 시험 — 상태/이름변경/장애주입/이력/설정."""
import time

import pytest
from fastapi.testclient import TestClient

from sdi_monitor.config import Config
from sdi_monitor.server import create_app


@pytest.fixture(scope="module")
def client():
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    with TestClient(app) as c:
        time.sleep(2.0)
        yield c


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_state_has_8_channels(client):
    j = client.get("/api/state").json()
    assert len(j["channels"]) == 8
    ch = j["channels"][0]
    for k in ("badge", "title", "status", "timecode", "issues", "metrics", "mode"):
        assert k in ch
    assert j["channels"][7]["title"] == "MUX OUT"


def test_index_page(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "주조정실 SDI 8채널" in r.text
    assert 'id="diagram"' in r.text


def test_rename_channel_reflects_everywhere(client):
    r = client.post("/api/channels/2/meta", json={"title": "주 스위처 A"})
    assert r.status_code == 200
    j = client.get("/api/state").json()
    assert j["channels"][1]["title"] == "주 스위처 A"
    client.post("/api/channels/2/reset")
    assert client.get("/api/state").json()["channels"][1]["title"] == "Master SW 출력"


def test_fault_injection_creates_incident(client):
    r = client.post("/api/channels/6/fault", json={"kind": "freeze", "on": True})
    assert r.status_code == 200 and "freeze" in r.json()["faults"]
    deadline = time.time() + 8
    inc = None
    while time.time() < deadline:
        j = client.get("/api/state").json()
        if j["latest_incident"]:
            inc = j["latest_incident"]
            break
        time.sleep(0.5)
    client.post("/api/channels/6/fault", json={"kind": "freeze", "on": False})
    assert inc is not None
    assert inc["ch"] == 6 and inc["grade"] == 1
    assert "라우드니스" in inc["verdict"]["cause"]
    assert inc["snapshot"] or inc["media"]["snapshot"]


def test_incidents_endpoint(client):
    j = client.get("/api/incidents").json()
    assert "incidents" in j
    assert isinstance(j["incidents"], list)


def test_report_markdown(client):
    r = client.get("/api/report")
    assert r.status_code == 200 and "일일 리포트" in r.text


def test_settings_roundtrip(client):
    r = client.post("/api/settings", json={"telegram": {"min_grade": 1}})
    assert r.status_code == 200
    assert r.json()["settings"]["telegram"]["min_grade"] == 1
    client.post("/api/settings", json={"telegram": {"min_grade": 2}})


def test_input_mode_switch_and_back(client):
    r = client.post("/api/channels/1/input", json={"mode": "decklink", "device": "DeckLink Quad (1)"})
    assert r.status_code == 200
    time.sleep(1.0)
    ch = client.get("/api/state").json()["channels"][0]
    assert ch["mode"] == "decklink"
    client.post("/api/channels/1/input", json={"mode": "file"})
    time.sleep(1.5)
    ch = client.get("/api/state").json()["channels"][0]
    assert ch["mode"] == "file"


def test_decklink_devices_endpoint(client):
    j = client.get("/api/decklink/devices").json()
    assert "devices" in j and "ffmpeg" in j
    assert isinstance(j["devices"], list)


def test_qr_png(client):
    r = client.get("/qr.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"


def test_mjpeg_stream_headers(client):
    with client.stream("GET", "/stream/1.mjpg") as r:
        assert r.status_code == 200
        assert "multipart/x-mixed-replace" in r.headers["content-type"]
