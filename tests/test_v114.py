"""v1.1.4 시험 — P1~P7 최적화 + 밝고 간결한 UI.

  1) P1 — 로컬 파일은 PyAV 하나로 영상+오디오 통합 디코딩(중복 디코딩 제거)
  2) P2 — 링버퍼 채널당 40MB 상한(오래된 JPEG부터 버림)
  3) P3 — 화면깨짐 측정 샘플링(같은 art_ratio, 훨씬 빠름) + art·톤 캐시
  4) P4 — MJPEG은 바뀐 JPEG만 전송, /ws/video는 틱 예산 50ms로 드롭
  5) P5 — 판정 기준 캐시(규칙 값 키) + 채널 상태 공유 + /api/channels 경량 경로
  6) P6 — DeckLink 인터레이스에만 yadif(프로그레시브는 그대로)
  7) P7 — 클립 큐(1등급 먼저) + 이력·리포트 저장 디바운스 + 정리 상한
  8) UI — 밝은 다크 테마(장애·경고·정상 색상은 그대로)

실제 SDI 보드·방송 신호는 이 환경에 없어 합성 프레임·합성 영상으로 검증한다.
"""
from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from sdi_monitor import decklink
from sdi_monitor.analysis import FrameAnalyzer, Rules, _blockiness, evaluate, merged_items
from sdi_monitor.channel import ChannelWorker
from sdi_monitor.config import BASE_DIR, STORAGE, VERSION, Config
from sdi_monitor.engine import MonitorEngine
from sdi_monitor.recorder import FrameRing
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


def _ffmpeg() -> str | None:
    for cand in ("/usr/bin/ffmpeg", "ffmpeg"):
        try:
            subprocess.run([cand, "-version"], capture_output=True, timeout=10, check=True)
            return cand
        except Exception:
            continue
    return None


def _make_video(folder: Path, name: str, w: int = 320, h: int = 240, fps: int = 30,
                sec: float = 2.0, audio: bool = False) -> Path | None:
    exe = _ffmpeg()
    if not exe:
        return None
    out = folder / name
    cmd = [exe, "-y", "-f", "lavfi", "-i",
           f"testsrc2=size={w}x{h}:rate={fps}:duration={sec}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={sec}",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(out)]
    else:
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)]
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


def _mosaic(h: int = 1080, w: int = 1920) -> np.ndarray:
    """8×8 블록이 단색으로 갈라진 모자이크 — 화면깨짐이 확실한 합성 프레임."""
    img = np.zeros((h, w), np.uint8)
    for y in range(0, h, 8):
        for x in range(0, w, 8):
            img[y:y + 8, x:x + 8] = (x // 8 * 7 + y // 8 * 13) % 256
    return img


# ------------------------------------------------------------------ 버전·릴리즈 노트
def test_version_bumped_to_1_1_5():
    assert VERSION == "1.1.18"


def test_release_notes_v114_exists():
    notes = (BASE_DIR / "RELEASE_NOTES_v1.1.4.md").read_text(encoding="utf-8")
    assert "1.1.4" in notes
    assert "40MB" in notes
    assert "yadif" in notes
    # 실장비 미검증 한계를 노트에 밝혀야 한다.
    assert "미검증" in notes


# ------------------------------------------------------------------ P1 통합 디코딩
def test_unified_source_only_for_local_file(config, tmp_path):
    video = _make_video(tmp_path, "u.mp4")
    if video is None:
        pytest.skip("ffmpeg 없음")
    w = _worker(config, video)
    assert w._use_unified_source() is True
    w2 = _worker(config)
    w2.path = "https://example.com/live.m3u8"
    assert w2._use_unified_source() is False
    w3 = _worker(config)
    w3.mode = "decklink"
    w3.path = str(video)
    assert w3._use_unified_source() is False


def test_av_loop_decodes_video_and_audio_together(config, tmp_path):
    video = _make_video(tmp_path, "av.mp4", audio=True)
    if video is None:
        pytest.skip("ffmpeg 없음")
    w = _worker(config, video)
    t = threading.Thread(target=w._av_loop, daemon=True)
    t.start()
    try:
        deadline = time.time() + 8
        while time.time() < deadline and w.frame is None:
            time.sleep(0.1)
        assert w.frame is not None, "통합 루프에서 프레임이 안 나왔다"
        assert w.audio_available is True, "오디오 스트림이 있는데 오디오가 안 잡혔다"
        assert w._unified_failed is False
    finally:
        w.stop()
        t.join(timeout=5)


def test_av_loop_video_only_file_still_works(config, tmp_path):
    video = _make_video(tmp_path, "v.mp4", audio=False)
    if video is None:
        pytest.skip("ffmpeg 없음")
    w = _worker(config, video)
    t = threading.Thread(target=w._av_loop, daemon=True)
    t.start()
    try:
        deadline = time.time() + 8
        while time.time() < deadline and w.frame is None:
            time.sleep(0.1)
        assert w.frame is not None
        assert w.audio_available is False
    finally:
        w.stop()
        t.join(timeout=5)


# ------------------------------------------------------------------ P2 링버퍼 상한
def test_ring_byte_cap():
    assert FrameRing.DEFAULT_MAX_BYTES == 40 * 1024 * 1024
    ring = FrameRing(seconds=26)
    big = bytes(300_000)  # 고화질 JPEG 가정
    for i in range(200):
        ring.add(i * 0.14, big)
    assert ring.bytes_used <= FrameRing.DEFAULT_MAX_BYTES
    # 상한이 없었으면 26초×7fps=182장이 54.6MB였을 것 — 상한이 오래된 것부터 버린다.
    assert len(ring) < 182
    assert ring.latest() == big


def test_ring_time_cap_still_works():
    ring = FrameRing(seconds=26)
    small = bytes(1000)
    for i in range(200):
        ring.add(i * 0.14, small)
    assert len(ring) <= 187  # 26초 ÷ 0.14초 간격 = 186장 + 여유 1장
    assert ring.bytes_used <= FrameRing.DEFAULT_MAX_BYTES


# ------------------------------------------------------------------ P3 화면깨짐 샘플링
def test_blockiness_same_ratio_much_faster():
    img = _mosaic()
    assert _blockiness(img) >= 4.0, "모자이크는 화면깨짐으로 잡혀야 한다"
    # 자연 영상(그라데이션)은 1 근처
    nat = np.tile(np.linspace(0, 220, 1920, dtype=np.uint8), (1080, 1))
    assert 0.5 <= _blockiness(nat) <= 2.5


def test_blockiness_cache_timing():
    fa = FrameAnalyzer(Rules())
    mosaic = np.dstack([_mosaic(180, 320)] * 3)
    fa.update(mosaic, 0.0)
    first = fa.art_ratio
    assert first >= 4.0
    # 0.4초 안에는 프레임이 완전히 바뀌어도 art 값을 다시 재지 않는다(캐시).
    plain = np.full((180, 320, 3), 128, np.uint8)
    fa.update(plain, 0.1)
    assert fa.art_ratio == first
    # 0.4초가 지나면 다시 잰다.
    fa.update(plain, 0.6)
    assert fa.art_ratio != first


# ------------------------------------------------------------------ P5 판정 기준 캐시
def test_merged_items_cached_and_keyed_by_values():
    rules = Rules()
    a = merged_items(rules, None)
    b = merged_items(rules, None)
    assert a is b, "같은 규칙·설정은 같은 dict를 돌려줘야 한다"
    other = merged_items(Rules(artifact_sec=9.9), None)
    assert other is not a
    assert other["artifact"]["sec"] == 9.9
    # id 재사용 충돌이 없어야: 다른 Rules 객체라도 값이 같으면 같은 캐시
    twin = Rules()
    assert merged_items(twin, None) is a


def test_channels_light_matches_snapshot(config):
    eng = MonitorEngine(config)
    light = eng.channels_light()
    snap = eng.snapshot()
    assert light["channels"] == snap["channels"]
    assert light["summary"] == snap["summary"]
    assert set(light.keys()) == {"channels", "summary"}


# ------------------------------------------------------------------ P6 yadif
def test_yadif_only_for_interlaced():
    inter = " ".join(decklink.build_live_cmd("/usr/bin/ffmpeg", "DeckLink Quad (1)",
                                             "1080i59.94", 640, 360, 15))
    assert "field=type=top,fps=" in inter     # 한 필드만 뽑아 디인터레이스, fps를 scale 앞에
    assert "yadif" not in inter
    prog = " ".join(decklink.build_live_cmd("/usr/bin/ffmpeg", "DeckLink Quad (1)",
                                            "1080p30", 640, 360, 15))
    assert "yadif" not in prog
    assert "1080i59.94" not in prog


# ------------------------------------------------------------------ P4 MJPEG · P7 큐·디바운스
def test_mjpeg_endpoint_serves_changed_frame_only(config):
    """MJPEG 스트림: 첫 프레임은 바로 오고, 안 바뀐 JPEG은 다시 안 온다(0.5초 확인 간격).

    iter_bytes()는 프레임 단위가 아니라 전송 청크 단위라, 리더 스레드로 1.5초간
    모아 프레임 헤더가 딱 1개인지 센다. 워커는 시작하지 않은 것을 넣어
    스레드가 jpeg를 건드리지 않게 한다(lifespan 없이 TestClient만 쓴다).
    """
    app = create_app(config)
    eng = app.state.engine
    w = ChannelWorker(config.channel(1), config)
    w.jpeg = b"\xff\xd8\xff\xe0FAKEJPEG"
    w.jpeg_ts = 123.0
    eng.workers[1] = w
    client = TestClient(app, raise_server_exceptions=False)
    with client.stream("GET", "/stream/1.mjpg", timeout=5) as r:
        assert r.status_code == 200
        chunks: list[bytes] = []

        def _read():
            try:
                for c in r.iter_bytes():
                    chunks.append(c)
            except Exception:
                pass

        t = threading.Thread(target=_read, daemon=True)
        t.start()
        time.sleep(1.5)
        data = b"".join(chunks)
    assert b"FAKEJPEG" in data
    assert data.count(b"Content-Type: image/jpeg") == 1, \
        "안 바뀐 JPEG이 반복 전송되면 안 된다"


def test_clip_queue_grade_first(config):
    eng = MonitorEngine(config)
    eng.incidents.append({"id": "g2", "grade": 2})
    eng.incidents.append({"id": "g1", "grade": 1})
    eng._enqueue_clip("g2")
    eng._enqueue_clip("g1")
    first = eng._clip_queue.get(timeout=2)
    second = eng._clip_queue.get(timeout=2)
    assert first[2] == "g1" and second[2] == "g2", "1등급이 먼저 나와야 한다"


def test_save_debounce_and_flush(config):
    eng = MonitorEngine(config)
    eng._request_save()
    assert eng._save_due is not None
    # 마감 전에는 안 쓴다.
    eng._flush_pending()
    assert eng._save_due is not None
    # 마감 뒤에는 한 번에 쓴다.
    eng._save_due = time.time() - 0.1
    eng._flush_pending()
    assert eng._save_due is None
    today = time.strftime("%Y-%m-%d")
    assert (STORAGE.incidents / f"{today}.json").exists()


def test_cleanup_capped_at_2000(config, tmp_path):
    eng = MonitorEngine(config)
    folder = STORAGE.clips
    folder.mkdir(parents=True, exist_ok=True)
    old = time.time() - 40 * 86400
    for i in range(2100):
        p = folder / f"old_{i}.mp4"
        p.write_bytes(b"x")
        import os
        os.utime(p, (old, old))
    eng._cleanup()
    remaining = list(folder.iterdir())
    # 2000개까지만 훑었으니 최소 100개는 남아야 한다.
    assert len(remaining) >= 100


# ------------------------------------------------------------------ UI 밝기
def test_css_brighter_but_status_colors_kept():
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert "--bg:#141b23" in css
    assert "#06080b" not in css, "가장 어두운 배경이 남아 있으면 안 된다"
    assert "radial-gradient" not in css, "어두운 방사형 배경을 없앴다"
    # 장애·경고·정상·강조 색상은 그대로
    assert "--fault:#ff4d4f" in css
    assert "--warn:#ffc53d" in css
    assert "--ok:#3ddc84" in css
    assert "--accent:#5ac8fa" in css
