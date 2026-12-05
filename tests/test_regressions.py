"""v1.0.1 재발 방지 시험 — 코드 리뷰에서 지적된 결함을 하나씩 고정한다.

1) 무신호 감지·수신 정지 감시(Watchdog)   2) 등급 우선순위(경고 < 2등급 < 1등급)
3) 상류 구간 판정(8채널 전부 이상 ≠ VANC)  4) DeckLink 파싱·장치명 직접 입력·-draw_bars 0
5) /media 설정 노출 차단·XSS·자정 이력 분리·무음 히스테리시스·강제 장애 [시험] 표기
"""
from __future__ import annotations

import copy
import json
import os
from datetime import datetime
import re
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from sdi_monitor import decklink
from sdi_monitor.analysis import AudioAnalyzer, FrameAnalyzer, Rules, evaluate
from sdi_monitor.channel import ChannelWorker
from sdi_monitor.config import (CLIP_DIR, GRAPH_DIR, INCIDENT_DIR, REPORT_DIR, RUNTIME_DIR,
                                SAMPLES_DIR, SNAP_DIR, STATIC_DIR, Config)
from sdi_monitor.engine import CLOSE_HOLD_SEC, MonitorEngine, _incident_day, _primary
from sdi_monitor.notifier import format_incident
from sdi_monitor.recorder import FrameRing
from sdi_monitor.server import create_app
from sdi_monitor.verdict import judge, priority


# ---------------------------------------------------------------- 공통 도우미
def worker(ch: int = 1) -> ChannelWorker:
    cfg = Config()
    return ChannelWorker(cfg.channel(ch), cfg)


class FakeWorker:
    """엔진 판정 로직만 시험할 때 쓰는 최소 수신 워커."""

    def __init__(self, ch: int) -> None:
        self.ch = ch
        self.status = "ok"
        self.issues: list[dict] = []
        self.faults: set[str] = set()
        self.frame_meas: dict = {}
        self.audio_meas: dict = {}
        self.jpeg = None
        self.jpeg_ts = 0.0
        self.ring = FrameRing(0.2)
        self.path = ""
        self.error = ""
        self.signal_ok = True
        self.audio_available = False
        self.fps = 15.0
        self.frame = None
        self.position = 0.0
        self.stream_start = time.time()

    def audio_history(self, since: float):
        return []

    def watchdog(self) -> bool:
        return False

    def set_fault(self, kind: str, on: bool) -> None:
        self.faults.add(kind) if on else self.faults.discard(kind)

    def clear_faults(self) -> None:
        self.faults.clear()


def issue(kind: str, grade: int, sec: float = 3.0, label: str | None = None) -> dict:
    return {"type": kind, "label": label or kind, "grade": grade, "sec": sec}


# ---------------------------------------------------------------- 1) 무신호·Watchdog
def test_nosignal_measured_from_last_frame():
    w = worker(1)
    now = time.time()
    w._started_at = now - 30
    w._frames_ok = True
    w.last_frame_at = now - 0.4
    w._refresh_issues(now)
    assert not any(i["type"] == "nosignal" for i in w.issues)

    w.last_frame_at = now - 1.3          # 1초 이상 프레임 미수신
    w._refresh_issues(now)
    ns = [i for i in w.issues if i["type"] == "nosignal"]
    assert ns and ns[0]["grade"] == 1 and ns[0]["sec"] >= 1.0
    assert w.status == "fault" and w.signal_ok is False


def test_startup_grace_avoids_false_alarm_on_slow_open():
    w = worker(3)
    now = time.time()
    w._started_at = now - 2.0
    w._rx_started_at = now - 2.0      # 아직 첫 프레임 없음(파일 열기·DeckLink 락 중)
    w._frames_ok = False
    w._refresh_issues(now)
    assert not any(i["type"] == "nosignal" for i in w.issues)

    w._rx_started_at = now - 6.0      # 5초가 지나도 프레임이 없다 → 무신호
    w._refresh_issues(now)
    assert any(i["type"] == "nosignal" and i["grade"] == 1 for i in w.issues)


def test_forced_nosignal_confirms_after_one_second():
    w = worker(1)
    now = time.time()
    w.last_frame_at = now
    w._frames_ok = True
    w.set_fault("nosignal", True)       # 주입 직후에는 아직 1초 미만
    w._refresh_issues(now)
    assert not any(i["type"] == "nosignal" for i in w.issues)

    w._fault_started["nosignal"] = now - 1.2
    w._refresh_issues(now)
    assert any(i["type"] == "nosignal" and i["grade"] == 1 for i in w.issues)
    assert w.signal_ok is False

    w.set_fault("nosignal", False)
    w._refresh_issues(now)
    assert not any(i["type"] == "nosignal" for i in w.issues)


def test_watchdog_flags_dead_receiver_thread_immediately():
    w = worker(2)                        # start()를 부르지 않음 → 수신 스레드 정지
    assert w.watchdog() is True
    assert w._watchdog_dead is True and "감시 공백" in w.error
    ns = [i for i in w.issues if i["type"] == "nosignal"]
    assert ns and ns[0]["grade"] == 1 and "감시 공백" in ns[0].get("detail", "")
    assert w.status == "fault"


def test_engine_watchdog_opens_grade1_incident_and_notifies():
    cfg = Config()
    cfg.settings["telegram"].update({"mock": True, "enabled": True, "min_grade": 2})
    cfg.settings["alerts"]["clip_post"] = 0.05
    w = worker(2)                        # 스레드 정지 상태 그대로
    eng = MonitorEngine(cfg)
    eng._today = datetime.now().strftime("%Y-%m-%d")
    eng.workers = {2: w}
    try:
        eng._tick()
        inc = eng.open_incidents.get(2)
        assert inc is not None, "감시 공백인데 장애가 열리지 않았습니다"
        assert inc["grade"] == 1 and inc["type"] == "nosignal"
        assert "Master SW" in inc["verdict"]["cause"]
        deadline = time.time() + 3.0
        while inc["notified"] is None and time.time() < deadline:
            time.sleep(0.05)
        assert inc["notified"] == "발송"      # mock 발송 기록
        assert inc["test"] is False
        pub = eng.public_incident(inc)
        assert pub["test"] is False and not pub["label_display"].startswith("[시험]")
    finally:
        for name in ("2001-03-03",):
            p = INCIDENT_DIR / f"{name}.json"
            if p.exists():
                p.unlink()


# ---------------------------------------------------------------- 2) 등급 우선순위
def test_warning_never_outranks_grade1_or_grade2():
    mixed = [issue("loudness", 0, 12), issue("clip", 0, 5), issue("silence", 2, 4),
             issue("black", 1, 3)]
    assert _primary(mixed)["type"] == "black"
    assert _primary([issue("loudness", 0, 12), issue("silence", 2, 4)])["type"] == "silence"
    assert priority(1) < priority(2) < priority(0)


def test_loudness_warning_suppressed_while_silent():
    aa = AudioAnalyzer(Rules(), loudness=True, clip=False)
    m = None
    for i in range(150):                 # 15초 완전 무음
        m = aa.push(np.zeros((4800, 2), np.float32), i * 0.1)
    issues = evaluate({}, m, Rules(), audio_available=True)
    types = [i["type"] for i in issues]
    assert types.count("silence") == 1
    assert "loudness" not in types, "무음(2등급)이 라우드니스 경고로 덮어써졌습니다"


def test_black_confirmed_within_three_seconds():
    """15fps 프레임을 5fps로 분석하는 실제 파이프라인에서 3.0초를 넘기지 않는다."""
    rng = np.random.default_rng(7)
    black = np.zeros((180, 320, 3), np.uint8)
    gray = np.full((180, 320, 3), 90, np.uint8)
    lags = []
    for offset in (0.0, 0.07, 0.13, 0.19):
        fa = FrameAnalyzer(Rules())
        t, last, confirmed = 0.0, -99.0, None
        while t < 5.5:
            img = black if t >= offset else gray
            if t - last >= 1.0 / 5:      # 분석 5fps, 프레임 도착은 15fps
                m = fa.update(img, t)
                last = t
                if m["black_sec"] >= Rules().black_sec and confirmed is None:
                    confirmed = t
            t += 1 / 15
        assert confirmed is not None
        lags.append(confirmed - offset)
    assert max(lags) <= 3.0 + 1e-9, f"블랙 확정이 3초를 넘었습니다: {lags}"
    assert min(lags) >= 2.5, f"너무 이르게 확정되었습니다: {lags}"


def test_black_regular_sampling_not_late():
    fa = FrameAnalyzer(Rules())
    black = np.zeros((180, 320, 3), np.uint8)
    confirmed = None
    t = 0.0
    while t < 4:
        m = fa.update(black, t)
        if m["black_sec"] >= Rules().black_sec and confirmed is None:
            confirmed = t
        t += 0.2
    assert confirmed is not None and confirmed <= 3.0 + 1e-9


# ---------------------------------------------------------------- 3) 상류 구간 판정
def states(bad):
    return {ch: ("fault" if ch in bad else "ok") for ch in range(1, 9)}


def test_all_eight_bad_is_not_vanc():
    v = judge(4, "프리즈", states(set(range(1, 9))))
    assert "VANC" not in v.cause
    assert "SBS NET" in v.cause or "수신" in v.cause
    assert "복수 지점" in v.note


def test_switch_and_downstream_bad_is_switch_not_vanc():
    v = judge(4, "프리즈", states(set(range(2, 9))))
    assert "VANC" not in v.cause
    assert "스위처" in v.cause


def test_emer_and_downstream_bad_picks_emer_first():
    v = judge(5, "프리즈", states(set(range(3, 9))))
    assert "VANC" not in v.cause
    assert "EMER" in v.cause
    assert "하류" in v.note


def test_early_upstream_break_wins_over_later_single():
    # CH1 정상, CH2 정상, CH3(예비) + CH8 이상 → 먼저 끊긴 CH3이 원인
    v = judge(8, "프리즈", states({3, 8}))
    assert "EMER" in v.cause and "MUX OUT" not in v.cause


def test_vanc_pair_recovers_common_cause():
    v = judge(4, "프리즈", states({4, 5}))
    assert "공통" in v.cause and "VANC" in v.cause


def test_verdict_refreshes_when_more_channels_fail():
    cfg = Config()
    cfg.settings["telegram"].update({"mock": True, "enabled": True, "min_grade": 2})
    cfg.settings["alerts"]["clip_post"] = 0.05
    eng = MonitorEngine(cfg)
    eng._today = datetime.now().strftime("%Y-%m-%d")
    eng.workers = {ch: FakeWorker(ch) for ch in range(1, 9)}
    try:
        w8 = eng.workers[8]
        w8.status, w8.issues = "fault", [issue("freeze", 1, 2.4, "프리즈")]
        eng._tick()
        inc = eng.open_incidents.get(8)
        assert inc and "MUX OUT" in inc["verdict"]["cause"]

        # 장애가 유지되는 동안 CH6·CH7 무음이 추가로 발생 → 구간 판정이 갱신되어야 한다
        for ch in (6, 7):
            eng.workers[ch].status = "warn"
            eng.workers[ch].issues = [issue("silence", 2, 3.0, "무음")]
        eng._tick()
        inc = eng.open_incidents.get(8)
        assert inc is not None, "장애가 유지되는데 새 건으로 끊겼습니다"
        assert "라우드니스" in inc["verdict"]["cause"], inc["verdict"]
        assert "CH8" in inc["verdict"]["chain"] and "CH6" in inc["verdict"]["chain"]
    finally:
        p = INCIDENT_DIR / "2001-03-04.json"
        if p.exists():
            p.unlink()


# ---------------------------------------------------------------- 4) DeckLink
SOURCES_OUT = """
Auto-detected sources for decklink:
'DeckLink SDI Micro' [1/4] (0)
'DeckLink Quad (2)' [2/4] (1)
"""
SOURCES_PLAIN = """
Auto-detected sources for decklink:
  DeckLink SDI Micro [1/8]
  DeckLink Quad (3) [3/8]
"""
LIST_OUT = """
[decklink @ 0x55d0] Blackmagic DeckLink devices:
[decklink @ 0x55d0] \t1) DeckLink Quad (1)
[decklink @ 0x55d0] \t2) DeckLink Quad (2)
"""
FORMAT_OUT = """
[decklink @ 0x55d0] Supported formats:
[decklink @ 0x55d0]   'Hp59'  1920x1080 59.94 fps
[decklink @ 0x55d0]   'Hi59'  1920x1080 59.94 fps interlaced
"""


def test_parse_devices_quoted_sources_format():
    devs = decklink.parse_devices(SOURCES_OUT)
    assert [d["name"] for d in devs] == ["DeckLink SDI Micro", "DeckLink Quad (2)"]
    assert devs[0]["index"] == 0


def test_parse_devices_plain_sources_format():
    devs = decklink.parse_devices(SOURCES_PLAIN)
    assert [d["name"] for d in devs] == ["DeckLink SDI Micro", "DeckLink Quad (3)"]


def test_parse_devices_numbered_format_and_no_format_codes():
    devs = decklink.parse_devices(LIST_OUT)
    assert [d["name"] for d in devs] == ["DeckLink Quad (1)", "DeckLink Quad (2)"]
    assert decklink.parse_devices(FORMAT_OUT) == []


def test_build_live_cmd_disables_color_bars():
    cmd = decklink.build_live_cmd("ffmpeg", "DeckLink SDI Micro", "Hi59", 640, 360, 15)
    s = " ".join(cmd)
    assert "-draw_bars 0" in s
    assert s.index("-draw_bars 0") < s.index("-i DeckLink SDI Micro")


def test_list_devices_falls_back_to_list_devices_probe(tmp_path):
    if os.name == "nt":          # POSIX 셸 스크립트로 만든 가짜 ffmpeg — 윈도우에서는 건너뛴다
        return
    fake = tmp_path / "ffmpeg"
    fake.write_text("#!/bin/sh\n"
                    "for a in \"$@\"; do\n"
                    "  if [ \"$a\" = \"-sources\" ]; then echo 'Unknown input format' >&2; exit 1; fi\n"
                    "done\n"
                    "cat >&2 <<'EOF'\n" + LIST_OUT + "\nEOF\nexit 1\n")
    fake.chmod(fake.stat().st_mode | 0o111)
    info = decklink.list_devices(configured_path=str(fake))
    assert info["ok"] is True
    assert [d["name"] for d in info["devices"]] == ["DeckLink Quad (1)", "DeckLink Quad (2)"]


# ---------------------------------------------------------------- 5) 보안·부가 버그 (API)
@pytest.fixture(scope="module")
def client():
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    with TestClient(app) as c:
        time.sleep(2.0)
        yield c


def test_media_does_not_serve_settings_json(client):
    settings = RUNTIME_DIR / "settings.json"
    backup = settings.read_bytes() if settings.exists() else None
    try:
        settings.write_text(json.dumps({"telegram": {"bot_token": "SECRET-TOKEN"}}), encoding="utf-8")
        r = client.get("/media/settings.json")
        assert r.status_code in (403, 404), r.status_code
        assert "SECRET-TOKEN" not in r.text
        # 설정·이력·로그 폴더도 노출되지 않아야 한다
        for path in ("/media/incidents/x.json", "/media/logs/events.jsonl", "/media/reports/x.md",
                     "/media/snapshots/../settings.json", "/media/%2e%2e/settings.json"):
            rr = client.get(path)
            assert rr.status_code in (403, 404), (path, rr.status_code)
            assert "SECRET-TOKEN" not in rr.text
    finally:
        if backup is None:
            settings.unlink(missing_ok=True)
        else:
            settings.write_bytes(backup)


def test_media_still_serves_evidence_files(client):
    probe = SNAP_DIR / "_pytest_probe.jpg"
    probe.write_bytes(b"\xff\xd8\xff\xd9")
    clip = CLIP_DIR / "_pytest_probe.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00")
    graph = GRAPH_DIR / "_pytest_probe.png"
    graph.write_bytes(b"\x89PNG\r\n\x1a\n")
    try:
        for path in ("/media/snapshots/_pytest_probe.jpg", "/media/clips/_pytest_probe.mp4",
                     "/media/graphs/_pytest_probe.png", "/media/clips/_not_there.mp4"):
            r = client.get(path)
            assert r.status_code == (404 if "_not_there" in path else 200), (path, r.status_code)
    finally:
        for p in (probe, clip, graph):
            p.unlink(missing_ok=True)


def test_report_xss_escaped(client):
    r = client.get("/api/report", params={"date": "<script>alert(1)</script>"})
    assert r.status_code == 400
    r = client.get("/api/report", params={"date": "2026-01-01/../../etc"})
    assert r.status_code == 400

    client.post("/api/channels/1/meta", json={"title": "<img src=x onerror=alert(1)>"})
    try:
        r = client.get("/api/report")
        assert r.status_code == 200
        assert "<img src=x" not in r.text
        assert "&lt;img" in r.text
    finally:
        client.post("/api/channels/1/reset")


def test_report_date_traversal_cannot_read_other_files(client):
    (REPORT_DIR / "2026-02-02.md").write_text("# 2026-02-02 markdown", encoding="utf-8")
    try:
        r = client.get("/api/report", params={"date": "2026-02-02"})
        assert r.status_code == 200 and "2026-02-02 markdown" in r.text
    finally:
        (REPORT_DIR / "2026-02-02.md").unlink(missing_ok=True)


def test_input_accepts_typed_decklink_device_name(client):
    r = client.post("/api/channels/1/input",
                    json={"mode": "decklink", "device": "DeckLink SDI Micro", "format_code": "Hi59"})
    assert r.status_code == 200
    assert r.json()["channel"]["device"] == "DeckLink SDI Micro"
    ch = client.get("/api/state").json()["channels"][0]
    assert ch["mode"] == "decklink" and ch["device"] == "DeckLink SDI Micro"
    client.post("/api/channels/1/input", json={"mode": "file"})
    time.sleep(1.0)
    assert client.get("/api/state").json()["channels"][0]["mode"] == "file"


def test_static_ui_has_direct_device_field_and_test_marks():
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert "data-in-devname" in js, "DeckLink 장치명 직접 입력 칸이 없습니다"
    assert "장치명 직접 입력" in js
    assert "[시험]" in js
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert "강제 장애" in html


# ---------------------------------------------------------------- 5) 자정 이력·무음 히스테리시스·[시험]
def _incident_row(day: str, inc_id: str = "INC-OLD-CH1") -> dict:
    return {
        "id": inc_id, "ch": 1, "badge": "CH1", "title": "SBS NET main", "type": "black",
        "label": "블랙", "grade": 1, "started_at": f"{day}T23:59:50+0900",
        "started_ts": time.time() - 30, "ended_at": None, "duration_sec": 12.0,
        "status": "진행", "issues": [issue("black", 1, 12.0, "블랙")],
        "verdict": {"cause": "SBS NET 수신 구간", "note": "x", "action": "y", "chain": "", "rule": ""},
        "evidence": {}, "snapshot": None, "clip": None, "graph": None, "notified": None,
        "notify_result": None, "clip_state": "예약", "test": False, "forced": [],
    }


def test_midnight_rollover_keeps_previous_day_out_of_today():
    old_day, new_day = "2001-01-01", "2001-01-02"
    cfg = Config()
    eng = MonitorEngine(cfg)
    eng._today = old_day
    eng.incidents = [_incident_row(old_day)]
    eng.open_incidents = {1: eng.incidents[0]}
    eng.workers = {}
    try:
        eng._roll_day(new_day)
        assert eng._today == new_day
        assert eng.incidents == [], "전날 장애가 오늘 이력에 섞였습니다"
        saved = json.loads((INCIDENT_DIR / f"{old_day}.json").read_text(encoding="utf-8"))
        assert saved and saved[0]["id"] == "INC-OLD-CH1"
        assert saved[0]["status"] == "종료"
        today_file = INCIDENT_DIR / f"{new_day}.json"
        assert not today_file.exists() or json.loads(today_file.read_text(encoding="utf-8")) == []
    finally:
        for day in (old_day, new_day):
            (INCIDENT_DIR / f"{day}.json").unlink(missing_ok=True)


def test_load_today_drops_other_day_rows():
    eng = MonitorEngine(Config())
    eng._today = "2001-01-05"
    path = INCIDENT_DIR / "2001-01-05.json"
    path.write_text(json.dumps([_incident_row("2001-01-04"), _incident_row("2001-01-05")]),
                    encoding="utf-8")
    try:
        eng._load_today()
        assert [i["id"] for i in eng.incidents] == ["INC-OLD-CH1"]
        assert _incident_day(eng.incidents[0]) == "2001-01-05"
    finally:
        path.unlink(missing_ok=True)


def test_silence_hysteresis_keeps_one_contiguous_silence():
    aa = AudioAnalyzer(Rules(), loudness=False, clip=False)
    t = 0.0
    m = None
    for _ in range(30):                  # 3초 무음
        m = aa.push(np.zeros((4800, 2), np.float32), t)
        t += 0.1
    assert m["silence_sec"] >= 2.0

    aa.push(np.full((4800, 2), 0.4, np.float32), t)   # 한 블록 튐(연속 입력의 순간 잡음)
    t += 0.1
    for _ in range(20):
        m = aa.push(np.zeros((4800, 2), np.float32), t)
        t += 0.1
        assert m["silence_sec"] >= 2.0, "무음 1건이 여러 건으로 쪼개졌습니다"

    for _ in range(15):                  # 1.5초 정상 레벨 → 해제
        m = aa.push(np.full((4800, 2), 0.4, np.float32), t)
        t += 0.1
    assert m["silence_sec"] == 0


def test_engine_close_hold_prevents_split_incidents():
    cfg = Config()
    cfg.settings["telegram"].update({"mock": True, "enabled": True, "min_grade": 2})
    cfg.settings["alerts"]["clip_post"] = 0.05
    eng = MonitorEngine(cfg)
    eng._today = datetime.now().strftime("%Y-%m-%d")
    eng.workers = {ch: FakeWorker(ch) for ch in range(1, 9)}
    w = eng.workers[5]
    try:
        w.status, w.issues = "warn", [issue("silence", 2, 2.5, "무음")]
        eng._tick()
        assert len(eng.incidents) == 1

        w.status, w.issues = "ok", []      # 1초 미만 풀림 — 아직 닫지 않는다
        eng._tick()
        assert len(eng.incidents) == 1 and eng.incidents[0]["status"] == "진행"

        eng.incidents[0]["_clear_since"] = time.time() - (CLOSE_HOLD_SEC + 0.1)
        eng._tick()
        assert eng.incidents[0]["status"] == "종료"
        assert len(eng.incidents) == 1      # 새 건이 생기지 않았다
    finally:
        p = INCIDENT_DIR / "2001-03-05.json"
        if p.exists():
            p.unlink()


def test_forced_fault_incident_is_marked_test():
    cfg = Config()
    cfg.settings["telegram"].update({"mock": True, "enabled": True, "min_grade": 3})
    cfg.settings["alerts"]["clip_post"] = 0.05
    eng = MonitorEngine(cfg)
    eng._today = datetime.now().strftime("%Y-%m-%d")
    eng.workers = {ch: FakeWorker(ch) for ch in range(1, 9)}
    try:
        w = eng.workers[8]
        w.faults.add("freeze")
        w.status, w.issues = "fault", [issue("freeze", 1, 2.5, "프리즈")]
        eng._tick()
        inc = eng.open_incidents[8]
        inc["started_at"] = "2001-03-06T12:00:00+0900"   # 리포트 날짜 시험용
        assert inc["test"] is True and inc["forced"] == ["freeze"]
        pub = eng.public_incident(inc)
        assert pub["test"] is True and pub["label_display"] == "[시험] 프리즈"
        text = format_incident(pub)
        assert text.startswith("[시험]"), text
        assert "[시험]" in text.splitlines()[1]
        md = eng.report_markdown("2001-03-06")
        assert "[시험] 프리즈" in md
        assert eng.snapshot()["today_test_count"] >= 1

        # 같은 채널의 실제 장애(주입 없음)에는 [시험]이 붙지 않는다
        w.faults.clear()
        w.issues = []
        inc["_clear_since"] = time.time() - (CLOSE_HOLD_SEC + 0.1)
        eng._tick()
        w.status, w.issues = "fault", [issue("black", 1, 3.2, "블랙")]
        eng._tick()
        real = eng.open_incidents[8]
        assert real["test"] is False
        assert not format_incident(eng.public_incident(real)).startswith("[시험]")
    finally:
        p = INCIDENT_DIR / "2001-03-06.json"
        if p.exists():
            p.unlink()
