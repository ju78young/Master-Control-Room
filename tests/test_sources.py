"""소스 입력 시험 — 로컬 파일·직접 스트림 URL·페이지 URL 해석 규칙과 API."""
import time

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import sources
from sdi_monitor.config import SAMPLES_DIR, Config
from sdi_monitor.server import create_app


def test_direct_stream_detection():
    assert sources.is_direct_stream("https://example.com/live/index.m3u8")
    assert sources.is_direct_stream("https://cdn.example.com/a/b.mp4?token=1")
    assert sources.is_direct_stream("rtsp://10.0.0.5:8554/main")
    assert not sources.is_direct_stream("https://www.youtube.com/watch?v=abc123")
    assert not sources.is_direct_stream("https://example.com/live")     # 페이지 주소
    assert not sources.is_direct_stream(str(SAMPLES_DIR / "ch1.mp4"))   # 로컬 경로


def test_resolve_local_file():
    p = SAMPLES_DIR / "ch1.mp4"
    resolved, note = sources.resolve(str(p))
    assert resolved == str(p) and note == ""


def test_resolve_missing_file_raises():
    with pytest.raises(ValueError):
        sources.resolve("/no/such/folder/ch1.mp4")


def test_resolve_empty_raises():
    with pytest.raises(ValueError):
        sources.resolve("   ")


def test_resolve_direct_stream_kept_as_is():
    url = "https://example.com/live/index.m3u8"
    resolved, note = sources.resolve(url)
    assert resolved == url and note


def test_resolve_page_url_without_yt_dlp(monkeypatch):
    monkeypatch.setattr(sources, "yt_dlp_available", lambda: False)
    monkeypatch.setitem(__import__("sys").modules, "yt_dlp", None)
    with pytest.raises(ValueError):
        sources.resolve("https://www.youtube.com/watch?v=abc123")


@pytest.fixture(scope="module")
def client():
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    with TestClient(app) as c:
        time.sleep(1.0)
        yield c


def test_api_set_source_file(client):
    p = SAMPLES_DIR / "ch2.mp4"
    r = client.post("/api/channels/2/source", json={"path": str(p)})
    assert r.status_code == 200, r.text
    assert r.json()["path"] == str(p)
    j = client.get("/api/state").json()
    assert j["channels"][1]["source"].endswith("ch2.mp4")


def test_api_set_source_missing(client):
    r = client.post("/api/channels/1/source", json={"path": "/no/such/file.mp4"})
    assert r.status_code == 400 and "없습니다" in r.json()["detail"]


def test_api_set_source_empty(client):
    r = client.post("/api/channels/1/source", json={"path": "  "})
    assert r.status_code == 400


def test_api_bulk_sources(client):
    urls = [str(SAMPLES_DIR / f"ch{i}.mp4") for i in range(1, 9)]
    r = client.post("/api/channels/sources", json={"sources": urls})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] is True and len(j["applied"]) == 8 and not j["errors"]
