"""v1.1.17 시험 — GPU 하드웨어 가속 자동 감지 + 브라우저 `<video>` 직접 재생(립싱크·부하).

이번 판에서 생긴 것

  1) **GPU 자동 감지**(`sdi_monitor/gpu.py`)
     · 앱 내장/시스템 `ffmpeg -hwaccels` → OS별 우선순위(맥 VideoToolbox /
       윈도우 CUDA→D3D11VA→QSV→DXVA2) → **실제 디코딩 프로브** → 실패하면 CPU.
     · 결과는 프로세스·디스크 캐시. 화면 상단 GPU 표시·`--self-check`·
       `/api/system/gpu`에 그대로 나온다. FFmpeg 파이프에도 `-hwaccel` 인자가 붙는다.
  2) **브라우저 `<video>` 직접 재생**(`sdi_monitor/streamproxy.py` + `static/app.js`)
     · 로컬 파일은 `/api/ch/{ch}/media`(Range 206 지원), HLS는 `/api/ch/{ch}/stream`
       (플레이리스트 주소를 `/api/ch/{ch}/seg` 프록시로 바꿔 준다 — CORS 회피).
     · 브라우저가 영상·소리를 한 스트림으로 받아 GPU로 재생 → 립싱크 일치.
     · 화면이 `<video>`로 보고 있다고 알리면(`POST /api/ch/{ch}/html5`) 서버는
       360p·5fps 저부하로 장애 판정만 한다. 신호가 45초 없으면 원래대로 돌아온다.
     · 재생할 수 없는 입력(DeckLink·RTSP·페이지 주소 등)은 기존 MJPEG로 폴백.

실제 GPU(맥 VideoToolbox·윈도우 NVIDIA)와 실 SDI 보드는 이 환경에 없어,
프로브 응답을 모의하고 실제 파일·로컬 HTTP로 같은 경로를 검증한다.
"""
from __future__ import annotations

import functools
import http.server
import json
import os
import re
import socketserver
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import gpu, sources, streamproxy
from sdi_monitor.config import BASE_DIR, SAMPLES_DIR, STORAGE, VERSION, Config
from sdi_monitor.server import create_app

STATIC = BASE_DIR / "static"


# ------------------------------------------------------------------ 공통
@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("SDI_MONITOR_HOME", str(tmp_path / "home"))
    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    gpu.clear_cache()
    try:
        yield
    finally:
        STORAGE.set_root(old)
        gpu.clear_cache()


@pytest.fixture
def config(store):
    return Config()


@pytest.fixture(scope="module")
def client():
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    with TestClient(app) as c:
        time.sleep(1.5)
        yield c


@pytest.fixture
def http_media():
    """samples 폴더를 로컬 HTTP로 제공 — 인터넷 없이 '원격 주소'를 만든다."""
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(SAMPLES_DIR))
    handler.log_message = lambda *a, **k: None
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        httpd.shutdown()
        httpd.server_close()


# ------------------------------------------------------------------ 1) 버전·릴리즈 노트
def test_version_bumped():
    assert VERSION == "1.2.2"


def test_release_notes_exist():
    notes = (BASE_DIR / "RELEASE_NOTES_v1.1.17.md").read_text(encoding="utf-8")
    for token in ("GPU", "VideoToolbox", "립싱크", "hls", "Range"):
        assert token.lower() in notes.lower()


# ------------------------------------------------------------------ 2) GPU 감지 (순수 함수)
def test_parse_hwaccels_reads_only_names():
    text = ("Hardware acceleration methods:\n"
            "videotoolbox\ncuda\nd3d11va\nqsv\nvaapi\n")
    assert gpu.parse_hwaccels(text) == ["videotoolbox", "cuda", "d3d11va", "qsv", "vaapi"]
    assert gpu.parse_hwaccels("") == []


def test_choose_backend_by_platform():
    assert gpu.choose_backend(["videotoolbox", "cuda"], "macos") == "videotoolbox"
    assert gpu.choose_backend(["cuda", "d3d11va"], "windows") == "cuda"
    assert gpu.choose_backend(["d3d11va", "qsv"], "windows") == "d3d11va"
    assert gpu.choose_backend(["qsv"], "windows") == "qsv"
    assert gpu.choose_backend(["vaapi"], "linux") == "vaapi"
    assert gpu.choose_backend([], "macos") is None
    # 맥에서 cuvid/cuda만 있는 경우 — 이 OS 후보가 아니면 쓰지 않는다
    assert gpu.choose_backend(["cuda"], "macos") is None


def test_choose_backend_prefers_nvidia_on_windows():
    """윈도우에서 NVIDIA 카드가 확인되면 외장 GPU(cuda)를 먼저 쓴다."""
    have = ["d3d11va", "qsv", "cuda"]
    assert gpu.choose_backend(have, "windows", nvidia=True) == "cuda"


def test_label_and_args():
    assert gpu.label_for("videotoolbox") == "GPU 자동 (VideoToolbox)"
    assert gpu.label_for("d3d11va") == "GPU 자동 (D3D11VA)"
    assert gpu.label_for("cuda") == "GPU 자동 (CUDA (NVIDIA))"
    assert gpu.label_for(None) == "CPU"
    assert gpu.input_args("videotoolbox") == ["-hwaccel", "videotoolbox"]
    assert gpu.input_args(None) == []


def test_detect_without_ffmpeg_is_cpu(monkeypatch):
    monkeypatch.setattr("sdi_monitor.sysenv.find_ffmpeg", lambda *a, **k: None)
    res = gpu.detect(None, refresh=True)
    assert res["backend"] == "" and res["label"] == "CPU"
    assert "FFmpeg" in res["detail"]


def test_detect_verifies_with_real_decode(monkeypatch):
    """목록에 있다고 믿지 않고 실제 디코딩까지 해 본다 — 실패하면 CPU."""
    calls: list[list[str]] = []

    def fake_run(cmd, timeout=20.0):
        calls.append(list(cmd))
        if "-hwaccels" in cmd:
            return 0, "Hardware acceleration methods:\ncuda\nd3d11va\n", ""
        if "-encoders" in cmd:
            return 0, " V....D h264_nvenc  NVIDIA NVENC H.264\n", ""
        if "-hwaccel" in cmd:                       # 디코딩 프로브
            return 1, "", "Cannot load libcuda.so.1"
        return 0, "", ""

    monkeypatch.setattr(gpu, "_run", fake_run)
    monkeypatch.setattr(gpu, "PLATFORM", "windows")      # 후보(cuda·d3d11va)가 있는 OS로 고정
    res = gpu.detect("/fake/ffmpeg", refresh=True)
    assert res["hwaccels"] == ["cuda", "d3d11va"]
    assert res["backend"] == "" and res["label"] == "CPU"
    assert "디코딩 시험 실패" in res["detail"]
    assert any("-hwaccel" in c for c in calls)


def test_detect_uses_backend_when_probe_passes(monkeypatch):
    monkeypatch.setattr(gpu, "_run",
                        lambda cmd, timeout=20.0: (0, "videotoolbox\n", "")
                        if "-hwaccels" in cmd else (0, "", ""))
    monkeypatch.setattr(gpu, "PLATFORM", "macos")
    res = gpu.detect("/fake/ffmpeg", refresh=True)
    assert res["backend"] == "videotoolbox"
    assert res["label"] == "GPU 자동 (VideoToolbox)" and res["verified"] is True


def test_detect_is_cached(monkeypatch):
    hits = {"n": 0}

    def fake_run(cmd, timeout=20.0):
        hits["n"] += 1
        return 0, "cuda\n" if "-hwaccels" in cmd else "", ""

    monkeypatch.setattr(gpu, "_run", fake_run)
    monkeypatch.setattr(gpu, "PLATFORM", "windows")
    gpu.detect("/fake/ffmpeg", refresh=True)
    before = hits["n"]
    gpu.detect("/fake/ffmpeg")
    assert hits["n"] == before          # 두 번째는 캐시에서 바로


# ------------------------------------------------------------------ 3) FFmpeg 파이프에 GPU 인자
def test_pipe_cmd_uses_gpu_when_verified(config, monkeypatch):
    from sdi_monitor.channel import ChannelWorker

    monkeypatch.setattr(gpu, "detect", lambda *a, **k: {"backend": "videotoolbox",
                                                       "label": "GPU 자동 (VideoToolbox)"})
    w = ChannelWorker.__new__(ChannelWorker)
    w.config = config
    w._hw_off = False
    cmd = ChannelWorker.build_pipe_cmd(w, "https://example.com/live.m3u8",
                                       "/bundle/ffmpeg", 854, 480, 15)
    joined = " ".join(cmd)
    assert "-hwaccel videotoolbox" in joined
    assert cmd.index("-hwaccel") < cmd.index("-i")          # 입력 앞에 온다
    assert "rawvideo" in joined and "pipe:1" in joined


def test_pipe_cmd_falls_back_to_cpu(config, monkeypatch):
    from sdi_monitor.channel import ChannelWorker

    monkeypatch.setattr(gpu, "detect", lambda *a, **k: {"backend": "", "label": "CPU"})
    w = ChannelWorker.__new__(ChannelWorker)
    w.config = config
    w._hw_off = False
    cmd = ChannelWorker.build_pipe_cmd(w, "https://example.com/live.m3u8",
                                       "/bundle/ffmpeg", 854, 480, 15)
    assert "-hwaccel" not in cmd
    assert ChannelWorker.gpu_label(w) == "CPU"


def test_gpu_label_marks_fallback(config, monkeypatch):
    from sdi_monitor.channel import ChannelWorker

    monkeypatch.setattr(gpu, "detect", lambda *a, **k: {"backend": "cuda", "label": "x"})
    w = ChannelWorker.__new__(ChannelWorker)
    w.config = config
    w._hw_off = True
    assert "CPU" in ChannelWorker.gpu_label(w)


# ------------------------------------------------------------------ 4) 재생 판단
def test_plan_local_mp4_is_video(tmp_path):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x")
    info = streamproxy.plan(3, {"mode": "file", "source": str(f)})
    assert info["mode"] == "video" and info["kind"] == "file"
    assert info["src"] == "/api/ch/3/media" and info["loop"] is True


def test_plan_local_missing_file_falls_back(tmp_path):
    info = streamproxy.plan(3, {"mode": "file", "source": str(tmp_path / "nope.mp4")})
    assert info["mode"] == "mjpeg" and "찾지" in info["reason"]


def test_plan_local_mkv_falls_back(tmp_path):
    f = tmp_path / "a.mkv"
    f.write_bytes(b"x")
    info = streamproxy.plan(2, {"mode": "file", "source": str(f)})
    assert info["mode"] == "mjpeg" and ".mkv" in info["reason"]


def test_plan_hls_is_video():
    info = streamproxy.plan(5, {"mode": "file", "source": "https://example.com/live.m3u8?k=1"})
    assert info["mode"] == "video" and info["kind"] == "hls"
    assert info["src"] == "/api/ch/5/stream"


def test_plan_remote_mp4_is_direct_video():
    info = streamproxy.plan(6, {"mode": "file", "source": "https://cdn.example.com/a.mp4"})
    assert info["mode"] == "video" and info["kind"] == "http"
    assert info["src"].endswith(".mp4")          # 브라우저가 그 주소를 직접 읽는다


def test_plan_rtsp_decklink_page_fall_back():
    assert streamproxy.plan(1, {"mode": "file", "source": "rtsp://1.2.3.4/live"})["mode"] == "mjpeg"
    assert streamproxy.plan(2, {"mode": "decklink", "source": "0"})["mode"] == "mjpeg"
    assert streamproxy.plan(3, {"mode": "file",
                                "source": "https://www.youtube.com/watch?v=abc",
                                "kind": "page"})["mode"] == "mjpeg"
    assert streamproxy.plan(4, {"mode": "file",
                                "source": "https://example.com/live.ts"})["mode"] == "mjpeg"


def test_content_type_for():
    assert streamproxy.content_type_for("/a/b.mp4") == "video/mp4"
    assert streamproxy.content_type_for("/a/b.m3u8") == "application/vnd.apple.mpegurl"
    assert streamproxy.content_type_for("https://x/y.ts?t=1") == "video/mp2t"


# ------------------------------------------------------------------ 5) Range·플레이리스트
def test_parse_range():
    assert streamproxy.parse_range("bytes=0-99", 1000) == (0, 99)
    assert streamproxy.parse_range("bytes=900-", 1000) == (900, 999)
    assert streamproxy.parse_range("bytes=-100", 1000) == (900, 999)
    assert streamproxy.parse_range("bytes=0-99999", 1000) == (0, 999)
    assert streamproxy.parse_range("bytes=5000-", 1000) is None      # 범위 밖
    assert streamproxy.parse_range("", 1000) is None
    assert streamproxy.parse_range("items=0-1", 1000) is None


def test_rewrite_playlist_relative_and_key():
    text = ("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-KEY:METHOD=AES-128,URI=\"key.bin\"\n"
            "#EXTINF:4.0,\nseg1.ts\n#EXTINF:4.0,\n/sub/seg2.ts\n")
    out = streamproxy.rewrite_playlist(text, "https://cdn.example.com/live/index.m3u8",
                                       "/api/ch/4/seg?u=")
    assert "#EXTM3U" in out
    assert "/api/ch/4/seg?u=https%3A%2F%2Fcdn.example.com%2Flive%2Fseg1.ts" in out
    assert "/api/ch/4/seg?u=https%3A%2F%2Fcdn.example.com%2Fsub%2Fseg2.ts" in out
    assert 'URI="/api/ch/4/seg?u=' in out
    assert 'URI="/api/ch/4/seg?u=https%3A%2F%2Fcdn.example.com%2Flive%2Fkey.bin"' in out


def test_allow_list_blocks_unknown_hosts():
    allow = streamproxy.AllowList()
    allow.allow_source(1, "https://cam.example.com/live.m3u8")
    assert allow.allow(1, "https://cam.example.com/seg1.ts")
    assert not allow.allow(1, "http://169.254.169.254/latest/meta-data")
    allow.remember(1, "https://cdn.example.com/seg9.ts")
    assert allow.allow(1, "https://cdn.example.com/anything.ts")


def test_iter_file_range(tmp_path):
    f = tmp_path / "m.bin"
    f.write_bytes(bytes(range(256)) * 4)
    data = b"".join(streamproxy.iter_file(str(f), 10, 19))
    assert data == f.read_bytes()[10:20]


# ------------------------------------------------------------------ 6) API — 미디어·HLS·html5
def test_gpu_api(client):
    j = client.get("/api/system/gpu").json()
    assert j["ok"] is True
    for key in ("backend", "label", "verified", "hwaccels", "platform"):
        assert key in j


def test_system_ffmpeg_includes_gpu(client):
    j = client.get("/api/system/ffmpeg").json()
    assert isinstance(j.get("gpu"), dict) and "label" in j["gpu"]


def test_play_info_for_default_channel(client):
    j = client.get("/api/ch/1/play").json()
    assert j["ok"] and j["mode"] == "video" and j["kind"] == "file"
    assert j["src"] == "/api/ch/1/media" and j["loop"] is True
    assert "gpu" in j


def test_media_full_and_range(client):
    full = client.get("/api/ch/1/media")
    assert full.status_code == 200
    assert full.headers["accept-ranges"] == "bytes"
    assert full.headers["content-type"].startswith("video/mp4")
    size = len(full.content)
    assert size > 1000

    part = client.get("/api/ch/1/media", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206
    assert part.headers["content-range"] == f"bytes 0-99/{size}"
    assert len(part.content) == 100
    assert part.content == full.content[:100]

    bad = client.get("/api/ch/1/media", headers={"Range": f"bytes={size + 10}-"})
    assert bad.status_code == 416
    assert bad.headers["content-range"] == f"bytes */{size}"


def test_hls_stream_rewrites_playlist(client, monkeypatch):
    playlist = ("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nseg1.ts\n")
    monkeypatch.setattr(streamproxy, "fetch_text",
                        lambda url, timeout=15.0: (200, playlist, {}))
    # 채널의 소스를 HLS 주소로 바꿔 둔다
    w = client.app.state.engine.workers[2]
    old = w.path
    w.path = "https://cam.example.com/live/index.m3u8"
    try:
        r = client.get("/api/ch/2/stream")
        assert r.status_code == 200
        assert "application/vnd.apple.mpegurl" in r.headers["content-type"]
        assert "/api/ch/2/seg?u=https%3A%2F%2Fcam.example.com%2Flive%2Fseg1.ts" in r.text
    finally:
        w.path = old


def test_hls_stream_rejects_non_playlist(client, monkeypatch):
    monkeypatch.setattr(streamproxy, "fetch_text", lambda url, timeout=15.0: (200, "<html>", {}))
    w = client.app.state.engine.workers[3]
    old = w.path
    w.path = "https://cam.example.com/live/index.m3u8"
    try:
        assert client.get("/api/ch/3/stream").status_code == 502
    finally:
        w.path = old


def test_segment_proxy_blocks_unknown_url(client):
    r = client.get("/api/ch/4/seg", params={"u": "http://169.254.169.254/latest/meta-data"})
    assert r.status_code == 403


def test_html5_toggle_lowers_analysis_load(client):
    """화면이 <video>로 보는 동안 서버는 장애 판정용으로만 낮게 디코딩한다."""
    before = client.get("/api/state").json()["channels"][0]
    assert before["html5"] is False
    j = client.post("/api/ch/1/html5", json={"on": True}).json()
    assert j["ok"] and j["html5"] is True
    assert j["fps"] <= 5 and j["height"] <= 360
    state = client.get("/api/state").json()["channels"][0]
    assert state["html5"] is True
    off = client.post("/api/ch/1/html5", json={"on": False}).json()
    assert off["html5"] is False and off["fps"] > 5
    assert client.get("/api/state").json()["channels"][0]["html5"] is False


def test_html5_profile_expires(monkeypatch):
    from sdi_monitor.channel import ChannelWorker

    prof = {"key": "low", "height": 480, "fps": 15, "quality": 65}
    low = ChannelWorker.analysis_profile(prof)
    assert low["fps"] == 2 and low["height"] == 180 and low["html5"] is True   # v1.2.0
    high = ChannelWorker.analysis_profile({"height": 1080, "fps": 30, "quality": 80})
    assert high["fps"] == 2 and high["height"] == 180


# ------------------------------------------------------------------ 7) 화면 자산
def test_hls_bundle_is_committed():
    f = STATIC / "vendor" / "hls.min.js"
    assert f.is_file(), "hls.js 번들이 없다 — 오프라인·앱 안에서 HLS를 재생할 수 없다"
    assert f.stat().st_size > 100_000
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "/static/vendor/hls.min.js" in index
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "hvSync" in app and "startZoomVideo" in app and "/api/ch/" in app


def test_index_has_zoom_video_and_gpu_pill():
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="zoom-video"' in index
    assert 'id="gpu-pill"' in index
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert ".cv video.hv" in css and "video-on" in css


def test_self_check_reports_gpu():
    from sdi_monitor import selfcheck

    text = selfcheck._gpu()
    assert "GPU" in text or "CPU" in text


# ------------------------------------------------------------------ 8) 저장 주소 목록(프리셋)
def test_default_presets_are_regional_broadcasters(config):
    items = config.stream_presets()
    assert len(items) == 11
    names = {p["name"]: p for p in items}
    assert names["UBC 울산방송"]["url"].endswith("ubctvstream/index.m3u8")
    assert names["KBC 광주방송"]["tag"] == "TV"
    assert names["울산MBC 표준FM"]["tag"] == "라디오"
    assert names["웹라디오 포털"]["url"] == "https://radio.bsod.kr"
    assert all(p["id"] and p["url"] for p in items)


def test_presets_api_crud(client):
    first = client.get("/api/presets").json()
    assert first["ok"] and len(first["presets"]) == 11

    added = client.post("/api/presets", json={
        "name": "사내 시험 스트림", "url": "https://example.com/test/live.m3u8", "tag": "시험"}).json()
    assert added["ok"] and added["preset"]["name"] == "사내 시험 스트림"
    pid = added["preset"]["id"]
    assert any(p["id"] == pid for p in added["presets"])

    # 주소가 바뀌었을 때 — [수정]으로 URL만 바꿔 저장
    edited = client.put(f"/api/presets/{pid}", json={
        "url": "https://example.com/test/live2.m3u8"}).json()
    assert edited["ok"]
    assert edited["preset"]["url"].endswith("live2.m3u8")
    assert edited["preset"]["name"] == "사내 시험 스트림"      # 이름은 그대로

    gone = client.delete(f"/api/presets/{pid}").json()
    assert gone["ok"] and not any(p["id"] == pid for p in gone["presets"])

    reset = client.post("/api/presets/reset").json()
    assert reset["ok"] and len(reset["presets"]) == 11


def test_presets_reject_bad_url(client):
    assert client.post("/api/presets", json={"name": "x", "url": "file:///etc/passwd"}).status_code == 400
    assert client.post("/api/presets", json={"name": "x", "url": ""}).status_code == 400
    assert client.put("/api/presets/nope", json={"url": "https://a/b.m3u8"}).status_code == 404


def test_preset_edit_persists_to_settings(config):
    """고친 이름·주소가 settings.json에 남아 앱을 다시 켜도 유지된다."""
    items = config.stream_presets()
    pid = items[0]["id"]
    config.update_preset(pid, url="https://stream.example.com/new/index.m3u8")
    again = Config()                      # 앱을 다시 켠 것과 같다(파일을 다시 읽는다)
    got = next(p for p in again.stream_presets() if p["id"] == pid)
    assert got["url"] == "https://stream.example.com/new/index.m3u8"
    assert got["name"] == items[0]["name"]


def test_preset_delete_all_stays_empty(config):
    for p in list(config.stream_presets()):
        config.remove_preset(p["id"])
    assert config.stream_presets() == []          # 기본값이 되살아나지 않는다
    assert len(config.reset_presets()) == 11


# ------------------------------------------------------------------ 9) 채널별 알림 끄기(멀티뷰어 토글)
def test_alarm_toggle_api(client):
    j = client.post("/api/channels/3/alarm", json={"mute": True}).json()
    assert j["ok"] and j["ch"] == 3 and j["alarm_mute"] is True
    ch = next(c for c in client.get("/api/state").json()["channels"] if c["ch"] == 3)
    assert ch["alarm_mute"] is True
    off = client.post("/api/channels/3/alarm", json={"mute": False}).json()
    assert off["alarm_mute"] is False
    ch = next(c for c in client.get("/api/state").json()["channels"] if c["ch"] == 3)
    assert ch["alarm_mute"] is False


def test_alarm_mute_blocks_notification_but_keeps_watch(config):
    """알림만 막고 감시·판정은 그대로 — 엔진의 알람 허용 판단만 False가 된다."""
    from sdi_monitor.engine import MonitorEngine

    eng = MonitorEngine(config)
    inc = {"ch": 4, "type": "black", "grade": 1}
    assert eng._alarm_allowed(dict(inc)) is True
    config.set_channel_alarm_mute(4, True)
    assert eng._alarm_allowed(dict(inc)) is False
    config.set_channel_alarm_mute(4, False)
    assert eng._alarm_allowed(dict(inc)) is True


def test_alarm_mute_persists(config):
    config.set_channel_alarm_mute(6, True)
    assert Config().channel_rules(6)["alarm_mute"] is True
    config.set_channel_alarm_mute(6, False)
    assert Config().channel_rules(6)["alarm_mute"] is False


def test_alarm_toggle_rejects_unknown_channel(client):
    assert client.post("/api/channels/99/alarm", json={"mute": True}).status_code == 404


def test_ui_has_alarm_button_and_preset_dialog():
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert "cell-alarm" in app and "toggleAlarmMute" in app
    assert "data-alarm" in app
    assert "presetdlg" in index and "as-presets" in index
    assert "openPresetDlg" in app and "savePresetEdit" in app
    assert "/api/presets" in app
    assert ".cell-alarm" in css and ".preset-chip" in css
