"""이상 탐지 규칙 단위 시험 (계획서 표 9·10)."""
import numpy as np
import cv2

from sdi_monitor.analysis import AudioAnalyzer, FrameAnalyzer, Rules, evaluate, status_of


def frames(n, moving=False, size=(320, 180)):
    out = []
    for i in range(n):
        img = np.full((size[1], size[0], 3), 90, np.uint8)
        if moving:
            x = (i * 12) % (size[0] - 40)
            cv2.rectangle(img, (x, 40), (x + 40, 120), (255, 255, 255), -1)
        out.append(img)
    return out


def test_black_confirmed_after_3s():
    fa = FrameAnalyzer(Rules())
    black = np.zeros((180, 320, 3), np.uint8)
    t = 0.0
    for _ in range(16):
        m = fa.update(black, t)
        t += 0.2
    assert m["black"] and m["black_sec"] >= 3.0
    issues = evaluate(m, {}, Rules())
    assert [i["type"] for i in issues] == ["black"] and issues[0]["grade"] == 1


def test_black_not_confirmed_before_3s():
    fa = FrameAnalyzer(Rules())
    black = np.zeros((180, 320, 3), np.uint8)
    m = None
    for i in range(10):  # 2초
        m = fa.update(black, i * 0.2)
    issues = evaluate(m, {}, Rules())
    assert not any(i["type"] == "black" for i in issues)


def test_freeze_only_when_static():
    fa = FrameAnalyzer(Rules())
    img = frames(1)[0]
    t, m = 0.0, None
    for _ in range(12):
        m = fa.update(img, t)
        t += 0.25
    assert m["freeze"] and m["freeze_sec"] >= 2.0
    assert any(i["type"] == "freeze" for i in evaluate(m, {}, Rules()))


def test_moving_video_is_not_freeze():
    fa = FrameAnalyzer(Rules())
    t, m = 0.0, None
    for f in frames(20, moving=True):
        m = fa.update(f, t)
        t += 0.2
    assert not m["freeze"]
    assert not any(i["type"] == "freeze" for i in evaluate(m, {}, Rules()))


def test_no_signal_after_one_second():
    issues = evaluate({"nosignal_sec": 1.2}, None, Rules(), signal_ok=False)
    assert [i["type"] for i in issues] == ["nosignal"] and issues[0]["grade"] == 1
    assert evaluate({"nosignal_sec": 0.5}, None, Rules(), signal_ok=False) == []


def test_silence_two_seconds():
    aa = AudioAnalyzer(Rules(), loudness=False, clip=False)
    m = None
    for i in range(25):  # 2.5초
        m = aa.push(np.zeros((4800, 2), np.float32), i * 0.1)
    assert m["silence_sec"] >= 2.0
    issues = evaluate({}, m, Rules(), audio_available=True)
    assert issues and issues[0]["type"] == "silence" and issues[0]["grade"] == 2


def test_tone_is_not_silence():
    aa = AudioAnalyzer(Rules(), loudness=False, clip=False)
    t = 48000 * 0.1
    sr = 48000
    m = None
    for i in range(25):
        n = np.arange(int(sr * 0.1)) + int(i * t)
        block = (0.07 * np.sin(2 * np.pi * 1000 * n / sr)).astype(np.float32)
        m = aa.push(np.stack([block, block], axis=1), i * 0.1)
    assert m["silence_sec"] == 0
    assert -30 < m["l_db"] < -20


def test_clipping_warning():
    aa = AudioAnalyzer(Rules(), loudness=False, clip=True, silence=False)
    sr = 48000
    m = None
    for i in range(4):
        block = np.ones((4800, 2), np.float32)
        m = aa.push(block, i * 0.1)
    assert m["clip_events"] >= 3
    issues = evaluate({}, m, Rules(), audio_available=True)
    assert any(i["type"] == "clip" and i["grade"] == 0 for i in issues)


def test_loudness_deviation():
    aa = AudioAnalyzer(Rules(), loudness=True, clip=False, silence=False)
    sr = 48000
    amp = 0.7  # 약 -6 dBFS — 목표 -24 LUFS에서 크게 벗어남
    t = 0.0
    m = None
    for i in range(120):
        n = np.arange(4800) + i * 4800
        block = (amp * np.sin(2 * np.pi * 1000 * n / sr)).astype(np.float32)
        m = aa.push(np.stack([block, block], axis=1), t)
        t += 0.1
    assert m["loud_dev_sec"] >= 10.0
    assert any(i["type"] == "loudness" for i in evaluate({}, m, Rules(), audio_available=True))


def test_subtitle_region_quiet():
    rules = Rules(subtitle_sec=3.0)
    fa = FrameAnalyzer(rules, subtitle_region=[0.0, 0.7, 1.0, 0.3])
    t, m = 0.0, None
    for i in range(20):
        img = np.full((180, 320, 3), 40, np.uint8)
        cv2.putText(img, "CAPTION 01", (10, 160), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
        # 자막 영역 밖(상단)은 움직여 프리즈로 잡히지 않게 한다
        x = (i * 14) % 280
        cv2.rectangle(img, (x, 10), (x + 30, 90), (200, 200, 200), -1)
        m = fa.update(img, t)
        t += 0.25
    issues = evaluate(m, None, rules, has_region="subtitle")
    assert any(i["type"] == "subtitle" for i in issues)


def test_status_priority():
    assert status_of([]) == "ok"
    assert status_of([{"grade": 0}]) == "warn"
    assert status_of([{"grade": 2}]) == "warn"
    assert status_of([{"grade": 2}, {"grade": 1}]) == "fault"
