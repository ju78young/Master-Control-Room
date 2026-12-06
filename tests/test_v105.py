"""v1.0.5 시험 — 확대·실시간 오디오, 계통도(화면 구조), 보조 소스(CH9~), SSL, 저장 폴더, 창 수명.

이 환경(Linux)에서는 실제 .app/.exe 설치·창 표시를 할 수 없으므로,
  · 오디오는 실제 샘플 파일을 디코딩해 WebSocket으로 PCM이 오는지
  · 보조 소스는 추가·삭제·저장·복원과 엔진 수신 스레드까지
  · 저장 폴더는 쓰기 검증·포인터·즉시 반영(/media)
  · 창 수명은 uvicorn 서버를 실제로 띄웠다가 shutdown()으로 내리고 같은 포트에 다시 띄우는지
  · SSL은 certifi 컨텍스트가 urlopen에 실제로 전달되는지
를 확인한다.
"""
from __future__ import annotations

import json
import socket
import ssl
import threading
import time
import urllib.request
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from sdi_monitor import config as cfgmod
from sdi_monitor import desktop, updater
from sdi_monitor.audio import AudioHub, to_pcm16
from sdi_monitor.config import (BASE_DIR, SAMPLES_DIR, VERSION, Config, pointer_path,
                                set_data_dir, STORAGE)
from sdi_monitor.engine import MonitorEngine
from sdi_monitor.server import create_app

import numpy as np


# ---------------------------------------------------------------- 도우미
@pytest.fixture
def store(tmp_path, monkeypatch):
    """데이터 폴더를 시험용 임시 폴더로 — 실제 runtime/을 건드리지 않는다."""
    monkeypatch.setenv("SDI_MONITOR_HOME", str(tmp_path / "home"))
    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    yield tmp_path / "data"
    STORAGE.set_root(old)


def _client(cfg: Config | None = None):
    cfg = cfg or Config()
    cfg.settings["telegram"]["mock"] = True
    return TestClient(create_app(cfg))


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ---------------------------------------------------------------- 0) 버전·문서
def test_version_matches_bundle_metadata():
    assert VERSION.count(".") == 2
    assert f'VERSION = "{VERSION}"' in (BASE_DIR / "sdi_monitor" / "config.py").read_text(encoding="utf-8")
    assert f'"{VERSION}"' in (BASE_DIR / "packaging" / "windows" / "SDI_Monitor.iss").read_text(encoding="utf-8-sig")
    info = (BASE_DIR / "packaging" / "windows" / "version_info.txt").read_text(encoding="utf-8-sig")
    ver4 = "(" + ", ".join(VERSION.split(".") + ["0"]) + ")"
    assert f"filevers={ver4}" in info and f"'FileVersion', '{VERSION}'" in info
    assert (BASE_DIR / f"RELEASE_NOTES_v{VERSION}.md").exists()


def test_release_notes_cover_all_six_items():
    text = (BASE_DIR / "RELEASE_NOTES_v1.0.5.md").read_text(encoding="utf-8")
    for needle in ("실시간", "세로", "CH9", "certifi", "저장 폴더", "pywebview", "재실행"):
        assert needle in text, needle


def test_readme_lists_v105_assets():
    text = (BASE_DIR / "README.md").read_text(encoding="utf-8")
    for name in (f"SDI_Monitor-Setup-v{VERSION}.exe",
                 f"SDI_Monitor-v{VERSION}-windows-portable.zip",
                 f"SDI_Monitor-v{VERSION}-macos-arm64.dmg"):
        assert name in text


def test_requirements_and_spec_include_certifi_and_pywebview():
    req = (BASE_DIR / "requirements.txt").read_text(encoding="utf-8")
    assert "certifi" in req and "pywebview" in req
    spec = (BASE_DIR / "SDI_Monitor.spec").read_text(encoding="utf-8")
    assert "certifi" in spec and "webview" in spec


def test_index_has_zoom_audio_and_extra_source_controls():
    html = (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")
    for needle in ('id="zoom-canvas"', 'id="audio-toggle"', 'id="audio-vol"',
                   'id="btn-add-source"', 'id="addsrc"', 'id="dg-canvas"',
                   'id="btn-edit-diagram"', 'id="btn-diagram-reset"'):
        assert needle in html, needle
    # 칸 위 이름·칸 아래 요약은 JS가 그린다 — 구조 확인
    js = (BASE_DIR / "static" / "app.js").read_text(encoding="utf-8")
    for needle in ("/ws/audio/", "playPCM", "node-err", "vm-track", "submitAddSource",
                   "/api/storage", "node-top", "node-bot"):
        assert needle in js, needle


# ---------------------------------------------------------------- 1) 보조 소스(CH9~)
def test_extra_channel_add_persist_and_remove(store):
    cfg = Config()
    src = str(SAMPLES_DIR / "ch1.mp4")
    ch = cfg.add_extra("file", "유튜브 라이브", src)
    assert ch["ch"] == 9 and ch["badge"] == "CH9" and ch["title"] == "유튜브 라이브"
    assert ch["role"] == "보조" and ch.get("extra") is True
    assert cfg.has_channel(9) and len(cfg.channels()) == 9
    saved = json.loads((store / "channels.json").read_text(encoding="utf-8"))
    assert saved["extra"][0]["ch"] == 9 and saved["extra"][0]["source"] == src

    # 다음 실행에서 복원
    again = Config()
    assert again.has_channel(9)
    assert again.channel(9)["title"] == "유튜브 라이브"
    assert again.channel(9)["kind"] == "file"
    assert again.channel(9)["source"] == src

    again.remove_extra(9)
    assert not Config().has_channel(9)
    assert len(Config().channels()) == 8


def test_extra_channel_numbering_and_limits(store):
    cfg = Config()
    a = cfg.add_extra("url", "", "rtmp://example.com/live/a")
    b = cfg.add_extra("url", "두번째", "rtsp://example.com/b")
    assert (a["ch"], b["ch"]) == (9, 10)
    assert a["title"] == "보조 소스 9"
    with pytest.raises(ValueError):
        cfg.add_extra("url", "", "그냥글자")
    with pytest.raises(ValueError):
        cfg.add_extra("file", "", "/없는/파일.mp4")
    with pytest.raises(ValueError):
        cfg.add_extra("sample", "", "")
    with pytest.raises(ValueError):
        cfg.remove_extra(1)
    cfg.remove_extra(10)
    c = cfg.add_extra("url", "", "https://example.com/live.m3u8")
    assert c["ch"] == 10          # 빈 번호를 다시 쓴다


def test_extra_channel_keeps_sdi_port_warnings_base_only(store):
    cfg = Config()
    cfg.add_extra("url", "", "https://example.com/live.m3u8")
    with pytest.raises(ValueError):
        cfg.set_port(9, 1)


def test_api_add_and_delete_extra_source(store):
    with _client() as c:
        time.sleep(1.5)
        r = c.post("/api/channels/extras",
                   json={"kind": "file", "title": "현장 카메라",
                         "path": str(SAMPLES_DIR / "ch2.mp4")})
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["ch"] == 9 and j["channels"] == 9
        st = c.get("/api/state").json()
        assert len(st["channels"]) == 9
        extra = st["channels"][-1]
        assert extra["ch"] == 9 and extra["extra"] is True and extra["title"] == "현장 카메라"
        assert st["summary"]["ok"] + st["summary"]["warn"] + st["summary"]["fault"] >= 8

        r = c.delete("/api/channels/9")
        assert r.status_code == 200 and r.json()["channels"] == 8
        assert len(c.get("/api/state").json()["channels"]) == 8
        # 기본 채널은 지울 수 없다
        assert c.delete("/api/channels/3").status_code == 400

        r = c.post("/api/channels/extras", json={"kind": "url", "path": "nope"})
        assert r.status_code == 400


# ---------------------------------------------------------------- 2) 실시간 오디오
def test_audio_hub_publish_and_drop_oldest():
    hub = AudioHub(max_blocks=2)
    q = hub.subscribe()
    for i in range(5):
        hub.publish(bytes([i]) * 8)
    assert hub.subscriber_count() == 1
    got = [q.get_nowait() for _ in range(q.qsize())]
    assert len(got) == 2 and got[-1] == bytes([4]) * 8      # 최신을 남긴다
    hub.unsubscribe(q)
    assert not hub.has_subscribers()


def test_to_pcm16_shapes():
    mono = np.zeros((10,), dtype=np.float32)
    assert len(to_pcm16(mono)) == 10 * 2 * 2                 # 10프레임 × 2채널 × 2바이트
    stereo = np.ones((7, 2), dtype=np.float32)
    data = np.frombuffer(to_pcm16(stereo), dtype=np.int16)
    assert data.max() == 32767 and len(data) == 14


def test_audio_websocket_streams_real_pcm(store):
    with _client() as c:
        time.sleep(3.0)
        info = c.get("/api/audio/6").json()
        assert info["ok"] and info["sample_rate"] == 48000 and info["channels"] == 2
        with c.websocket_connect("/ws/audio/6") as ws:
            hello = ws.receive_json()
            assert hello["type"] == "info" and hello["sample_rate"] == 48000
            data = ws.receive_bytes()
        assert len(data) > 0 and len(data) % 4 == 0          # 스테레오 16bit 프레임
        assert c.get("/api/audio/99").status_code == 404


def test_audio_websocket_rejects_unknown_channel(store):
    with _client() as c:
        with c.websocket_connect("/ws/audio/99") as ws:
            assert ws.receive_json()["type"] == "error"


# ---------------------------------------------------------------- 3) 계통도·확대 화면 구조
def test_state_exposes_audio_and_extra_flag(store):
    with _client() as c:
        time.sleep(1.5)
        st = c.get("/api/state").json()
        ch = st["channels"][0]
        assert ch["extra"] is False
        assert "audio_available" in ch
        assert c.get("/api/audio/1").json()["ws"] == "/ws/audio/1"


# ---------------------------------------------------------------- 4) updater SSL
def test_ssl_context_uses_certifi_bundle():
    import certifi
    ctx = updater.ssl_context()
    assert isinstance(ctx, ssl.SSLContext)
    assert Path(certifi.where()).exists()
    assert ctx.get_ca_certs(), "인증서가 비어 있으면 .app에서 CERTIFICATE_VERIFY_FAILED가 난다"


def test_open_passes_ssl_context_to_urlopen(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            return b"{}"

    def fake_urlopen(req, timeout=None, context=None):
        seen["context"] = context
        seen["timeout"] = timeout
        return Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    req = urllib.request.Request("https://api.github.com/repos/x/y/releases/latest")
    updater._open(req, 5.0)
    assert isinstance(seen["context"], ssl.SSLContext)
    assert seen["timeout"] == 5.0


def test_net_error_messages_are_specific():
    class Boom(Exception):
        def __init__(self, reason):
            super().__init__(str(reason))
            self.reason = reason

    assert "인증서" in updater._net_error(Boom(ssl.SSLError("CERTIFICATE_VERIFY_FAILED")))
    assert "시간 초과" in updater._net_error(Boom(TimeoutError("timed out")))
    assert "DNS" in updater._net_error(Boom(socket.gaierror("Name or service not known")))


def test_check_reports_ssl_failure_kind():
    def opener(req, timeout=0):
        raise ssl.SSLError("CERTIFICATE_VERIFY_FAILED")

    info = updater.check("1.0.5", opener=opener)
    assert info["ok"] is False and info["error_kind"] == "ssl"
    assert "인증서" in info["error"]


# ---------------------------------------------------------------- 5) 저장 폴더
def test_set_data_dir_validates_and_remembers(store, tmp_path):
    cfg = Config()
    cfg.update_settings({"retention_days": 11})
    target = tmp_path / "기록" / "SDI"
    res = set_data_dir(str(target))
    assert res["ok"] is True
    assert Path(res["data_dir"]) == target.resolve()
    assert (target / "clips").is_dir() and (target / "incidents").is_dir()
    assert "settings.json" in res["copied"]
    assert json.loads(pointer_path().read_text(encoding="utf-8"))["data_dir"] == str(target.resolve())

    # 새 폴더를 보는 설정 객체 — 저장도 새 폴더로
    cfg.on_storage_changed()
    cfg.update_settings({"retention_days": 12})
    assert json.loads((target / "settings.json").read_text(encoding="utf-8"))["retention_days"] == 12

    with pytest.raises(ValueError):
        set_data_dir("")
    f = tmp_path / "파일.txt"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        set_data_dir(str(f))


def test_media_and_clip_paths_follow_storage_change(store, tmp_path):
    with _client() as c:
        target = tmp_path / "새저장소"
        r = c.post("/api/storage", json={"path": str(target)})
        assert r.status_code == 200, r.text
        assert r.json()["storage"]["current"] == str(target.resolve())
        (STORAGE.clips / "_probe.mp4").write_bytes(b"x")
        assert c.get("/media/clips/_probe.mp4").status_code == 200
        assert c.get("/media/settings.json").status_code == 404
        assert c.get("/media/incidents/x.json").status_code == 404
        assert c.post("/api/storage", json={"path": ""}).status_code == 400
        # 경로 이동은 클립 개수·남은 공간과 함께 화면에 보인다
        s = c.get("/api/storage").json()
        assert s["current"] == str(target.resolve()) and "free_text" in s


def test_settings_api_exposes_storage(store):
    with _client() as c:
        j = c.get("/api/settings").json()
        assert j["storage"]["current"] == str(STORAGE.root)
        assert j["channels"]["base"] == 8 and j["channels"]["max"] == 16


# ---------------------------------------------------------------- 6) 창 수명·재실행
class _FakeServer:
    def __init__(self):
        self.should_exit = False


class _FakeEngine:
    def __init__(self):
        self.stopped = 0

    def stop(self):
        self.stopped += 1


class _Thread:
    def __init__(self):
        self.alive = True

    def is_alive(self):
        return self.alive


def test_shutdown_stops_server_and_engine_then_exits():
    srv, eng, th = _FakeServer(), _FakeEngine(), _Thread()
    calls = []

    def exit_func(code):
        calls.append(code)

    def fake_sleep(_):
        th.alive = False

    orig_sleep = desktop.time.sleep
    desktop.time.sleep = fake_sleep
    try:
        desktop.shutdown(server=srv, engine=eng, server_thread=th, exit_func=exit_func, wait=1.0)
    finally:
        desktop.time.sleep = orig_sleep
    assert srv.should_exit is True
    assert eng.stopped == 1
    assert calls == [0]


def test_run_window_wires_closed_event():
    closed = []

    class Events:
        def __init__(self):
            self.cbs = []

        def __iadd__(self, cb):
            self.cbs.append(cb)
            return self

    class Win:
        def __init__(self):
            self.events = type("E", (), {"closed": Events()})()

    class FakeWebview:
        def __init__(self):
            self.window = None

        def create_window(self, title, url, **kw):
            self.window = Win()
            self.args = (title, url, kw)
            return self.window

        def start(self):
            for cb in self.window.events.closed.cbs:
                cb()

    fake = FakeWebview()
    ok = desktop.run_window("http://127.0.0.1:8080", "제목", on_closed=lambda: closed.append(1),
                            module=fake)
    assert ok is True and closed == [1]
    assert fake.args[1] == "http://127.0.0.1:8080"


def test_run_window_falls_back_without_webview():
    assert desktop.run_window("http://x", module=type("W", (), {})()) is False


def test_app_stops_and_restarts_on_same_port(store):
    """창을 닫아 서버를 내린 뒤 같은 포트로 곧바로 다시 뜨는지(재실행 가능)."""
    port = _free_port()
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                        log_level="warning", access_log=False))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(300):
        if srv.started:
            break
        time.sleep(0.05)
    assert srv.started, "첫 서버가 뜨지 않았습니다"
    assert urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5).status == 200

    exits = []
    desktop.shutdown(server=srv, engine=app.state.engine, server_thread=th,
                     wait=8.0, exit_func=exits.append)
    assert exits == [0]
    assert not th.is_alive(), "서버 스레드가 남아 포트를 잡고 있습니다"

    # 포트가 반납됐는지 직접 바인딩으로 확인
    probe = socket.socket()
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    probe.bind(("127.0.0.1", port))
    probe.close()

    cfg2 = Config()
    cfg2.settings["telegram"]["mock"] = True
    app2 = create_app(cfg2)
    srv2 = uvicorn.Server(uvicorn.Config(app2, host="127.0.0.1", port=port,
                                         log_level="warning", access_log=False))
    th2 = threading.Thread(target=srv2.run, daemon=True)
    th2.start()
    try:
        for _ in range(300):
            if srv2.started:
                break
            time.sleep(0.05)
        assert srv2.started, "같은 포트로 재실행하지 못했습니다"
    finally:
        srv2.should_exit = True
        th2.join(10)


def test_free_port_skips_occupied():
    from sdi_monitor import __main__ as runner

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.listen(1)
    try:
        assert runner._free_port("0.0.0.0", port, tries=3) != port
    finally:
        s.close()


# ---------------------------------------------------------------- 7) 엔진 동적 채널
def test_engine_starts_extra_worker_and_removes_it(store):
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    cfg.add_extra("file", "보조 카메라", str(SAMPLES_DIR / "ch1.mp4"))
    eng = MonitorEngine(cfg)
    eng.start()
    try:
        time.sleep(1.8)
        snap = eng.snapshot()
        assert [c["ch"] for c in snap["channels"]] == list(range(1, 10))
        assert 9 in eng.workers
        assert eng.remove_channel(9) is True
        assert 9 not in eng.workers
        assert len(eng.snapshot()["channels"]) == 8
    finally:
        eng.stop()
