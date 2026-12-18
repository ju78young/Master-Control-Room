"""v1.1.18 시험 — 계통도 실시간 영상 · HLS 하위 플레이리스트 · 자동재생 대응 · 전송량 감축.

이번 판에서 고친 것

  1) **계통도 화면이 스틸 사진처럼 멈추던 문제**(`static/app.js`)
     · v1.1.17은 `<video>`가 재생 중이면(`HV.on[ch]`) 캔버스 그리기를 통째로
       건너뛰었다. 멀티뷰어 타일에는 `<video>`가 있지만 **계통도 노드에는
       `<canvas>`밖에 없어서** 직전 JPEG에서 멈춘 것처럼 보였다.
     · 계통도 보기에서는 `requestAnimationFrame`으로 `<video>` 프레임을 노드
       캔버스에 직접 복사한다(GPU 텍스처 복사 → 60fps, CPU 부하 거의 0).
     · `<video>`가 실제로 그리고 있지 않으면(멈춤·실패) 늘 JPEG를 그린다.
  2) **HLS 하위 플레이리스트 프록시**(`sdi_monitor/streamproxy.py`·`server.py`)
     · 마스터 → 하위(m3u8) → 세그먼트(ts) 2단 구조에서 하위 플레이리스트까지
       `/seg`로 보내 hls.js가 안쪽 주소를 풀지 못하던 문제. 하위는 `/stream`으로.
  3) **자동재생 차단 대응**(`static/app.js`)
     · `muted`·`playsinline`을 DOM 속성으로도 박고, 12채널 play()를 70ms 간격으로
       한 채널씩 시작한다. 막히면 곧바로 캔버스(MJPEG)로 보여 주고, 사용자가
       화면을 한 번 누르면 다시 재생한다(검은 화면으로 멈추지 않는다).
  4) **전송량·CPU 감축**(`sdi_monitor/server.py`·`channel.py`)
     · `<video>`로 보는 채널은 `/ws/video`가 1초에 한 장만 보낸다(수신 큐 정체 완화).
     · 워커도 그동안 JPEG는 4fps·판정은 4fps까지만 돈다(클립·폴백 품질은 유지).
  5) **기본 저장 목록(프리셋)** — 대구TBC·KNN·KBS 뉴스24·JCN 울산중앙방송·
     울산MBC 표준FM/FM4U를 더해 11개.

실제 방송사 주소는 이 환경에서 접속이 막히는 곳이 있어(포털·지역 이슈),
로컬 HTTP 서버로 만든 **진짜 HLS 3단 구조**로 같은 경로를 검증한다.
"""
from __future__ import annotations

import functools
import http.server
import socketserver
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import channel as chmod, server as srvmod, streamproxy
from sdi_monitor.config import BASE_DIR, DEFAULT_PRESETS, STORAGE, VERSION, Config
from sdi_monitor.server import create_app

STATIC = BASE_DIR / "static"
APP_JS = (STATIC / "app.js").read_text(encoding="utf-8")


# ------------------------------------------------------------------ 공통
@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("SDI_MONITOR_HOME", str(tmp_path / "home"))
    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    try:
        yield
    finally:
        STORAGE.set_root(old)


@pytest.fixture(scope="module")
def client():
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    with TestClient(app) as c:
        time.sleep(1.5)
        yield c


@pytest.fixture
def hls_site(tmp_path):
    """진짜 HLS 3단 구조(마스터 → 하위 → 세그먼트)를 로컬 HTTP로 제공한다."""
    root = tmp_path / "site"
    (root / "1_2").mkdir(parents=True)
    (root / "master.m3u8").write_text(
        "#EXTM3U\n"
        "#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=1660784,RESOLUTION=1280x720\n"
        "1_2/index.m3u8?tkn=3606281562\n", encoding="utf-8")
    (root / "1_2" / "index.m3u8").write_text(
        "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-KEY:METHOD=AES-128,URI=\"key.bin\"\n"
        "#EXTINF:4.0,\nseg0.ts\n#EXTINF:4.0,\nseg1.ts\n", encoding="utf-8")
    (root / "1_2" / "seg0.ts").write_bytes(b"SEG0" * 100)
    (root / "1_2" / "seg1.ts").write_bytes(b"SEG1" * 100)
    (root / "1_2" / "key.bin").write_bytes(b"0123456789abcdef")

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    handler.log_message = lambda *a, **k: None
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def _as_hls(client, ch: int, url: str):
    """시험용 — 채널의 소스를 잠깐 HLS 주소로 바꾼다."""
    w = client.app.state.engine.workers[ch]
    old = w.path
    w.path = url
    return w, old


# ------------------------------------------------------------------ 1) 버전·릴리즈 노트
def test_version_bumped():
    assert VERSION == "1.2.2"


def test_release_notes_exist():
    notes = (BASE_DIR / "RELEASE_NOTES_v1.1.18.md").read_text(encoding="utf-8")
    for token in ("계통도", "HLS", "자동재생", "프리셋"):
        assert token.lower() in notes.lower()


def test_readme_mentions_version():
    readme = (BASE_DIR / "README.md").read_text(encoding="utf-8")
    assert "1.2.0" in readme


# ------------------------------------------------------------------ 2) 플레이리스트 주소 바꾸기
def test_child_playlist_goes_to_stream_prefix():
    text = ("#EXTM3U\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=1660784\n"
            "1_2/index.m3u8?tkn=3606281562\n")
    body = streamproxy.rewrite_playlist(text, "https://cam.example.com/hls/index.m3u8",
                                        "/api/ch/9/seg?u=", "/api/ch/9/stream?u=")
    assert "/api/ch/9/stream?u=https%3A%2F%2Fcam.example.com%2Fhls%2F1_2%2Findex.m3u8%3Ftkn%3D3606281562" in body
    assert "/seg?u=" not in body          # 하위 플레이리스트는 /seg로 보내지 않는다


def test_segments_go_to_seg_prefix():
    text = "#EXTM3U\n#EXTINF:4.0,\nseg0.ts\n"
    body = streamproxy.rewrite_playlist(text, "https://cam.example.com/hls/1_2/index.m3u8",
                                        "/api/ch/9/seg?u=", "/api/ch/9/stream?u=")
    assert "/api/ch/9/seg?u=https%3A%2F%2Fcam.example.com%2Fhls%2F1_2%2Fseg0.ts" in body


def test_key_and_media_uris_use_seg_prefix():
    text = ('#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n'
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="audio/index.m3u8"\n'
            "#EXTINF:4.0,\nseg0.ts\n")
    body = streamproxy.rewrite_playlist(text, "https://cam.example.com/live/index.m3u8",
                                        "/seg?u=", "/stream?u=")
    assert '/seg?u=https%3A%2F%2Fcam.example.com%2Flive%2Fkey.bin' in body     # 키는 미디어
    assert '/stream?u=https%3A%2F%2Fcam.example.com%2Flive%2Faudio%2Findex.m3u8' in body


def test_rewrite_without_sub_prefix_keeps_one_prefix():
    body = streamproxy.rewrite_playlist("#EXTM3U\n1_2/index.m3u8\n", "https://a.example.com/x.m3u8",
                                        "/seg?u=")
    assert body.strip().endswith("/seg?u=https%3A%2F%2Fa.example.com%2F1_2%2Findex.m3u8")


def test_targetduration_and_comments_untouched():
    text = "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-ENDLIST\n"
    assert streamproxy.rewrite_playlist(text, "https://a.example.com/x.m3u8", "/seg?u=") == text


# ------------------------------------------------------------------ 3) HLS 3단 구조 (실제 HTTP)
def test_hls_chain_through_proxy(client, hls_site):
    """마스터 → 하위 → 세그먼트가 모두 우리 프록시를 거쳐 끝까지 이어진다.

    v1.1.17에서는 두 번째 단계(하위 플레이리스트)도 `/seg`로 나가 hls.js가
    안쪽 `.ts` 주소를 풀지 못했다('HLS 재생 실패').
    """
    w, old = _as_hls(client, 2, f"{hls_site}/master.m3u8")
    try:
        master = client.get("/api/ch/2/stream").text
        assert "/api/ch/2/stream?u=" in master, master
        sub_u = master.strip().splitlines()[-1].split("u=", 1)[1]

        child = client.get(f"/api/ch/2/stream?u={sub_u}")
        assert child.status_code == 200, child.text
        assert "#EXT-X-TARGETDURATION" in child.text
        assert "/api/ch/2/seg?u=" in child.text
        assert "/api/ch/2/stream?u=" not in child.text        # 세그먼트는 /seg로
        seg_u = child.text.strip().splitlines()[-1].split("u=", 1)[1]

        seg = client.get(f"/api/ch/2/seg?u={seg_u}")
        assert seg.status_code == 200
        assert seg.content == b"SEG1" * 100                   # 실제 바이트가 그대로 온다
        assert seg.headers["content-type"].startswith("video/mp2t")
    finally:
        w.path = old


def test_hls_key_is_reachable_through_proxy(client, hls_site):
    w, old = _as_hls(client, 5, f"{hls_site}/master.m3u8")
    try:
        master = client.get("/api/ch/5/stream").text
        sub_u = master.strip().splitlines()[-1].split("u=", 1)[1]
        child = client.get(f"/api/ch/5/stream?u={sub_u}").text
        key_line = [ln for ln in child.splitlines() if ln.startswith("#EXT-X-KEY")][0]
        key_u = key_line.split('URI="', 1)[1].rstrip('"').split("u=", 1)[1]
        r = client.get(f"/api/ch/5/seg?u={key_u}")
        assert r.status_code == 200 and r.content == b"0123456789abcdef"
    finally:
        w.path = old


# ------------------------------------------------------------------ 4) 전송량 감축
def test_still_interval_constant():
    assert srvmod.HV_STILL_INTERVAL == 1.0


def test_ws_video_throttles_html5_channel(client):
    """<video>로 보는 채널은 /ws/video가 1초에 한 장만 보낸다 — 큐 정체 완화."""
    client.post("/api/ch/1/html5", json={"on": True})
    try:
        got = 0
        with client.websocket_connect("/ws/video") as ws:
            end = time.time() + 2.4
            while time.time() < end:
                msg = ws.receive_bytes()
                if msg and msg[0] == 1:
                    got += 1
        assert got <= 5, f"<video> 재생 중인데 {got}장 — 1초 1장으로 줄어야 한다"
    finally:
        client.post("/api/ch/1/html5", json={"on": False})


def test_ws_video_full_rate_without_html5(client):
    got = 0
    with client.websocket_connect("/ws/video") as ws:
        end = time.time() + 2.0
        while time.time() < end:
            msg = ws.receive_bytes()
            if msg and msg[0] == 1:
                got += 1
    assert got >= 6, f"MJPEG 감시 중에는 계속 보내야 한다({got}장)"


def test_html5_light_worker_profile_constants():
    assert chmod.HSV_LIGHT_JPEG_FPS <= 2.0
    assert chmod.HSV_LIGHT_ANALYZE_FPS <= 2.0
    # v1.2.0 — 판정용 프로파일도 320×180·2fps로 낮쳤다(브라우저가 원본을 그리고 있다).
    prof = chmod.ChannelWorker.analysis_profile({"height": 1080, "fps": 30, "quality": 80})
    assert prof["fps"] == 2 and prof["height"] == 180 and prof["width"] == 320


# ------------------------------------------------------------------ 5) 기본 프리셋
def test_default_presets_include_requested_broadcasters():
    names = [p["name"] for p in DEFAULT_PRESETS]
    for want in ("UBC 울산방송", "대구방송 TBC", "KNN 부산경남", "KBS 뉴스 24",
                 "JCN 울산중앙방송", "울산MBC 표준FM", "울산MBC FM4U",
                 "UBC GreenFM", "KBC 광주방송", "G1 강원민방", "웹라디오 포털"):
        assert want in names, f"{want} 빠짐"
    assert len(DEFAULT_PRESETS) == 11
    tags = {p["name"]: p["tag"] for p in DEFAULT_PRESETS}
    assert tags["울산MBC 표준FM"] == "라디오" and tags["KNN 부산경남"] == "TV"


def test_presets_api_lists_new_list(client):
    j = client.get("/api/presets").json()
    names = [p["name"] for p in j["presets"]]
    assert "대구방송 TBC" in names and "KNN 부산경남" in names
    urls = {p["name"]: p["url"] for p in j["presets"]}
    assert urls["KNN 부산경남"].endswith("knntv/tv/playlist.m3u8")
    assert urls["울산MBC FM4U"].endswith("FM4U/FM4U/playlist.m3u8")


# ------------------------------------------------------------------ 6) 화면 코드 (정적 검사)
def test_diagram_video_loop_present():
    assert "requestAnimationFrame(dgVideoDraw)" in APP_JS
    assert "ctx.drawImage(v, 0, 0, cv.width, cv.height)" in APP_JS
    assert "function dgVideoKick" in APP_JS and "dgVideoStop" in APP_JS


def test_diagram_loop_runs_on_diagram_view():
    assert "if (v === 'diagram') dgVideoKick(); else dgVideoStop();" in APP_JS
    assert "if (S.view !== 'diagram' || DGV.raf) return;" in APP_JS


def test_canvas_draw_skips_only_while_video_paints():
    assert "function hvDrawing(ch)" in APP_JS
    assert "if (hvDrawing(ch)) return;" in APP_JS        # drawFrame
    assert "if (hvDrawing(ch)) continue;" in APP_JS      # paintLatest
    assert "if (typeof HV !== 'undefined' && HV.on[ch]) return;" not in APP_JS


def test_video_element_is_muted_and_staggered():
    assert "playsinline muted preload=\"auto\"" in APP_JS
    assert "el.setAttribute('muted', '')" in APP_JS
    assert "el.setAttribute('playsinline', '')" in APP_JS
    assert "gap: 70" in APP_JS                            # 채널당 70ms 시차
    assert "function hvSchedulePlay" in APP_JS


def test_blocked_autoplay_falls_back_to_canvas_and_retries_on_gesture():
    assert "function hvBlocked" in APP_JS
    assert "MJPEG로 보는 중 — 누르면 영상 재생" in APP_JS
    assert "function hvRetryFromGesture" in APP_JS
    assert "document.addEventListener(ev, () => hvRetryFromGesture(), true)" in APP_JS


def test_diagram_state_exposed_for_ui_test():
    assert "window.__sdiDiagramVideo" in APP_JS
