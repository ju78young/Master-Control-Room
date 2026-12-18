"""v1.2.0 시험 — 성능 최적화 · [절약 모드] · HLS Keep-Alive/세그먼트 캐시 · 외부 VPN 안내.

이번 판에서 바꾼 것

  1) **백엔드 이중 디코딩·JPEG 부하 절감**(`sdi_monitor/channel.py`)
     · `<video>` 재생 중인 채널은 **320×180 · 2fps**로만 판정한다(화면은 브라우저가 원본).
     · 웹 접속자가 **0명**이면 프리뷰 JPEG를 1초 2장으로 줄이고, 1명 붙으면 즉시 정상 속도.
     · 축소는 정말 필요할 때만(JPEG·분석 차례) 한다.
     · 로고 검사는 360p로 따로 — 참조 로고가 화면보다 커져 오판하지 않게.
  2) **계통도 `<canvas>` 복사 30fps 제한**(`static/app.js`) — 60fps 복사로 GPU를 두 배 쓰던 것.
  3) **HLS Keep-Alive + 세그먼트 5초 캐시**(`sdi_monitor/streamproxy.py`·`server.py`)
     · 연결 풀 재사용, 같은 세그먼트는 여러 기기가 봐도 외부 요청 1번.
  4) **[고화질] ↔ [절약 모드]**(`static/app.js`·`index.html`·`server.py`)
     · 절약 모드는 타일 원본 스트림을 끄고 `/ws/video?saver=1`(채널당 1초 2장)만 받는다.
  5) **외부 VPN 접속 안내**(설정 화면 QR 카드 + README).
"""
from __future__ import annotations

import functools
import http.server
import socketserver
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from sdi_monitor import channel as chmod, server as srvmod, streamproxy
from sdi_monitor.config import BASE_DIR, STORAGE, VERSION, Config
from sdi_monitor.server import create_app

STATIC = BASE_DIR / "static"
APP_JS = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX_HTML = (STATIC / "index.html").read_text(encoding="utf-8")
README = (BASE_DIR / "README.md").read_text(encoding="utf-8")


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


@pytest.fixture(scope="module")
def cfg():
    return Config()


def frame(w: int = 640, h: int = 360) -> np.ndarray:
    """판정·인코딩이 도는 최소 프레임(회색 + 사각형 몇 개)."""
    img = np.full((h, w, 3), 40, np.uint8)
    img[20:120, 30:200] = (90, 120, 160)
    return img


def _worker(config, ch: int = 1) -> chmod.ChannelWorker:
    return chmod.ChannelWorker(config.channel(ch), config)


def _pump(w: chmod.ChannelWorker, seconds: float, fps: float = 15.0) -> None:
    """초당 fps로 프레임을 밀어 넣는다(수신 루프 대신 _process를 직접 부른다)."""
    img = frame()
    t0 = time.time()
    n = int(round(seconds * fps))
    for i in range(n):
        w._process(img.copy(), t0 + i / fps)


# ------------------------------------------------------------------ 1) 버전·문서
def test_version_bumped():
    assert VERSION == "1.2.2"


def test_release_notes_exist():
    notes = (BASE_DIR / "RELEASE_NOTES_v1.2.0.md").read_text(encoding="utf-8")
    for token in ("320×180", "2fps", "절약 모드", "Keep-Alive", "VPN", "30fps"):
        assert token in notes, f"{token} 빠짐"


def test_readme_mentions_version_and_new_features():
    assert "1.2.0" in README
    assert "절약 모드" in README
    assert "8080" in README and "VPN" in README


def test_index_has_quality_toggle_button():
    assert 'id="btn-quality"' in INDEX_HTML
    assert ">고화질</button>" in INDEX_HTML
    assert ">v1.2.2</span>" in INDEX_HTML


# ------------------------------------------------------------------ 2) 판정 프로파일 320×180·2fps
def test_analysis_profile_is_320x180_2fps():
    prof = chmod.ChannelWorker.analysis_profile({"height": 1080, "fps": 30, "quality": 80})
    assert (prof["width"], prof["height"]) == (320, 180)
    assert prof["fps"] == 2.0 and prof["html5"] is True
    assert prof["quality"] <= 45


def test_light_constants():
    assert chmod.HSV_LIGHT_JPEG_FPS == 2.0
    assert chmod.HSV_LIGHT_ANALYZE_FPS == 2.0
    assert chmod.IDLE_JPEG_FPS == 2.0
    assert chmod.LOGO_CHECK_HEIGHT == 360


def test_html5_mode_uses_low_profile(store):
    w = _worker(Config())
    try:
        w.set_html5(True)
        assert w._profile["height"] == 180 and w._profile["fps"] == 2.0
    finally:
        w.set_html5(False)
        w.stop()


def test_logo_frame_keeps_360p(store):
    w = _worker(Config())
    try:
        small = frame(1280, 720)
        out = w._logo_frame(small)
        assert out.shape[0] == chmod.LOGO_CHECK_HEIGHT
        assert out.shape[1] == 640
        assert w._logo_frame(frame(320, 180)).shape[0] == 180      # 이미 작으면 그대로
    finally:
        w.stop()


# ------------------------------------------------------------------ 3) 접속자 0명 · <video> 재생 중 부하
def test_idle_channel_encodes_two_jpeg_per_second(store):
    """아무도 화면을 받지 않으면 JPEG는 1초 2장 — 인코딩 CPU를 아낀다."""
    w = _worker(Config())
    try:
        assert w.preview_needed() is False
        _pump(w, 2.0)
        made = int(w.stats.get("jpeg", 0))
        assert 2 <= made <= 6, f"접속자 0명인데 {made}장(2초) — 2fps로 줄어야 한다"
        assert w.stats.get("idle_preview") == 1
    finally:
        w.stop()


def test_viewer_restores_full_rate_immediately(store):
    """1명 붙으면 곧바로 정상 속도 — 끊긴 화면이 생기지 않게 다음 프레임을 바로 낸다."""
    w = _worker(Config())
    try:
        _pump(w, 1.0)
        idle = int(w.stats.get("jpeg", 0))
        w.set_video_viewers(1)
        assert w.preview_needed() is True
        assert w._jpeg_due == 0.0, "접속 즉시 내보낼 준비가 되어야 한다"
        before = int(w.stats.get("jpeg", 0))
        _pump(w, 1.0)
        busy = int(w.stats.get("jpeg", 0)) - before
        assert busy >= 8, f"접속 후 1초에 {busy}장 — 정상 속도(15fps)로 돌아와야 한다"
        assert busy > idle
        assert "idle_preview" not in w.stats
    finally:
        w.set_video_viewers(0)
        w.stop()


def test_mjpeg_subscriber_also_counts_as_demand(store):
    w = _worker(Config())
    try:
        w.mjpeg_connected()
        assert w.preview_needed() is True
        w.mjpeg_disconnected()
        assert w.preview_needed() is False
    finally:
        w.stop()


def test_html5_mode_throttles_jpeg_and_analysis(store):
    """브라우저가 원본을 그리는 동안 서버는 320×180·2fps로만 판정한다."""
    w = _worker(Config())
    try:
        w.set_video_viewers(1)          # 화면은 붙어 있지만
        w.set_html5(True)               # 이 채널은 <video>로 직접 재생 중
        before = int(w.stats.get("jpeg", 0))
        _pump(w, 2.0)
        made = int(w.stats.get("jpeg", 0)) - before
        assert 2 <= made <= 6, f"<video> 재생 중 {made}장(2초) — 2fps여야 한다"
        assert w.stats.get("html5_light") == 1
        assert w._profile["height"] == 180
    finally:
        w.set_html5(False)
        w.set_video_viewers(0)
        w.stop()


def test_resize_only_when_needed(store):
    """축소는 JPEG·분석 차례에만 — 프레임마다 1080p→480p를 하지 않는다."""
    w = _worker(Config())
    try:
        big = frame(1920, 1080)
        t0 = time.time()
        for i in range(30):             # 0.5초(15fps) — JPEG 15장 + 분석 2~3번
            w._process(big.copy(), t0 + i / 15.0)
        resized = int(w.stats.get("resized", 0))
        assert resized <= 24, f"0.5초에 축소 {resized}번 — 필요할 때만 해야 한다"
        assert resized >= 2
    finally:
        w.stop()


def test_ring_keeps_20s_clip_frames_in_light_mode(store):
    """<video> 재생 중에도 링에는 클립용 프레임이 쌓인다(20초 증거 유지)."""
    w = _worker(Config())
    try:
        w.set_html5(True)
        _pump(w, 3.0)
        assert len(w.ring) >= 4, f"링에 {len(w.ring)}장 — 2fps로도 클립은 남아야 한다"
        assert w.jpeg and len(w.jpeg) > 100
    finally:
        w.set_html5(False)
        w.stop()


# ------------------------------------------------------------------ 4) 계통도 복사 제한 (v1.2.0 → v1.2.2 적응형)
def test_diagram_copy_limited_to_30fps():
    """v1.2.2 — 33ms은 '가장 빠른' 간격이고, 실제 간격은 한 바퀴 비용으로 정한다.

    1080p 8채널처럼 복사가 무거우면 간격을 늘리고(메인 스레드 점유율 50% 이하),
    채널을 절반씩 나눠 돌려 한 번에 50ms를 넘기지 않는다 — 버튼 클릭이 밀리지 않게.
    """
    assert "const DGV_MIN_MS = 33;" in APP_JS
    assert "DGV.gap = Math.max(DGV_MIN_MS" in APP_JS
    assert "DGV.last = t;" in APP_JS
    assert "requestAnimationFrame(dgVideoDraw)" in APP_JS
    assert "const DGV_BUDGET_MS = 45;" in APP_JS
    assert "if (S.view !== 'diagram' || document.hidden)" in APP_JS
    assert "DGV.split *= 2" in APP_JS          # 무거우면 채널을 나눠 그린다
    assert "chans[(DGV.cursor + k) % n]" in APP_JS   # 라운드로빈
    assert "dgFitCanvas(cv);" in APP_JS         # 그리기 판을 네모칸 크기에 맞춘다


def test_diagram_loop_still_runs_and_stops():
    assert "if (v === 'diagram') dgVideoKick(); else dgVideoStop();" in APP_JS
    assert "DGV.last = 0;" in APP_JS


# ------------------------------------------------------------------ 5) 절약 모드 (화면 코드)
def test_quality_toggle_code_present():
    assert "const QL = { mode: 'full'" in APP_JS
    assert "localStorage.getItem(QL.key) === 'saver' ? 'saver' : 'full'" in APP_JS
    assert "localStorage.setItem(QL.key, next)" in APP_JS
    assert "safeBind('#btn-quality', () => qlSet(qlSaver() ? 'full' : 'saver'))" in APP_JS
    assert "window.__sdiQuality" in APP_JS


def test_saver_mode_skips_video_tiles():
    assert "if (qlSaver()) {" in APP_JS
    assert "connectVideo();                       // ?saver= 를 붙여 다시 연결한다" in APP_JS
    assert "const q = qlSaver() ? '?saver=1' : '';" in APP_JS
    assert "if (qlSaver()) return;" in APP_JS          # hvRetryChannel / hvAttemptPlay


def test_zoom_keeps_original_video_with_note():
    assert "이 확대 화면만 원본 영상으로 봅니다" in APP_JS


# ------------------------------------------------------------------ 6) /ws/video 절약 모드 속도
def test_saver_interval_constant():
    assert srvmod.SAVER_INTERVAL == 0.5
    assert srvmod.HV_STILL_INTERVAL == 1.0


def test_ws_video_saver_sends_two_per_second(client):
    """절약 모드 연결은 채널당 1초 2장만 받는다(사옥 간·VPN 대역폭)."""
    got = 0
    with client.websocket_connect("/ws/video?saver=1") as ws:
        end = time.time() + 2.4
        while time.time() < end:
            msg = ws.receive_bytes()
            if msg and msg[0] == 1:
                got += 1
    assert got <= 7, f"절약 모드인데 CH1 {got}장 — 1초 2장으로 제한되어야 한다"


def test_ws_video_full_rate_by_default(client):
    got = 0
    with client.websocket_connect("/ws/video") as ws:
        end = time.time() + 2.0
        while time.time() < end:
            msg = ws.receive_bytes()
            if msg and msg[0] == 1:
                got += 1
    assert got >= 6, f"고화질 모드에서는 계속 보내야 한다({got}장)"


def test_engine_tracks_video_viewers(client):
    eng = client.app.state.engine
    base = eng.video_viewers
    with client.websocket_connect("/ws/video"):
        time.sleep(0.3)
        assert eng.video_viewers == base + 1
        for w in eng.workers.values():
            assert w.viewer_counts()["viewers"] == base + 1
    time.sleep(0.3)
    assert eng.video_viewers == base


def test_state_exposes_video_viewers(client):
    j = client.get("/api/state").json()
    assert "video_viewers" in j


# ------------------------------------------------------------------ 7) HLS 세그먼트 캐시
class _CountingSite:
    """로컬 HLS 사이트 — 외부 요청 횟수와 출발 포트를 기록한다."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.hits: list[str] = []
        self.ports: list[int] = []
        counter = self

        class Handler(http.server.SimpleHTTPRequestHandler):
            protocol_version = "HTTP/1.1"      # Keep-Alive가 실제로 일어나는 조건(실제 방송사 서버와 같음)

            def log_message(self, *a, **k):        # 조용히
                pass

            def do_GET(self):                      # noqa: N802 — 표준 이름
                counter.hits.append(self.path)
                counter.ports.append(self.client_address[1])
                super().do_GET()

        handler = functools.partial(Handler, directory=str(root))
        self.httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def count(self, name: str) -> int:
        return sum(1 for h in self.hits if h.endswith(name))


@pytest.fixture
def hls_site(tmp_path):
    root = tmp_path / "site"
    (root / "1_2").mkdir(parents=True)
    (root / "master.m3u8").write_text(
        "#EXTM3U\n"
        "#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=1660784,RESOLUTION=1280x720\n"
        "1_2/index.m3u8\n", encoding="utf-8")
    (root / "1_2" / "index.m3u8").write_text(
        "#EXTM3U\n#EXT-X-TARGETDURATION:4\n"
        "#EXTINF:4.0,\nseg0.ts\n#EXTINF:4.0,\nseg1.ts\n", encoding="utf-8")
    (root / "1_2" / "seg0.ts").write_bytes(b"SEG0" * 2000)
    (root / "1_2" / "seg1.ts").write_bytes(b"SEG1" * 2000)
    site = _CountingSite(root)
    try:
        yield site
    finally:
        site.close()


def _as_hls(client, ch: int, url: str):
    w = client.app.state.engine.workers[ch]
    old = w.path
    w.path = url
    return w, old


def test_segment_cache_shares_one_upstream_fetch(client, hls_site):
    """두 기기가 같은 세그먼트를 달라도 외부 스트림은 한 번만 받는다."""
    client.app.state.seg_cache.clear()
    w, old = _as_hls(client, 6, f"{hls_site.base}/master.m3u8")
    try:
        master = client.get("/api/ch/6/stream").text
        sub_u = master.strip().splitlines()[-1].split("u=", 1)[1]
        child = client.get(f"/api/ch/6/stream?u={sub_u}").text
        seg_u = [ln for ln in child.splitlines() if ln.endswith("seg0.ts")][0].split("u=", 1)[1]

        first = client.get(f"/api/ch/6/seg?u={seg_u}")
        second = client.get(f"/api/ch/6/seg?u={seg_u}")
        assert first.status_code == 200 and second.status_code == 200
        assert first.content == second.content == b"SEG0" * 2000
        assert first.headers.get("x-segment-cache") == "miss"
        assert second.headers.get("x-segment-cache") == "hit"
        assert hls_site.count("seg0.ts") == 1, f"외부 요청 {hls_site.count('seg0.ts')}회 — 한 번이어야 한다"
        assert second.headers["content-length"] == str(len(b"SEG0" * 2000))
    finally:
        w.path = old


def test_segment_cache_expires(monkeypatch, client, hls_site):
    """TTL이 지나면 다시 받는다(방송은 계속 흐르므로 오래된 세그먼트를 주면 안 된다)."""
    client.app.state.seg_cache.clear()
    cache = streamproxy.SegmentCache(ttl=0.2)
    cache.put("k", b"abc", {"content-type": "video/mp2t"})
    assert cache.get("k") is not None
    time.sleep(0.25)
    assert cache.get("k") is None
    assert cache.hits == 1 and cache.misses == 1


def test_segment_cache_memory_cap():
    cache = streamproxy.SegmentCache(ttl=5.0, max_bytes=1000)
    for i in range(10):
        assert cache.put(f"k{i}", b"x" * 300)
    assert cache.bytes_used <= 1000
    assert cache.stats()["items"] <= 3


def test_segment_cache_skips_huge_items():
    cache = streamproxy.SegmentCache(ttl=5.0)
    big = b"x" * (streamproxy.SEG_CACHE_ITEM_MAX + 1)
    assert cache.put("big", big) is False
    assert cache.stats()["items"] == 0


def test_proxy_stats_endpoint(client):
    j = client.get("/api/proxy/stats").json()
    assert j["ok"] is True and "segments" in j and "video_viewers" in j


# ------------------------------------------------------------------ 8) Keep-Alive 연결 재사용
def test_keep_alive_reuses_connection(hls_site):
    """같은 방송사 서버로 이어지는 요청이 연결을 다시 열지 않는다(출발 포트가 하나)."""
    streamproxy.reset_session()
    url = f"{hls_site.base}/1_2/seg1.ts"
    for _ in range(2):
        r = streamproxy.open_stream(url)
        try:
            assert r.status_code == 200
            assert len(r.content) == len(b"SEG1" * 2000)
        finally:
            r.close()
    ports = {p for p in hls_site.ports}
    assert len(ports) == 1, f"출발 포트 {ports} — Keep-Alive로 재사용되어야 한다"


def test_session_is_singleton():
    streamproxy.reset_session()
    a = streamproxy.session()
    b = streamproxy.session()
    assert a is b
    adapter = a.get_adapter("https://example.com")
    assert getattr(adapter, "_pool_maxsize", 0) >= 2
