"""v1.1.2 시험 — 항목별 장애 기준(지속 초·등급·알림), 화면깨짐 감지, 그레이+톤 제외.

이번 판에서 늘어난 것

  1) **항목별 기준 설정** — 무신호·블랙·프리즈·화면깨짐·무음·자막·클리핑·라우드니스·포맷
     각각에 사용 여부, 지속 시간(초), 등급(1등급/2등급/경고), 알림 여부, 세부 임계값을
     사용자가 화면에서 정한다. `settings.json`의 `issues`가 유일한 기준이고 분석기용
     `rules`는 거기서 자동으로 맞춰진다(이전 `rules`만 있던 파일은 옮겨 온다).
  2) **화면깨짐(블록 노이즈)** — 원본 해상도에서 8×8 블록 경계 단차가 평소보다 크게
     튀는 것을 잰다. 합성 모자이크 화면으로 실제 감지를 확인한다.
  3) **그레이 + 톤 정상 예외** — 회색 단색 화면에 지속 톤이 함께 들어오면 프리즈·블랙·
     화면깨짐으로 보지 않고 ‘정상(테스트 패턴)’으로 둔다. 톤이 없으면(무음) 장애다.
  4) **채널별 제외** — 특정 채널에서 특정 항목을 감시·알람에서 빼거나 알림만 끈다.
  5) 저장 즉시 실행 중인 워커에 반영되고, 재시작 뒤에도 유지된다.

실제 SDI 보드·실방송 신호는 이 환경에 없어, 톤·그레이·블록 깨짐은 합성 영상/프레임으로
검증한다(합성 영상은 imageio-ffmpeg로 만든다 — 없으면 그 시험만 건너뛴다).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from sdi_monitor.analysis import (ISSUE_META, AudioAnalyzer, FrameAnalyzer, Rules, evaluate,
                                  gray_tone_state, status_of)
from sdi_monitor.channel import ChannelWorker
from sdi_monitor.config import (BASE_DIR, EXCLUSION_DEFAULTS, ISSUE_DEFAULTS, ISSUE_ORDER,
                                SAMPLES_DIR, STORAGE, VERSION, Config)
from sdi_monitor.engine import MonitorEngine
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


def _fm(**kw) -> dict:
    base = {"luma": 80.0, "diff_pct": 5.0, "pix_std": 30.0, "sat": 40.0,
            "black": False, "black_sec": 0.0, "freeze": False, "freeze_sec": 0.0,
            "artifact": False, "artifact_sec": 0.0, "region_quiet_sec": 0.0}
    base.update(kw)
    return base


def _am(**kw) -> dict:
    base = {"l_db": -24.0, "r_db": -24.0, "lufs": -24.0, "silence_sec": 0.0,
            "clip_sec": 0.0, "loud_dev_sec": 0.0, "tone": False, "tone_purity": 0.0,
            "tone_freq": 0.0, "tone_level_db": -120.0, "tone_flat_db": 99.0, "tone_lr_db": 0.0}
    base.update(kw)
    return base


def _tone_am(**kw) -> dict:
    base = dict(tone=True, tone_purity=0.96, tone_freq=1000.0, tone_level_db=-24.0,
                tone_flat_db=0.1, tone_lr_db=0.0, lufs=-23.9)
    base.update(kw)
    return _am(**base)


def _gray_frame(w=320, h=180, value=128) -> np.ndarray:
    return np.full((h, w, 3), value, np.uint8)


def _photo_frame() -> np.ndarray:
    """시료 영상 한 프레임(없으면 그라데이션 합성)."""
    sample = SAMPLES_DIR / "ch2.mp4"
    if sample.exists():
        import cv2
        cap = cv2.VideoCapture(str(sample))
        ok, frame = cap.read()
        cap.release()
        if ok:
            return frame
    x = np.linspace(0, 255, 640, dtype=np.float32)
    img = np.tile(x, (360, 1))
    return np.dstack([img, img * 0.8, img * 0.6]).astype(np.uint8)


def _mosaic(frame: np.ndarray, pct: float = 0.45, size: int = 8, seed: int = 7) -> np.ndarray:
    """블록이 깨진 화면 — 8×8 칸을 서로 다른 단색으로 갈아 끼운다."""
    rng = np.random.default_rng(seed)
    out = frame.copy()
    h, w = out.shape[:2]
    for y in range(0, h - size + 1, size):
        for x in range(0, w - size + 1, size):
            if rng.random() < pct:
                out[y:y + size, x:x + size] = int(rng.integers(25, 215))
    return out


def _ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None
    return exe if exe and Path(exe).exists() else None


def _make_video(folder: Path, name: str, audio: str = "tone") -> Path | None:
    """회색 화면 + 톤 / 회색 화면 + 무음 영상(4초)."""
    exe = _ffmpeg()
    if not exe:
        return None
    out = folder / name
    cmd = [exe, "-y", "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=15:d=4"]
    if audio == "tone":
        cmd += ["-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=4"]
    else:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "4"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)]
    try:
        subprocess.run(cmd, capture_output=True, timeout=120, check=True)
    except Exception:
        return None
    return out if out.exists() else None


def _worker(config, path: Path) -> ChannelWorker:
    cfg = config.channel(8)
    cfg["source"] = str(path)
    cfg["kind"] = "file"
    cfg["mode"] = "file"
    return ChannelWorker(cfg, config)


# ------------------------------------------------------------------ 1) 버전·기본값
def test_version_bumped_to_1_1_2():
    assert VERSION == "1.1.12"


def test_release_notes_v112_exists():
    notes = (BASE_DIR / "RELEASE_NOTES_v1.1.2.md").read_text(encoding="utf-8")
    assert "1.1.2" in notes
    # 맥 .dmg 첫 설치 안내(터미널 명령)를 릴리스 노트에 그대로 남긴다.
    assert "xattr -cr" in notes and "codesign" in notes


def test_default_issue_table_covers_all_items(config):
    issues = config.issue_items()
    assert list(issues) == ISSUE_ORDER
    for key in ISSUE_ORDER:
        item = issues[key]
        assert {"enabled", "grade", "sec", "alarm"} <= set(item), key
        assert item["grade"] in (0, 1, 2)
    assert issues["black"]["sec"] == ISSUE_DEFAULTS["black"]["sec"]
    assert issues["black"]["grade"] == 1
    assert issues["silence"]["grade"] == 2
    # 예전 분석기가 알던 항목은 모두 표에 있어야 한다(빠진 항목은 조용히 안 잡힌다).
    assert set(ISSUE_ORDER) >= set(ISSUE_META) - {"keyer"}


def test_issue_meta_for_ui_lists_fields_and_defaults():
    meta = Config.issue_meta()
    assert [m["key"] for m in meta] == ISSUE_ORDER
    black = next(m for m in meta if m["key"] == "black")
    assert black["fields"][0]["k"] == "luma"
    clip = next(m for m in meta if m["key"] == "clip")
    assert clip["no_sec"] is True          # 클리핑은 초가 아니라 횟수 기준
    assert "default" in black


def test_exclusions_default_gray_tone_on(config):
    ex = config.exclusions()
    assert ex["ignore_gray_tone"] is True
    assert ex["gray_luma_min"] < ex["gray_luma_max"]
    assert set(EXCLUSION_DEFAULTS) <= set(ex)


# ------------------------------------------------------------------ 2) 저장·마이그레이션
def test_old_settings_rules_migrate_to_issue_items(tmp_path, monkeypatch):
    """v1.1.1 이하 파일(rules만 있음) → 항목별 기준으로 값이 옮겨진다."""
    monkeypatch.setenv("SDI_MONITOR_HOME", str(tmp_path / "home"))
    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    try:
        (tmp_path / "data").mkdir(parents=True, exist_ok=True)
        (tmp_path / "data" / "settings.json").write_text(json.dumps({
            "rules": {"black_sec": 7.5, "silence_sec": 4.0, "freeze_sec": 6.0,
                      "silence_dbfs": -45.0, "loud_tol": 3.5},
            "telegram": {"min_grade": 1},
        }, ensure_ascii=False), encoding="utf-8")
        cfg = Config()
        assert cfg.issue_items()["black"]["sec"] == 7.5
        assert cfg.issue_items()["silence"]["sec"] == 4.0
        assert cfg.issue_items()["freeze"]["sec"] == 6.0
        assert cfg.issue_items()["silence"]["dbfs"] == -45.0
        assert cfg.issue_items()["loudness"]["tol"] == 3.5
        assert cfg.settings["telegram"]["min_grade"] == 1
    finally:
        STORAGE.set_root(old)


def test_save_keeps_issues_and_rules_in_sync(config):
    config.set_issue_settings({"issues": {"black": {"sec": 5.5, "luma": 22, "grade": 2}}})
    assert config.issue_items()["black"]["sec"] == 5.5
    assert config.rules()["black_sec"] == 5.5
    assert config.rules()["black_luma"] == 22
    reloaded = Config()                    # 재시작과 같은 경로
    assert reloaded.issue_items()["black"]["sec"] == 5.5
    assert reloaded.issue_items()["black"]["grade"] == 2


def test_validation_rejects_bad_values(config):
    with pytest.raises(ValueError):
        config.set_issue_settings({"issues": {"black": {"grade": 7}}})
    with pytest.raises(ValueError):
        config.set_issue_settings({"issues": {"freeze": {"sec": -3}}})
    with pytest.raises(ValueError):
        config.set_issue_settings({"exclusions": {"gray_luma_min": 240, "gray_luma_max": 100}})
    # 잘못된 값은 저장되지 않는다(원자적).
    assert config.issue_items()["black"]["grade"] == 1


def test_thresholds_are_clamped_to_range(config):
    config.set_issue_settings({"issues": {"black": {"luma": 9999}}, "exclusions": {"gray_saturation": 9999}})
    assert config.issue_items()["black"]["luma"] <= 120
    assert config.exclusions()["gray_saturation"] <= 80


def test_channel_rules_roundtrip(config):
    config.set_issue_settings({"channel_rules": {"5": {"exclude": ["silence", "clip"],
                                                      "alarm_mute": True}}})
    rules = config.channel_rules(5)
    assert rules["exclude"] == ["clip", "silence"]
    assert rules["alarm_mute"] is True
    assert config.channel_rules(6) == {"exclude": [], "alarm_mute": False}
    # 없는 항목 이름은 버린다.
    config.set_issue_settings({"channel_rules": {"7": {"exclude": ["없는항목", "freeze"]}}})
    assert config.channel_rules(7)["exclude"] == ["freeze"]


# ------------------------------------------------------------------ 3) 지속 시간 경계
def test_black_duration_boundary():
    rules = Rules(black_sec=3.0, black_luma=16.0)
    just_before = evaluate(_fm(black=True, black_sec=2.9), None, rules)
    at_limit = evaluate(_fm(black=True, black_sec=3.0), None, rules)
    assert not any(i["type"] == "black" for i in just_before)
    assert any(i["type"] == "black" for i in at_limit)


def test_per_item_seconds_from_settings(config):
    config.set_issue_settings({"issues": {"black": {"sec": 5.0}}})
    items = config.issue_items()
    rules = Rules.from_dict(config.rules())
    assert rules.black_sec == 5.0
    assert not any(i["type"] == "black" for i in
                   evaluate(_fm(black=True, black_sec=4.9), None, rules, item_cfg=items))
    hit = evaluate(_fm(black=True, black_sec=5.0), None, rules, item_cfg=items)
    assert hit and hit[0]["type"] == "black" and hit[0]["sec"] == 5.0


def test_freeze_and_nosignal_seconds_are_per_item(config):
    config.set_issue_settings({"issues": {"freeze": {"sec": 0.5}, "nosignal": {"sec": 0.2}}})
    items = config.issue_items()
    rules = Rules.from_dict(config.rules())
    assert any(i["type"] == "freeze" for i in
               evaluate(_fm(freeze=True, freeze_sec=0.6), None, rules, item_cfg=items))
    assert not any(i["type"] == "freeze" for i in
                   evaluate(_fm(freeze=True, freeze_sec=0.4), None, rules, item_cfg=items))
    assert any(i["type"] == "nosignal" for i in
               evaluate(_fm(nosignal_sec=0.3), None, rules, signal_ok=False, item_cfg=items))
    assert not any(i["type"] == "nosignal" for i in
                   evaluate(_fm(nosignal_sec=0.1), None, rules, signal_ok=False, item_cfg=items))


def test_grade_mapping_and_status():
    rules = Rules()
    items = {k: {"enabled": True, "grade": 2, "sec": 0.0, "alarm": True} for k in ISSUE_ORDER}
    issues = evaluate(_fm(black=True, black_sec=9.0), None, rules, item_cfg=items)
    assert issues[0]["grade"] == 2
    assert status_of(issues) == "warn"          # 2등급만이면 주의
    items["black"]["grade"] = 1
    issues = evaluate(_fm(black=True, black_sec=9.0), None, rules, item_cfg=items)
    assert status_of(issues) == "fault"


def test_disabled_and_excluded_items_are_not_reported(config):
    config.set_issue_settings({"issues": {"black": {"enabled": False}}})
    items = config.issue_items()
    rules = Rules.from_dict(config.rules())
    assert not any(i["type"] == "black" for i in
                   evaluate(_fm(black=True, black_sec=99), None, rules, item_cfg=items))
    # 채널별 제외
    hit = evaluate(_fm(), _am(silence_sec=9.0), rules, item_cfg=items)
    assert any(i["type"] == "silence" for i in hit)
    hit = evaluate(_fm(), _am(silence_sec=9.0), rules, item_cfg=items, excluded=["silence"])
    assert not any(i["type"] == "silence" for i in hit)


# ------------------------------------------------------------------ 4) 화면깨짐
def test_mosaic_frame_is_detected_as_artifact():
    rules = Rules(artifact_sec=1.0, artifact_ratio=4.0, artifact_spike=1.8)
    fa = FrameAnalyzer(rules)
    base = _photo_frame()
    ts = 0.0
    for _ in range(20):                    # 평소 값 기준을 먼저 쌓는다
        m = fa.update(base, ts)
        ts += 0.2
    assert m["artifact"] is False, f"정상 화면을 깨짐으로 봤습니다(비율 {m['art_ratio']})"
    for _ in range(8):                     # 1.0초 넘게 깨진 화면
        m = fa.update(_mosaic(base), ts)
        ts += 0.2
    assert m["artifact"] is True and m["artifact_sec"] >= 1.0
    issues = evaluate(m, None, rules)
    assert any(i["type"] == "artifact" for i in issues)


def test_normal_frames_are_not_artifact():
    import cv2
    sample = SAMPLES_DIR / "ch1.mp4"
    if not sample.exists():
        pytest.skip("시료 영상 없음")
    rules = Rules()
    fa = FrameAnalyzer(rules)
    cap = cv2.VideoCapture(str(sample))
    seen = 0
    try:
        for i in range(60):
            ok, frame = cap.read()
            if not ok:
                break
            m = fa.update(frame, i * 0.2)
            assert m["artifact"] is False, f"정상 영상 {i}프레임에서 깨짐 판정(비율 {m['art_ratio']})"
            seen += 1
    finally:
        cap.release()
    assert seen > 10


def test_artifact_seconds_setting_is_respected(config):
    config.set_issue_settings({"issues": {"artifact": {"sec": 4.0}}})
    rules = Rules.from_dict(config.rules())
    items = config.issue_items()
    short = evaluate(_fm(artifact=True, artifact_sec=2.0), None, rules, item_cfg=items)
    long = evaluate(_fm(artifact=True, artifact_sec=4.0), None, rules, item_cfg=items)
    assert not any(i["type"] == "artifact" for i in short)
    assert any(i["type"] == "artifact" for i in long)


# ------------------------------------------------------------------ 5) 그레이 + 톤
def test_gray_tone_state_cases():
    gray = {"luma": 128.0, "pix_std": 0.0, "sat": 0.0}
    bars = {"luma": 120.0, "pix_std": 26.0, "sat": 60.0}
    black = {"luma": 8.0, "pix_std": 1.0, "sat": 2.0}
    assert gray_tone_state(gray, _tone_am(), {})["ok"] is True
    assert gray_tone_state(bars, _tone_am(), {})["ok"] is False       # 컬러바는 그레이가 아니다
    assert gray_tone_state(black, _tone_am(), {})["ok"] is False      # 블랙은 그레이가 아니다
    assert gray_tone_state(gray, _am(), {})["ok"] is False            # 톤이 없으면 제외 아님
    # 톤 레벨이 기준 밖(-60dBFS)이면 제외하지 않는다
    assert gray_tone_state(gray, _tone_am(tone_level_db=-60.0), {})["ok"] is False
    # 좌우 차이가 크면 톤으로 보지 않는다
    assert gray_tone_state(gray, _tone_am(tone_lr_db=12.0), {})["ok"] is False
    # 설정에서 끄면 그레이+톤도 장애로 본다
    assert gray_tone_state(gray, _tone_am(), {"ignore_gray_tone": False})["ok"] is False


def test_gray_tone_suppresses_video_issues_but_not_silence():
    rules = Rules()
    frozen_gray = _fm(luma=128.0, pix_std=0.0, sat=0.0, freeze=True, freeze_sec=30.0)
    as_pattern = evaluate(frozen_gray, _tone_am(), rules, test_pattern=True)
    assert as_pattern == [] and status_of(as_pattern) == "ok"
    as_fault = evaluate(frozen_gray, _tone_am(), rules, test_pattern=False)
    assert any(i["type"] == "freeze" for i in as_fault)
    # 그레이인데 무음이면 장애 — 톤이 없으므로 제외되지 않는다.
    silent = evaluate(_fm(luma=128.0, pix_std=0.0, sat=0.0, freeze=True, freeze_sec=30.0),
                      _am(l_db=-120.0, r_db=-120.0, silence_sec=5.0), rules, test_pattern=False)
    assert any(i["type"] == "silence" for i in silent)
    assert status_of(silent) == "fault"


def test_tone_detection_uses_fft_purity():
    rules = Rules()
    sr = 48000
    tone = AudioAnalyzer(rules)
    noise = AudioAnalyzer(rules)
    rng = np.random.default_rng(5)
    n = int(sr * 1.5)
    t = np.arange(n) / sr
    sine = (0.07 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)
    hiss = rng.normal(0, 0.05, n).astype(np.float32)
    for i in range(0, n - 1024, 1024):
        block = np.stack([sine[i:i + 1024], sine[i:i + 1024]], axis=1)
        m_tone = tone.push(block, i / sr)
        block2 = np.stack([hiss[i:i + 1024], hiss[i:i + 1024]], axis=1)
        m_noise = noise.push(block2, i / sr)
    assert m_tone["tone"] is True
    assert abs(m_tone["tone_freq"] - 1000) < 30
    assert m_tone["tone_purity"] > 0.9
    assert m_noise["tone"] is False
    assert m_noise["tone_purity"] < 0.3


# ------------------------------------------------------------------ 6) 워커(실제 신호)
def test_worker_apply_settings_is_immediate(config):
    w = ChannelWorker(config.channel(1), config)
    assert w.issue_cfg["black"]["sec"] == 3.0
    config.set_issue_settings({"issues": {"black": {"sec": 9.9}},
                              "channel_rules": {"1": {"exclude": ["clip"]}}})
    w.apply_settings()
    assert w.issue_cfg["black"]["sec"] == 9.9
    assert w.rules.black_sec == 9.9
    assert w.ch_exclude == ["clip"]


@pytest.mark.e2e
def test_gray_tone_video_is_test_pattern(tmp_path, config):
    video = _make_video(tmp_path, "gray_tone.mp4", "tone")
    if not video:
        pytest.skip("ffmpeg 없음")
    w = _worker(config, video)
    w.start()
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            if w.test_pattern and w.audio_meas.get("tone"):
                break
            time.sleep(0.2)
        assert w.audio_meas.get("tone") is True, w.audio_meas
        assert w.frame_meas.get("pix_std", 99) < 3.0, w.frame_meas
        assert w.test_pattern is True
        assert w.issues == []
        assert w.status == "ok"
    finally:
        w.stop()
        w.join(3.0)


@pytest.mark.e2e
def test_gray_video_without_tone_is_fault(tmp_path, config):
    video = _make_video(tmp_path, "gray_silent.mp4", "silence")
    if not video:
        pytest.skip("ffmpeg 없음")
    w = _worker(config, video)
    w.start()
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            if any(i["type"] == "silence" for i in w.issues):
                break
            time.sleep(0.2)
        kinds = [i["type"] for i in w.issues]
        assert "silence" in kinds, kinds          # 톤이 없으니 장애
        assert w.test_pattern is False             # 정상 패턴으로 빼지 않는다
        assert w.status == "fault"
    finally:
        w.stop()
        w.join(3.0)


# ------------------------------------------------------------------ 7) 알림 필터
class _FakeNotifier:
    configured = True

    def __init__(self):
        self.sent = []

    def send_text(self, text):
        self.sent.append(text)
        return {"ok": True, "mode": "test"}

    def send_photo(self, *a, **k):
        return {"ok": True}

    def send_video(self, *a, **k):
        return {"ok": True}

    def mode(self):
        return "test"


def _inc(type_="black", ch=1, grade=1):
    return {"id": f"INC-TEST-{type_}-{ch}", "ch": ch, "badge": f"CH{ch}", "title": "시험",
            "type": type_, "label": "시험", "grade": grade, "started_at": "2026-12-08T09:00:00+09:00",
            "started_ts": time.time(), "ended_at": None, "duration_sec": 3.0, "status": "진행",
            "issues": [], "verdict": {"cause": "시험", "action": "시험"}, "notified": None,
            "test": True}


def test_alarm_filter_by_grade_item_and_channel(config):
    config.settings["telegram"]["min_grade"] = 1
    eng = MonitorEngine(config)
    eng.notifier = _FakeNotifier()

    g1 = _inc(grade=1)
    eng._notify_start(g1)
    assert g1["notified"] == "발송" and len(eng.notifier.sent) == 1

    g2 = _inc(type_="silence", grade=2)       # 1등급만 받도록 했으니 2등급은 걸러진다
    eng._notify_start(g2)
    assert g2["notified"] == "filtered" and len(eng.notifier.sent) == 1

    # 항목별 알림 끄기
    config.set_issue_settings({"issues": {"black": {"alarm": False}}})
    g1b = _inc(grade=1)
    eng._notify_start(g1b)
    assert g1b["notified"] == "filtered"

    # 채널별 알림 끄기
    config.set_issue_settings({"channel_rules": {"2": {"alarm_mute": True}}})
    choked = _inc(ch=2, grade=1)
    eng._notify_start(choked)
    assert choked["notified"] == "filtered"

    # 채널별 제외 항목은 알림도 나가지 않는다
    config.set_issue_settings({"channel_rules": {"3": {"exclude": ["black"]}}})
    excluded = _inc(ch=3, grade=1)
    eng._notify_start(excluded)
    assert excluded["notified"] == "filtered"


# ------------------------------------------------------------------ 8) API·화면
def test_api_settings_roundtrip_and_immediate_apply(config):
    app = create_app(config)
    with TestClient(app) as client:
        j = client.get("/api/settings").json()
        assert [m["key"] for m in j["issue_items"]] == ISSUE_ORDER
        assert j["settings"]["issues"]["black"]["sec"] == 3.0
        assert j["settings"]["exclusions"]["ignore_gray_tone"] is True

        r = client.post("/api/settings", json={
            "issues": {"black": {"sec": 4.5, "grade": 2}},
            "exclusions": {"ignore_gray_tone": False},
            "channel_rules": {"4": {"exclude": ["freeze"]}},
        })
        assert r.status_code == 200, r.text
        assert r.json()["applied"]["ok"] is True
        assert config.issue_items()["black"]["sec"] == 4.5
        assert config.issue_items()["black"]["grade"] == 2
        assert config.exclusions()["ignore_gray_tone"] is False
        worker = app.state.engine.workers[1]
        assert worker.issue_cfg["black"]["sec"] == 4.5          # 즉시 반영
        assert worker.rules.black_sec == 4.5
        assert app.state.engine.workers[4].ch_exclude == ["freeze"]

        # 파일에도 남는다.
        saved = json.loads((STORAGE.runtime / "settings.json").read_text(encoding="utf-8"))
        assert saved["issues"]["black"]["sec"] == 4.5
        assert saved["exclusions"]["ignore_gray_tone"] is False

        bad = client.post("/api/settings", json={"issues": {"black": {"grade": 5}}})
        assert bad.status_code == 400

        d = client.post("/api/settings/issue-defaults")
        assert d.status_code == 200
        assert config.issue_items()["black"]["sec"] == 3.0
        assert config.exclusions()["ignore_gray_tone"] is True
        assert config.channel_rules(4)[ "exclude"] == []
        assert app.state.engine.workers[1].issue_cfg["black"]["sec"] == 3.0


def test_ui_has_rules_panel():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert 'data-panel="rules"' in html and 'id="panel-rules"' in html
    for token in ("renderRules", "readRulesFromDom", "/api/settings/issue-defaults",
                  "ignore_gray_tone", "test_pattern"):
        assert token in js, token
    assert ".rule{" in css and ".rchip" in css


def test_snapshot_exposes_test_pattern(config):
    app = create_app(config)
    with TestClient(app) as client:
        j = client.get("/api/state").json()
        ch = j["channels"][0]
        assert "test_pattern" in ch and "gray_tone" in ch and "excluded" in ch
        assert ch["test_pattern"] is False      # 시료 영상은 테스트 패턴이 아니다


def test_worker_detects_format_change(config):
    """해상도·프레임레이트가 바뀌면 포맷 변경으로 잡는다(새 소스로 바꿀 때는 기준을 다시 잡음)."""
    w = ChannelWorker(config.channel(1), config)
    frame = np.zeros((360, 640, 3), np.uint8)
    w.fps = 15.0
    w._process(frame, time.time())
    assert w._fmt_ref == (360, 640, 15.0)
    w.fps = 25.0                       # 프레임레이트가 바뀜
    w._process(frame, time.time())
    assert w._fmt_since is not None and "15fps" in w._fmt_detail
    items = config.issue_items()
    rules = Rules.from_dict(config.rules())
    hit = evaluate(_fm(format_change=True, format_sec=0.6, format_detail=w._fmt_detail),
                   None, rules, item_cfg=items)
    assert any(i["type"] == "format" and i["grade"] == 1 for i in hit)
    w._reset_signal_clock()            # 소스를 바꾸면 기준을 새로 잡는다
    assert w._fmt_ref is None and w._fmt_since is None
