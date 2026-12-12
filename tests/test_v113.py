"""v1.1.3 시험 — 감시 화면 화질·부하 모드(low·medium·high)와 8채널 재생 경량화.

이번 판에서 생긴 것

  1) **감시 화면 화질·부하 모드** — `settings.json`의 `preview.profile`이 유일한 기준이고
     (기본 `low`), 설정 화면에서 고르면 실행 중인 채널에 소스 재연결 없이 바로 반영된다.
       · low    : 480p · 15fps (저부하 · 권장)
       · medium : 720p · 20fps
       · high   : 1080p · 30fps (고화질 원본)
  2) **프리뷰 축소** — 원본이 모드 최대 높이보다 크면 비율 유지로 줄인 뒤 JPEG로 만든다.
     원본 프레임(`self.frame`)과 포맷 기준(`_fmt_ref`)은 그대로라 480p로 보여도
     "입력 포맷 변경"으로 오탐하지 않는다(이번 판의 핵심).
  3) **프레임 건너뛰기** — 원본 fps가 모드 목표보다 높으면 남는 프레임을 `grab()`으로 버리고
     필요한 시점만 `read()`한다(60fps → 15fps 모드면 1/4만 디코딩·전송, 1배속 재생 유지).
  4) **분석은 그대로** — 휘도·차분·편차·채도는 프리뷰(축소)에서, 블록 깨짐(8×8 경계)은
     원본 해상도에서 잰다. 그래야 v1.1.2의 화면깨짐 감지가 480p 모드에서도 살아 있다.

실제 SDI 보드·방송 신호는 이 환경에 없어 합성 프레임·합성 영상으로 검증한다.
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from sdi_monitor.analysis import FrameAnalyzer, Rules
from sdi_monitor.channel import ChannelWorker
from sdi_monitor.config import (BASE_DIR, PREVIEW_PROFILE_DEFAULT, PREVIEW_PROFILE_ORDER,
                                PREVIEW_PROFILES, STORAGE, VERSION, Config)
from sdi_monitor.server import create_app

STATIC = BASE_DIR / "static"


# ------------------------------------------------------------------ 공통
@pytest.fixture
def config(tmp_path, monkeypatch):
    """시험용 저장 폴더 — 실제 runtime/settings.json을 건드리지 않는다."""
    monkeypatch.setenv("SDI_MONITOR_HOME", str(tmp_path / "home"))
    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    try:
        yield Config()
    finally:
        STORAGE.set_root(old)


def _frame(h: int, w: int, seed: int = 3) -> np.ndarray:
    """합성 프레임 — 그라데이션 + 세로 무늬(정지 화면이 아니게)."""
    rng = np.random.default_rng(seed)
    x = np.linspace(0, 220, w, dtype=np.float32)
    img = np.tile(x, (h, 1))
    y = np.linspace(0, 40, h, dtype=np.float32)[:, None]
    img = np.clip(img * 0.7 + y * 2, 0, 255)
    out = np.dstack([img, img * 0.85, img * 0.7]).astype(np.uint8)
    out[:, ::97] = 200                       # 세로 줄 — 프리즈로 보이지 않게
    return out


def _photo_frame() -> np.ndarray:
    """시료 영상 한 프레임(없으면 합성)."""
    import cv2
    sample = BASE_DIR / "samples" / "ch2.mp4"
    if sample.exists():
        cap = cv2.VideoCapture(str(sample))
        ok, frame = cap.read()
        cap.release()
        if ok:
            return frame
    return _frame(360, 640)


def _mosaic(frame: np.ndarray, pct: float = 0.45, size: int = 8, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = frame.copy()
    h, w = out.shape[:2]
    for y in range(0, h - size + 1, size):
        for x in range(0, w - size + 1, size):
            if rng.random() < pct:
                out[y:y + size, x:x + size] = int(rng.integers(25, 215))
    return out


def _clock(start: float | None = None, step: float = 0.25):
    """_process에 넘길 시각 — 무신호·포맷 지속이 실제 시각(time.time()) 기준이라

    지금보다 조금 뒤진 시각에서 출발해 조금씩 전진한다(지속 시간이 자연스럽게 쌓인다).
    """
    t = time.time() - 5.0 if start is None else start
    while True:
        yield t
        t += step


def _paced(n: int, step: float = 0.22):
    """실제 시각으로 n번 — signal_ok가 살아 있어야 포맷 변경이 판정된다(짧게 쉬며 진행)."""
    for _ in range(n):
        yield time.time()
        time.sleep(step)


def _jpeg_hw(jpeg: bytes | None) -> tuple[int, int]:
    import cv2
    assert jpeg, "JPEG가 없습니다"
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    return int(img.shape[0]), int(img.shape[1])


def _ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None
    return exe if exe and Path(exe).exists() else None


def _make_video(folder: Path, name: str, w: int = 640, h: int = 360, fps: int = 60,
                sec: float = 3.0) -> Path | None:
    """합성 영상(testsrc2) — 프레임 건너뛰기·1배속 재생을 실제 디코더로 확인한다."""
    exe = _ffmpeg()
    if not exe:
        return None
    out = folder / name
    cmd = [exe, "-y", "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate={fps}:duration={sec}",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)]
    try:
        subprocess.run(cmd, capture_output=True, timeout=180, check=True)
    except Exception:
        return None
    return out if out.exists() else None


def _worker(config, path: Path | str | None = None) -> ChannelWorker:
    cfg = config.channel(1)
    if path is not None:
        cfg["source"] = str(path)
        cfg["kind"] = "file"
        cfg["mode"] = "file"
    return ChannelWorker(cfg, config)


# ------------------------------------------------------------------ 1) 버전·기본값
def test_version_bumped_to_1_1_3():
    assert VERSION == "1.1.11"


def test_release_notes_v113_exists():
    notes = (BASE_DIR / "RELEASE_NOTES_v1.1.3.md").read_text(encoding="utf-8")
    assert "1.1.3" in notes
    # 화질·부하 모드 세 가지와 기본값이 문서에 그대로 적혀 있어야 한다.
    assert "480p" in notes and "720p" in notes and "1080p" in notes
    assert "저부하" in notes


def test_three_profiles_and_low_is_default(config):
    assert list(PREVIEW_PROFILE_ORDER) == ["low", "medium", "high"]
    assert PREVIEW_PROFILE_DEFAULT == "low"
    assert config.preview_profile() == "low"
    spec = {k: config.preview_profile_spec(k) for k in PREVIEW_PROFILE_ORDER}
    assert (spec["low"]["height"], spec["low"]["fps"]) == (480, 15)
    assert (spec["medium"]["height"], spec["medium"]["fps"]) == (720, 20)
    assert (spec["high"]["height"], spec["high"]["fps"]) == (1080, 30)
    for k in PREVIEW_PROFILE_ORDER:            # 용도 한 줄 설명은 화면에 그대로 나간다
        assert spec[k]["desc"]


def test_profile_setting_is_saved_and_reloaded(config):
    config.set_preview_profile("medium")
    assert config.preview_profile() == "medium"
    saved = json.loads((STORAGE.runtime / "settings.json").read_text(encoding="utf-8"))
    assert saved["preview"]["profile"] == "medium"
    again = Config()                             # 재시작해도 유지
    assert again.preview_profile() == "medium"


def test_unknown_profile_is_rejected_and_normalized(config):
    with pytest.raises(ValueError):
        config.set_preview_profile("ultra")
    assert config.preview_profile() == "low"
    # 파일이 손으로 잘못 고쳐져도 기본값으로 살아난다.
    path = STORAGE.runtime / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data["preview"] = {"profile": "ultra"}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert Config().preview_profile() == "low"


# ------------------------------------------------------------------ 2) 프리뷰 축소
def test_low_profile_downsizes_1080p_preview(config):
    w = _worker(config)
    w.fps = 30.0
    w._process(_frame(1080, 1920), time.time())
    assert _jpeg_hw(w.jpeg) == (480, 854)          # 16:9 비율 유지
    assert w.frame.shape[:2] == (1080, 1920)       # 원본 프레임은 그대로 남는다
    assert w.stats["resized"] == 1
    assert w.stats["jpeg"] == 1


def test_medium_and_high_profile_preview_sizes(config):
    w = _worker(config)
    w.fps = 30.0
    clk = _clock()
    w._process(_frame(1080, 1920), next(clk))
    assert _jpeg_hw(w.jpeg) == (480, 854)

    config.set_preview_profile("medium")
    w.apply_preview_profile()
    w._process(_frame(1080, 1920), next(clk))
    assert _jpeg_hw(w.jpeg) == (720, 1280)

    config.set_preview_profile("high")
    w.apply_preview_profile()
    w._process(_frame(1080, 1920), next(clk))
    assert _jpeg_hw(w.jpeg) == (1080, 1920)         # 원본 그대로(축소 없음)
    assert w.stats["resized"] == 2


def test_smaller_source_is_never_upscaled(config):
    w = _worker(config)
    w.fps = 30.0
    w._process(_frame(360, 640), next(_clock()))    # 480p보다 작은 입력
    assert _jpeg_hw(w.jpeg) == (360, 640)
    assert w.stats["resized"] == 0


def test_low_profile_cuts_jpeg_bytes(config):
    frame = _frame(1080, 1920)
    w = _worker(config)
    w.fps = 30.0
    clk = _clock()
    w._process(frame, next(clk))
    low = len(w.jpeg or b"")
    config.set_preview_profile("high")
    w.apply_preview_profile()
    w._process(frame, next(clk))
    high = len(w.jpeg or b"")
    assert 0 < low < high * 0.5, (low, high)        # 전송량이 절반 아래로


def test_preview_downscale_is_not_a_format_change(config):
    w = _worker(config)
    w.fps = 30.0
    for ts in _paced(6):
        w._process(_frame(1080, 1920), ts)
    assert w._fmt_ref == (1080, 1920, 30.0)         # 기준은 원본 규격
    assert w._fmt_since is None                     # 축소는 '포맷 변경'이 아니다
    assert w._fmt_detail == ""
    assert not any(i["type"] == "format" for i in w.issues)


def test_real_format_change_is_still_detected(config):
    w = _worker(config)
    w.fps = 30.0
    for i, ts in enumerate(_paced(9)):              # 1장은 1080p, 그 뒤 8장은 720p
        w._process(_frame(1080, 1920) if i == 0 else _frame(720, 1280), ts)
    assert w._fmt_since is not None
    assert "1920×1080" in w._fmt_detail and "1280×720" in w._fmt_detail
    fmt = next((i for i in w.issues if i["type"] == "format"), None)
    assert fmt is not None and fmt["grade"] == 1


# ------------------------------------------------------------------ 3) 프레임 건너뛰기
def test_skip_frames_by_profile(config):
    w = _worker(config)
    w.fps = 60.0
    assert w._skip_frames() == 3                    # 60 → 15 : 3개 버리고 1개 처리
    w.fps = 30.0
    assert w._skip_frames() == 1                    # 30 → 15 : 절반
    w.fps = 15.0
    assert w._skip_frames() == 0                    # 같으면 그대로
    w.fps = 10.0
    assert w._skip_frames() == 0                    # 원본이 더 느리면 건너뛰지 않는다

    config.set_preview_profile("medium")
    w.apply_preview_profile()
    w.fps = 60.0
    assert w._skip_frames() == 2                    # 60 → 20

    config.set_preview_profile("high")
    w.apply_preview_profile()
    w.fps = 60.0
    assert w._skip_frames() == 1                    # 60 → 30
    w.fps = 30.0
    assert w._skip_frames() == 0


class _FakeCap:
    """grab/read 횟수만 세는 가짜 디코더."""

    def __init__(self) -> None:
        self.grabs = 0
        self.reads = 0

    def grab(self) -> bool:
        self.grabs += 1
        return True

    def read(self):
        self.reads += 1
        return True, _frame(36, 64)


def test_read_frame_grabs_only_the_ones_to_skip(config):
    w = _worker(config)
    cap = _FakeCap()
    ok, frame = w._read_frame(cap, 3)
    assert ok and frame is not None
    assert cap.grabs == 3 and cap.reads == 1        # 3개는 버리고 1개만 꺼낸다
    assert w.stats["skipped"] == 3
    cap2 = _FakeCap()
    w._read_frame(cap2, 0)
    assert cap2.grabs == 0 and cap2.reads == 1      # 건너뛸 것이 없으면 예전과 같다


@pytest.mark.e2e
def test_file_loop_skips_frames_and_keeps_1x_speed(tmp_path, config):
    video = _make_video(tmp_path, "sixty.mp4", 640, 360, 60, 4.0)
    if not video:
        pytest.skip("ffmpeg 없음")
    w = _worker(config, video)
    w.start()
    try:
        deadline = time.time() + 12
        while time.time() < deadline and w.stats.get("frames", 0) < 6:
            time.sleep(0.1)
        t0 = time.time()
        f0 = w.stats.get("frames", 0)
        p0 = w.position
        time.sleep(2.0)
        elapsed = time.time() - t0
        frames = w.stats.get("frames", 0) - f0
        pos = w.position - p0
        assert w.stats.get("skipped", 0) > 0, w.stats       # 60fps 원본에서 버린 프레임이 있다
        # 15fps 모드 — 처리 프레임은 초당 15장 근처(여유 30%), 재생 위치는 1배속 근처
        assert 9 <= frames / elapsed <= 20, (frames, elapsed, w.stats)
        assert 0.6 <= pos / elapsed <= 1.5, (pos, elapsed)
        assert any(w.stats.get("jpeg", 0) for _ in (0,))
        # 실행 중 모드를 올리면 소스를 다시 열지 않고 건너뛰기 수만 바뀐다(60→30fps).
        before = w.stats.get("skipped_frames")
        config.set_preview_profile("high")
        w.apply_preview_profile()
        deadline = time.time() + 3
        while time.time() < deadline and w.stats.get("skipped_frames") == before:
            time.sleep(0.1)
        assert w.stats.get("skipped_frames") == 1, (before, w.stats)
        assert w.is_alive()                                  # 수신은 계속된다
    finally:
        w.stop()
        w.join(3.0)


# ------------------------------------------------------------------ 4) 분석(블록 깨짐)
def test_blockiness_is_measured_on_the_native_frame():
    """블록 깨짐은 480p로 줄이면 사라진다 — 그래서 원본에서 잰다."""
    import cv2
    rules = Rules(artifact_sec=1.0, artifact_ratio=4.0, artifact_spike=1.8)
    base = cv2.resize(_photo_frame(), (1920, 1080), interpolation=cv2.INTER_CUBIC)
    small = cv2.resize(base, (854, 480), interpolation=cv2.INTER_AREA)
    mos = _mosaic(base)
    mos_small = cv2.resize(mos, (854, 480), interpolation=cv2.INTER_AREA)

    fa = FrameAnalyzer(rules)
    ts = 0.0
    for _ in range(20):
        m = fa.update(small, ts, native=base)
        ts += 0.2
    assert m["artifact"] is False, m["art_ratio"]
    for _ in range(8):
        m = fa.update(mos_small, ts, native=mos)
        ts += 0.2
    assert m["artifact"] is True and m["artifact_sec"] >= 1.0
    assert m["art_ratio"] >= 4.0

    # 축소본만 주면(원본 없이) 깨짐이 뭉개져 잡히지 않는다 — 원본 사용의 근거.
    fa2 = FrameAnalyzer(rules)
    ts = 0.0
    for _ in range(20):
        fa2.update(small, ts)
        ts += 0.2
    for _ in range(8):
        m2 = fa2.update(mos_small, ts)
        ts += 0.2
    assert m2["artifact"] is False


def _worker_with_low_profile(config) -> ChannelWorker:
    return _worker(config)


@pytest.mark.parametrize("profile", ["low", "medium", "high"])
def test_worker_detects_artifact_in_every_profile(config, profile):
    import cv2
    config.set_preview_profile(profile)
    w = _worker(config)
    w.fps = 30.0
    base = cv2.resize(_photo_frame(), (1920, 1080), interpolation=cv2.INTER_CUBIC)
    clk = _clock()
    for _ in range(12):
        w._process(base, next(clk))
    assert not any(i["type"] == "artifact" for i in w.issues), (profile, w.issues)
    mos = _mosaic(base)
    got = None
    for _ in range(20):
        w._process(mos, next(clk))
        got = next((i for i in w.issues if i["type"] == "artifact"), None)
        if got:
            break
    assert got and got["grade"] == 2, (profile, w.issues)


# ------------------------------------------------------------------ 5) 즉시 반영·API
def test_apply_preview_profile_switches_running_worker(config):
    w = _worker(config)
    w.fps = 30.0
    frame = _frame(1080, 1920)
    clk = _clock()
    w._process(frame, next(clk))
    assert _jpeg_hw(w.jpeg) == (480, 854)

    config.set_preview_profile("high")
    spec = w.apply_preview_profile()                # 소스 재연결 없이 바로
    assert spec["key"] == "high"
    w._process(frame, next(clk))
    assert _jpeg_hw(w.jpeg) == (1080, 1920)

    config.set_preview_profile("low")
    w.apply_preview_profile()
    w._process(frame, next(clk))
    assert _jpeg_hw(w.jpeg) == (480, 854)


def test_api_settings_exposes_profiles_and_applies(config):
    app = create_app(config)
    with TestClient(app) as client:
        j = client.get("/api/settings").json()
        assert [p["key"] for p in j["preview_profiles"]] == PREVIEW_PROFILE_ORDER
        assert j["preview_profile"] == "low"
        assert j["settings"]["preview"]["profile"] == "low"
        for p in j["preview_profiles"]:
            assert p["desc"] and p["label"] and p["short"]

        r = client.post("/api/settings", json={"preview": {"profile": "medium"}})
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["ok"] is True
        assert out["preview"]["profile"]["key"] == "medium"
        assert out["preview"]["ok"] is True
        assert out["preview"]["applied"]                    # 실행 중인 워커에 반영
        assert config.preview_profile() == "medium"
        worker = app.state.engine.workers[1]
        assert worker._profile["key"] == "medium"           # 즉시 반영
        saved = json.loads((STORAGE.runtime / "settings.json").read_text(encoding="utf-8"))
        assert saved["preview"]["profile"] == "medium"

        bad = client.post("/api/settings", json={"preview": {"profile": "ultra"}})
        assert bad.status_code == 400
        assert config.preview_profile() == "medium"         # 실패하면 그대로 둔다

        # 짧은 키(preview_profile)도 받는다.
        r2 = client.post("/api/settings", json={"preview_profile": "high"})
        assert r2.status_code == 200
        assert config.preview_profile() == "high"


def test_engine_reports_error_when_a_worker_fails(config):
    from sdi_monitor.engine import MonitorEngine

    class _Bad:
        def apply_preview_profile(self):
            raise RuntimeError("boom")

    eng = MonitorEngine(config)
    eng.workers = {1: _Bad(), 2: _worker(config)}
    res = eng.apply_preview_profile()
    assert res["ok"] is False
    assert res["errors"] and res["errors"][0]["ch"] == 1
    assert 2 in res["applied"]


# ------------------------------------------------------------------ 6) 화면
def test_ui_has_preview_profile_picker():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert 'id="panel-settings"' in html
    for token in ("감시 화면 화질·부하", "pv-wrap", "pv-save", "preview_profiles",
                  "preview: { profile: key }"):
        assert token in js, token
    assert ".pv-card" in css and ".pv-wrap" in css
