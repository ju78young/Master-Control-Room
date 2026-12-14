"""v1.1.16 시험 — 멀티뷰어 레이아웃 15종(4×3 포함) + 맥(macOS) 인터넷 주소 '무신호' 수정.

이번 판에서 생긴 것

  1) **레이아웃 템플릿 15종** — 균등 6(2×2·3×2·4×2·3×3·**4×3**·4×4) + 대형 강조 6
     (듀얼·1+3·1+4·1+5·1+7·2+8) + PGM 3. 정의는 `sdi_monitor/layouts.py` 한 곳이고
     서버가 `/api/settings`의 `layout_templates`로 화면에 내려 준다(화면·서버 목록 불일치 방지).
  2) **맥에서 인터넷 주소가 '무신호'** — 윈도우는 파이썬 ssl이 윈도우 인증서 저장소를 읽지만,
     맥 `.app`에는 그 경로가 없어 `SSL: CERTIFICATE_VERIFY_FAILED`로 조용히 실패했다.
       · `certs.configure()`가 SSL_CERT_FILE·REQUESTS_CA_BUNDLE·CURL_CA_BUNDLE을 certifi로 맞춘다
         → yt-dlp(파이썬 ssl)·OpenCV FFmpeg·PyAV·앱 내장 FFmpeg가 같은 인증서를 본다
       · 그래도 OpenCV가 원격 주소를 못 열면 **FFmpeg 파이프 폴백**으로 받는다
       · 실패 이유를 타일·입력 화면·`/api/system/probe-url`로 그대로 보여 준다

실제 맥·유튜브·SDI 보드는 이 환경에 없어, 같은 실패 모양(인증서·cv2 열기 실패)을
환경변수·모의 카메라·로컬 HTTP 서버로 재현해 검증한다.
"""
from __future__ import annotations

import functools
import http.server
import json
import os
import re
import socket
import socketserver
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import certs, config as cfgmod, layouts, sources
from sdi_monitor.config import BASE_DIR, SAMPLES_DIR, STORAGE, VERSION, Config
from sdi_monitor.server import create_app

STATIC = BASE_DIR / "static"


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


@pytest.fixture
def config(store):
    return Config()


@pytest.fixture
def http_media():
    """samples 폴더를 로컬 HTTP로 제공 — 인터넷 없이 '원격 스트림'을 만든다."""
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


def _client() -> TestClient:
    return TestClient(create_app(Config()))


# ------------------------------------------------------------------ 1) 버전·릴리즈 노트
def test_version_bumped():
    assert VERSION >= "1.1.16"


def test_release_notes_exist():
    notes = (BASE_DIR / "RELEASE_NOTES_v1.1.16.md").read_text(encoding="utf-8")
    for token in ("4×3", "레이아웃", "맥", "인증서", "무신호"):
        assert token in notes, token


# ------------------------------------------------------------------ 2) 레이아웃 표
def test_layout_table_is_valid():
    assert layouts.check() == []


def test_fifteen_templates_in_three_groups():
    metas = layouts.meta()
    assert len(metas) == 15
    assert [m["key"] for m in metas] == layouts.LAYOUT_ORDER
    groups = {}
    for m in metas:
        groups.setdefault(m["group_label"], []).append(m["key"])
    assert list(groups) == ["균등 분할", "대형 강조", "PGM·Preview"]
    assert len(groups["균등 분할"]) == 6 and len(groups["대형 강조"]) == 6
    assert len(groups["PGM·Preview"]) == 3


def test_even_grids_cover_requested_sizes():
    want = {"even-2x2": (2, 2, 4), "even-3x2": (3, 2, 6), "even-2x4": (4, 2, 8),
            "even-3x3": (3, 3, 9), "even-4x3": (4, 3, 12), "even-4x4": (4, 4, 16)}
    for key, (cols, rows, slots) in want.items():
        lay = layouts.LAYOUTS[key]
        assert (lay["cols"], lay["rows"], len(lay["tiles"])) == (cols, rows, slots), key


def test_4x3_is_twelve_channel_and_labelled():
    lay = layouts.layout("even-4x3")
    assert lay["cols"] == 4 and lay["rows"] == 3
    assert len(lay["tiles"]) == 12
    assert "4×3" in lay["label"] and "12채널" in lay["desc"]


def test_multiviewer_presets_exist():
    keys = set(layouts.LAYOUTS)
    for key in ("mv-dual", "mv-1plus3", "mv-1plus4", "mv-1plus5", "mv-1plus7", "mv-2plus8"):
        assert key in keys, key
        assert any(len(t) == 4 for t in layouts.LAYOUTS[key]["tiles"])
    # '큰 화면 하나' 프리셋은 실제로 여러 칸을 차지한다
    big = layouts.LAYOUTS["mv-1plus7"]["tiles"][0]
    assert (big[2] - big[0] + 1, big[3] - big[1] + 1) == (2, 2)
    assert len(layouts.LAYOUTS["mv-2plus8"]["big_slots"]) == 2


def test_tiles_never_overlap_and_fill_grid():
    for key in layouts.LAYOUT_ORDER:
        lay = layouts.LAYOUTS[key]
        cols, rows = lay["cols"], lay["rows"]
        seen = set()
        for c1, r1, c2, r2 in lay["tiles"]:
            for c in range(c1, c2 + 1):
                for r in range(r1, r2 + 1):
                    assert (c, r) not in seen, f"{key} 겹침"
                    seen.add((c, r))
        assert len(seen) == cols * rows, key


def test_aliases_keep_old_settings():
    assert layouts.normalize_key("even-4x2") == "even-2x4"
    assert layouts.normalize_key("4x3") == "even-4x3"
    assert layouts.normalize_key("auto") == "even-2x4"
    assert layouts.normalize_key("nope") == layouts.DEFAULT_LAYOUT


def test_assign_pins_pgm_to_big_tile():
    out = layouts.assign([1, 2, 3, 4, 5, 6, 7, 8], "pgm-center", pgm=1, pvw=2)
    assert out["tiles"][0]["ch"] == 1                     # 대형 타일 = PGM
    assert [t["ch"] for t in out["tiles"]].count(1) == 1
    assert out["strip"] == [] or all(c not in (1,) for c in out["strip"])
    seq = [t["ch"] for t in out["tiles"] if t["ch"]]
    assert sorted(seq) == list(range(1, min(8, len(out["tiles"])) + 1))


def test_assign_puts_overflow_into_strip():
    out = layouts.assign(list(range(1, 17)), "even-2x2")
    assert len(out["tiles"]) == 4
    assert out["strip"] == list(range(5, 17))


def test_pgm_preview_slots():
    lay = layouts.LAYOUTS["pgm-preview"]
    assert lay["big_slots"] == [0, 1] and lay["pvw_slot"] == 1
    out = layouts.assign([1, 2, 3, 4], "pgm-preview", pgm=1, pvw=2)
    assert out["tiles"][0]["ch"] == 1 and out["tiles"][1]["ch"] == 2


# ------------------------------------------------------------------ 3) 설정·API
def test_display_settings_accept_new_layout(config):
    d = config.set_display_settings({"layout": "even-4x3"})
    assert d["layout"] == "even-4x3"
    assert config.display_settings()["layout"] == "even-4x3"


def test_display_settings_accept_alias(config):
    assert config.set_display_settings({"layout": "even-4x2"})["layout"] == "even-2x4"


def test_display_settings_reject_unknown(config):
    with pytest.raises(ValueError):
        config.set_display_settings({"layout": "even-9x9"})


def test_layout_meta_has_geometry():
    metas = Config.layout_meta()
    assert len(metas) == 15
    for m in metas:
        assert m["cols"] >= 1 and m["rows"] >= 1
        assert m["slots"] == len(m["tiles"])
        assert all(len(t) == 4 for t in m["tiles"])
        assert m["group_label"]


def test_api_settings_sends_layout_templates(store):
    c = _client()
    j = c.get("/api/settings").json()
    metas = j["layout_templates"]
    assert len(metas) == 15
    four_by_three = next(m for m in metas if m["key"] == "even-4x3")
    assert four_by_three["slots"] == 12 and four_by_three["tiles"]
    r = c.post("/api/settings", json={"display": {"layout": "mv-1plus7"}})
    assert r.status_code == 200 and r.json()["display"]["layout"] == "mv-1plus7"


def test_old_saved_layout_still_loads(store):
    """옛 settings.json에 even-2x4·pgm-center가 그대로 있어도 기본값으로 떨어지지 않는다."""
    cfg = Config()
    cfg.settings["display"] = {"layout": "pgm-center"}
    assert cfg.display_settings()["layout"] == "pgm-center"


# ------------------------------------------------------------------ 4) 화면 연결
def _js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC / "style.css").read_text(encoding="utf-8")


def _html() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def test_js_layout_keys_match_server_table():
    js = _js()
    m = re.search(r"const LAYOUT_KEYS = \[(.*?)\];", js, re.S)
    assert m, "LAYOUT_KEYS를 찾지 못했습니다"
    keys = re.findall(r"'([a-z0-9\-]+)'", m.group(1))
    assert keys == layouts.LAYOUT_ORDER


def test_js_renders_tiles_from_server_meta():
    js = _js()
    for needle in ("indexLayoutDefs", "S.layoutMeta", "layoutMini", "fillLayoutSelect",
                   "gridColumn", "slotMap", "빈 칸"):
        assert needle in js, needle
    # 레이아웃 선택지는 더 이상 HTML에 박아 두지 않고 서버 목록으로 채운다
    assert "<optgroup" in js


def test_html_has_layout_mini_and_select():
    html = _html()
    for needle in ('id="layout-select"', 'id="layout-mini"', 'id="layout-pick"'):
        assert needle in html, needle


def test_css_has_mini_preview_styles():
    css = _css()
    for needle in (".lv-mini", ".lv-grid", ".lv-card", ".cell.empty"):
        assert needle in css, needle


def test_js_shows_source_error_in_tile():
    js = _js()
    assert "ch.error" in js
    assert "무신호 원인" in js


# ------------------------------------------------------------------ 5) 인증서(맥 무신호 원인)
def test_ca_bundle_is_certifi_file():
    path = certs.ca_bundle()
    assert path and Path(path).is_file()
    assert "cacert.pem" in Path(path).name


def test_configure_sets_ssl_env(monkeypatch):
    for key in certs.ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(certs, "_applied", None)
    out = certs.configure()
    assert out["ok"] is True
    for key in certs.ENV_KEYS:
        assert os.environ[key] == out["ca_bundle"], key
    # 두 번째 호출은 다시 쓰지 않는다(멱등)
    again = certs.configure()
    assert again["set"] == out["set"]


def test_configure_keeps_user_choice(monkeypatch, tmp_path):
    mine = tmp_path / "my-ca.pem"
    mine.write_text("dummy", encoding="utf-8")
    monkeypatch.setattr(certs, "_applied", None)
    monkeypatch.setenv("SSL_CERT_FILE", str(mine))
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    out = certs.configure(force=True)
    assert "SSL_CERT_FILE" in out["kept"]
    assert os.environ["SSL_CERT_FILE"] == str(mine)
    assert "REQUESTS_CA_BUNDLE" in out["set"]


def test_info_reports_applied(monkeypatch):
    monkeypatch.setattr(certs, "_applied", None)
    certs.configure(force=True)
    info = certs.info()
    assert info["applied"] is True
    assert info["env"]["SSL_CERT_FILE"]


def test_opencv_ssl_context_uses_env(monkeypatch, tmp_path):
    """OpenCV·FFmpeg는 SSL_CERT_FILE을 읽는다 — 값이 없으면 https가 인증서에서 막힌다.

    실제 OpenCV를 부르지 않고, 실행 환경변수만 확인한다(맥·리눅스 공통 경로).
    """
    monkeypatch.setattr(certs, "_applied", None)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    certs.configure(force=True)
    assert Path(os.environ["SSL_CERT_FILE"]).is_file()


def test_entrypoint_configures_certs():
    main_src = (BASE_DIR / "sdi_monitor" / "__main__.py").read_text(encoding="utf-8")
    assert "configure_certs" in main_src and "certs" in main_src
    proc_src = (BASE_DIR / "sdi_monitor" / "channel.py").read_text(encoding="utf-8")
    assert "configure_certs" in proc_src
    src_src = (BASE_DIR / "sdi_monitor" / "sources.py").read_text(encoding="utf-8")
    assert "configure_certs" in src_src


def test_selfcheck_has_ssl_and_ytdlp_items():
    from sdi_monitor.selfcheck import run_self_check

    assert run_self_check(Config()) == 0
    src = (BASE_DIR / "sdi_monitor" / "selfcheck.py").read_text(encoding="utf-8")
    assert "SSL 인증서 환경" in src and "yt-dlp(유튜브)" in src


# ------------------------------------------------------------------ 6) 원인 안내·연결 확인
def test_explain_error_korean_hints():
    assert "인증서" in sources.explain_error(
        "tls: error:1416F086:SSL routines:tls_process_server_certificate:"
        "certificate verify failed")
    assert "403" in sources.explain_error("Server returned 403 Forbidden")
    assert "404" in sources.explain_error("Error opening input: Server returned 404 Not Found")
    assert "유튜브" in sources.explain_error("ERROR: Unable to extract nsig")


def test_probe_stream_local_http(http_media):
    out = sources.probe_stream(f"{http_media}/ch1.mp4", timeout=10)
    assert out["ok"] is True, out
    assert "연결" in out["detail"]


def test_probe_stream_reports_404(http_media):
    out = sources.probe_stream(f"{http_media}/nope-does-not-exist.mp4", timeout=10)
    assert out["ok"] is False
    assert "404" in out["hint"] or "404" in out["detail"]


def test_probe_stream_local_file_not_probed():
    out = sources.probe_stream(str(SAMPLES_DIR / "ch1.mp4"))
    assert out["ok"] is True and "로컬" in out["detail"]


def test_api_probe_url(store, http_media):
    c = _client()
    j = c.post("/api/system/probe-url", json={"url": f"{http_media}/ch2.mp4"}).json()
    assert j["ok"] is True and j["resolved"].endswith("ch2.mp4")
    bad = c.post("/api/system/probe-url", json={"url": f"{http_media}/none.mp4"}).json()
    assert bad["ok"] is False and bad["hint"]
    r = c.post("/api/system/probe-url", json={"url": "  "})
    assert r.status_code == 400


# ------------------------------------------------------------------ 7) FFmpeg 파이프 폴백
def _worker(config, url: str, ch: int = 1):
    from sdi_monitor.channel import ChannelWorker

    cfg = config.channel(ch)
    cfg.update({"source": url, "kind": "url", "mode": "file"})
    return ChannelWorker(cfg, config)


def test_pipe_command_reads_rawvideo():
    from sdi_monitor.channel import ChannelWorker

    assert hasattr(ChannelWorker, "build_pipe_cmd")
    w = ChannelWorker.__new__(ChannelWorker)                          # 명령만 만든다
    cmd = ChannelWorker.build_pipe_cmd(w, "https://example.com/live.m3u8",
                                       "/bundle/ffmpeg", 854, 480, 15)
    joined = " ".join(cmd)
    assert cmd[0] == "/bundle/ffmpeg"
    assert "https://example.com/live.m3u8" in cmd
    assert "rawvideo" in joined and "pipe:1" in joined
    assert "bgr24" in joined and "854" in joined and "480" in joined
    assert "-rw_timeout" in joined                                  # 멈춘 연결에 매달리지 않는다


def test_pipe_reads_frames_from_stream(config, http_media):
    """cv2를 못 쓰는 상황(_prefer_pipe)에서도 인터넷 주소 영상이 들어온다."""
    w = _worker(config, f"{http_media}/ch1.mp4")
    w._prefer_pipe = True
    w.start()
    try:
        end = time.time() + 30
        while time.time() < end and w.stats.get("pipe_frames", 0) < 3:
            time.sleep(0.2)
        assert w.last_frame_at, f"파이프로 프레임을 받지 못했습니다: {w.error}"
        assert w.frame is not None and w.frame.ndim == 3
        assert w.frame.shape[1] >= 640           # 16:9 감시 화면 폭
        assert w.stats.get("pipe_frames", 0) >= 3
    finally:
        w.stop()
        w.join(5)
    assert not w.is_alive()


def test_cv2_failure_falls_back_to_pipe(config, http_media, monkeypatch):
    """OpenCV가 원격 주소를 못 열면(맥 https 사례) FFmpeg 파이프로 넘어간다."""
    from sdi_monitor import channel as chmod

    class DeadCap:
        def isOpened(self):
            return False

        def release(self):
            pass

    monkeypatch.setattr(chmod.ChannelWorker, "_open_capture",
                        lambda self, path: DeadCap())
    w = _worker(config, f"{http_media}/ch2.mp4")
    w.start()
    try:
        end = time.time() + 40
        while time.time() < end and not w.last_frame_at:
            time.sleep(0.2)
        assert w._prefer_pipe is True, "파이프 폴백으로 넘어가지 않았습니다"
        assert w.last_frame_at, f"폴백에서도 프레임 없음: {w.error}"
    finally:
        w.stop()
        w.join(5)


def test_pipe_failure_reports_reason(config, http_media):
    """파이프도 실패하면 이유를 남긴다 — 예전에는 조용히 '무신호'만 남았다."""
    w = _worker(config, f"{http_media}/missing-file.mp4")
    w._prefer_pipe = True
    w.start()
    try:
        end = time.time() + 30
        while time.time() < end and not w.error:
            time.sleep(0.2)
        assert w.error, "실패 이유가 비어 있습니다"
        assert "열지 못했습니다" in w.error or "404" in w.error, w.error
        assert len(w.error) < 400
    finally:
        w.stop()
        w.join(5)


def test_hanging_open_falls_back_to_pipe(config, http_media, monkeypatch):
    """OpenCV 열기가 매달리면(맥에서 생길 수 있다) 시간 제한 후 FFmpeg 파이프로 넘어간다."""
    from sdi_monitor import channel as chmod

    def slow_open(self, path):          # 열리지 않고 계속 매다는 상황
        time.sleep(30)
        raise RuntimeError("hang")

    monkeypatch.setattr(chmod.ChannelWorker, "_open_capture", slow_open)
    w = _worker(config, f"{http_media}/ch3.mp4")
    w._open_timeout = 0.8
    w.start()
    try:
        end = time.time() + 40
        while time.time() < end and not w.last_frame_at:
            time.sleep(0.2)
        assert w.stats.get("open_timeout") == 1, "열기 제한 시간이 동작하지 않았습니다"
        assert w._prefer_pipe is True
        assert w.last_frame_at, f"시간 제한 뒤 파이프에서도 프레임 없음: {w.error}"
    finally:
        w.stop()
        w.join(5)


def test_worker_reports_error_in_state(config, http_media):
    """입력 상태 설명에 이유가 담긴다(타일·입력 화면이 그대로 보여 준다)."""
    w = _worker(config, f"{http_media}/missing.mp4")
    w.error = "스트림을 열지 못했습니다 — 404"
    st = w.input_status()
    assert st["detail"] == "스트림을 열지 못했습니다 — 404"
    assert st["state"] in ("error", "stalled")
