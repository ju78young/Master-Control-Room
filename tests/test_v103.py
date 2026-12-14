"""v1.0.3 재현 시험 — 사용자 요청 [#34848] A·B·C 항목을 하나씩 고정한다.

A. 입력 선택 화면 (입력 종류·적용·비활성·즉시 갱신·원자적 저장·일괄 집계·
   영상/오디오 동시 전환·전환 중 가짜 무신호·끊김 재연결·채널별 입력 상태)
B. 8채널 보드 대비 (포트 배정·중복 경고·장치 이름 파싱·문서 문구)
C. 감시 로직 (복구 시 이력 판정 보존)

각 시험은 수정 전 코드에서 실패하는 것을 먼저 확인하고 고친다.
"""
from __future__ import annotations

import copy
import json
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import channel as channel_mod
from sdi_monitor import decklink
from sdi_monitor.channel import ChannelWorker
from sdi_monitor.config import (BASE_DIR, CHANNELS_PATH, INCIDENT_DIR, SAMPLES_DIR,
                                SETTINGS_PATH, STATIC_DIR, Config)
from sdi_monitor.engine import CLOSE_HOLD_SEC, MonitorEngine
from sdi_monitor.server import create_app


# ---------------------------------------------------------------- 공통
@pytest.fixture
def keep_runtime():
    """시험이 runtime/channels.json·settings.json을 바꿔도 원래대로 되돌린다."""
    files = (CHANNELS_PATH, SETTINGS_PATH)
    backup = {p: (p.read_bytes() if p.exists() else None) for p in files}
    yield
    for p, data in backup.items():
        if data is None:
            p.unlink(missing_ok=True)
        else:
            p.write_bytes(data)


def worker(ch: int = 1) -> ChannelWorker:
    cfg = Config()
    return ChannelWorker(cfg.channel(ch), cfg)


def issue(kind: str, grade: int, sec: float = 3.0, label: str | None = None) -> dict:
    return {"type": kind, "label": label or kind, "grade": grade, "sec": sec}


class FakeWorker:
    def __init__(self, ch: int) -> None:
        from sdi_monitor.recorder import FrameRing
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
        self.cfg = {"mode": "file", "source": ""}
        self.mode = "file"
        self.device = ""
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

    def input_status(self) -> dict:
        return {"state": "receiving", "text": "수신 중", "detail": ""}


# ============================================================ A1 입력 종류
def test_input_kind_sample_restores_default_sample(keep_runtime):
    cfg = Config()
    sample = str(SAMPLES_DIR / "ch1.mp4")
    cfg.set_source(1, "https://example.com/live/x.m3u8",
                   origin="https://www.youtube.com/watch?v=abc123")
    assert cfg.channel(1)["kind"] == "url"

    c = cfg.set_input(1, kind="sample")
    assert c["kind"] == "sample" and c["mode"] == "file"
    assert c["source"] == sample, "테스트 영상으로 돌아가면 기본 샘플 파일이어야 합니다"
    assert c["origin"] == "", "이전 URL(origin)이 남았습니다"


def test_input_kind_file_and_url_are_distinguished(keep_runtime):
    cfg = Config()
    f = cfg.set_input(1, kind="file", source=str(SAMPLES_DIR / "ch2.mp4"))
    assert f["kind"] == "file" and f["source"].endswith("ch2.mp4") and f["mode"] == "file"

    u = cfg.set_input(1, kind="url", source="https://example.com/live/index.m3u8",
                      origin="https://example.com/live/index.m3u8")
    assert u["kind"] == "url" and u["source"].startswith("https://")
    assert cfg.channel(1)["kind"] == "url"


def test_input_kind_decklink_needs_device(keep_runtime):
    cfg = Config()
    with pytest.raises(ValueError):
        cfg.set_input(3, kind="decklink", device="")
    assert cfg.channel(3)["kind"] == "sample", "실패했는데 입력 종류가 바뀌었습니다"
    c = cfg.set_input(3, kind="decklink", device="DeckLink SDI (1)", format_code="Hi59")
    assert c["mode"] == "decklink" and c["device"] == "DeckLink SDI (1)"


def test_input_kind_rejects_unknown(keep_runtime):
    cfg = Config()
    with pytest.raises(ValueError):
        cfg.set_input(1, kind="camera")


# ============================================================ A5 원자적 저장
def test_set_input_keeps_previous_state_when_save_fails(keep_runtime, monkeypatch):
    cfg = Config()
    before_inputs = copy.deepcopy(cfg.inputs)
    before_sources = dict(cfg.sources)

    def boom() -> None:
        raise OSError("disk full")

    monkeypatch.setattr(cfg, "_save_channels", boom)
    with pytest.raises(OSError):
        cfg.set_input(1, kind="decklink", device="DeckLink SDI (2)", format_code="Hi59")
    assert cfg.inputs == before_inputs, "저장 실패 후 메모리 상태가 바뀌었습니다"
    assert cfg.sources == before_sources


def test_set_input_validation_error_does_not_mutate(keep_runtime):
    cfg = Config()
    before = copy.deepcopy(cfg.inputs)
    with pytest.raises(ValueError):
        cfg.set_input(1, kind="file", source="/no/such/file.mp4")
    assert cfg.inputs == before


# ============================================================ A6 set_source 모드
def test_engine_set_source_updates_worker_mode(keep_runtime):
    cfg = Config()
    eng = MonitorEngine(cfg)
    w = worker(1)
    w.mode = "decklink"
    w.cfg["mode"] = "decklink"
    eng.workers = {1: w}
    eng.set_source(1, str(SAMPLES_DIR / "ch3.mp4"))
    assert w.mode == "file", "소스를 파일로 바꿨는데 워커 모드가 decklink 그대로입니다"
    assert w.cfg["mode"] == "file" and w.cfg["kind"] == "file"
    assert w.path.endswith("ch3.mp4")


# ============================================================ A8 영상·오디오 동시 전환
def test_one_reload_switches_video_and_audio_threads(keep_runtime):
    w = worker(1)
    w.start()
    try:
        deadline = time.time() + 10
        while time.time() < deadline and not (w.audio_available and w._frames_ok):
            time.sleep(0.1)
        assert w.audio_available and w._frames_ok

        w.reload(str(SAMPLES_DIR / "ch2.mp4"))
        deadline = time.time() + 10
        while time.time() < deadline and not str(getattr(w, "_audio_path", "")).endswith("ch2.mp4"):
            time.sleep(0.1)
        assert str(getattr(w, "_audio_path", "")).endswith("ch2.mp4"), \
            "오디오 스레드가 새 소스로 바뀌지 않았습니다"
        assert w._video_gen == w._gen, "영상 스레드가 새 세대를 받지 않았습니다"
        # 오디오는 디코딩 블록(최대 0.2초)을 마친 뒤 세대를 갱신한다 — 잠깐 기다려 확인한다
        # (맥처럼 느린 환경에서 바로 단정하면 경합으로 간헐 실패한다, v1.1.16).
        deadline = time.time() + 3
        while time.time() < deadline and w._audio_gen != w._gen:
            time.sleep(0.1)
        assert w._audio_gen == w._gen, "오디오 스레드가 새 세대를 받지 않았습니다"
    finally:
        w.stop()
        w.join(3.0)


# ============================================================ A9 전환 중 가짜 무신호
def test_reload_resets_signal_clock_and_startup_grace(keep_runtime):
    w = worker(1)
    now = time.time()
    w.last_frame_at = now - 3.0          # 이전 소스에서 3초째 프레임이 없던 상태
    w._frames_ok = True
    w.reload(str(SAMPLES_DIR / "ch2.mp4"))

    assert w.last_frame_at == 0.0, "소스 전환 시 last_frame_at을 초기화하지 않았습니다"
    assert w.nosignal_seconds(now) == 0.0
    w._refresh_issues(now + 1.6)        # 새 입력이 1.6초 늦게 열려도
    assert not any(i["type"] == "nosignal" for i in w.issues), \
        "전환 직후 가짜 무신호(1등급)가 만들어졌습니다"


# ============================================================ A10 재연결·재해석
class FakeCap:
    """열리기는 하지만 프레임은 절대 오지 않는 스트림(끊긴 연결)."""

    open_count = 0
    released = 0

    def __init__(self, path, *a, **k):
        FakeCap.open_count += 1
        self.path = path

    def isOpened(self):  # noqa: N802
        return True

    def get(self, prop):
        return 15.0

    def read(self):
        time.sleep(0.05)
        return False, None

    def set(self, *a):
        return True

    def release(self):
        FakeCap.released += 1


def test_stream_read_failure_reopens_and_reresolves_origin(monkeypatch, keep_runtime):
    FakeCap.open_count = FakeCap.released = 0
    calls: list[str] = []

    def fake_resolve(url: str, timeout: int = 20):
        calls.append(url)
        return "https://cdn.example.com/fresh/index.m3u8", "가짜 스트림"

    monkeypatch.setattr(channel_mod.cv2, "VideoCapture", FakeCap)
    monkeypatch.setattr(channel_mod.sources, "resolve_page_url", fake_resolve)

    cfg = Config()
    cfg_data = cfg.channel(1)
    cfg_data.update({"mode": "file", "source": "https://cdn.example.com/expired/index.m3u8",
                     "origin": "https://www.youtube.com/watch?v=abc123", "kind": "url"})
    w = ChannelWorker(cfg_data, cfg)
    w._reresolve_cooldown = 0.0
    th = threading.Thread(target=w._video_loop, daemon=True)
    th.start()
    try:
        time.sleep(3.0)
    finally:
        w.stop()
        th.join(2.0)

    assert FakeCap.open_count >= 2, "끊긴 스트림 연결을 다시 열지 않았습니다"
    assert calls, "만료된 주소를 저장해 둔 origin으로 다시 해석하지 않았습니다"
    assert "fresh" in w.path, "재해석한 새 주소로 바뀌지 않았습니다"


# ============================================================ A11 채널별 입력 상태
def test_input_status_states(keep_runtime):
    cfg = Config()
    w = worker(1)
    now = time.time()

    w.last_frame_at = now - 0.2
    w._frames_ok = True
    w.error = ""
    assert w.input_status(now)["text"] == "수신 중"

    w.last_frame_at = 0.0
    w._frames_ok = False
    w._rx_started_at = now - 0.5
    st = w.input_status(now)
    assert st["text"] == "연결 중", st

    w._rx_started_at = now - 10
    w.last_frame_at = now - 10
    w.error = "영상 파일을 열 수 없습니다"
    st = w.input_status(now)
    assert st["text"] in ("끊김", "오류") and st["detail"], st

    w2 = worker(2)
    w2.mode = "decklink"
    w2.device = ""
    st2 = w2.input_status()
    assert st2["text"] == "오류" and "장치" in st2["detail"], st2


# ============================================================ B1 보드 포트 배정
def test_board_ports_default_to_channel_and_can_change(keep_runtime):
    cfg = Config()
    assert [cfg.channel(ch)["port_no"] for ch in range(1, 9)] == list(range(1, 9))
    c = cfg.set_port(2, 5)
    assert c["port_no"] == 5
    assert cfg.channel(2)["port_no"] == 5


def test_board_port_duplicate_warns(keep_runtime):
    cfg = Config()
    cfg.set_port(2, 3)
    warns = cfg.port_warnings()
    assert warns, "같은 포트를 두 채널에 배정했는데 경고가 없습니다"
    assert warns[0]["port"] == 3 and set(warns[0]["channels"]) == {2, 3}
    assert cfg.port_warnings_text()


# ============================================================ B2 장치 이름 파싱
BRACKET_OUT = """
[decklink @ 0x7f8a2c001234]  'DeckLink SDI Micro'
[decklink @ 0x7f8a2c001234]  'DeckLink Quad (1)'
"""
HEX_ID_OUT = """
46:00000000:002e0a00 [DeckLink SDI (1)]
47:00000000:002e0a01 [DeckLink SDI (2)]
"""


def test_parse_devices_module_prefixed_quoted_line():
    devs = decklink.parse_devices(BRACKET_OUT)
    assert [d["name"] for d in devs] == ["DeckLink SDI Micro", "DeckLink Quad (1)"], devs


def test_parse_devices_hex_id_prefix_uses_bracket_name():
    devs = decklink.parse_devices(HEX_ID_OUT)
    assert [d["name"] for d in devs] == ["DeckLink SDI (1)", "DeckLink SDI (2)"], devs
    assert all(":" not in d["name"] and "[" not in d["name"] for d in devs)


# ============================================================ B3 문서 문구
def test_docs_do_not_claim_cable_loss_is_nosignal():
    readme = (BASE_DIR / "README.md").read_text(encoding="utf-8")
    notes = (BASE_DIR / "RELEASE_NOTES_v1.0.3.md").read_text(encoding="utf-8") \
        if (BASE_DIR / "RELEASE_NOTES_v1.0.3.md").exists() else ""
    for text in (readme, notes):
        assert "무신호로 잡히" not in text and "무신호로\n잡히게" not in text, \
            "케이블이 빠지면 무신호로 잡힌다는 단정 문구가 남아 있습니다"
    assert "미검증" in readme


def test_ui_has_four_input_kinds_and_disables_sdi_without_board():
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    for label in ("테스트 영상", "로컬 파일", "유튜브·스트림 URL", "SDI 보드"):
        assert label in js, label
    assert "data-in-kind" in js, "입력 종류 선택 칸이 없습니다"
    assert "disabled" in js
    # 적용 버튼 없이 종류만 바꿔 반영되면 안 된다
    assert "data-in-apply" in js


# ============================================================ C1 복구 후 이력 판정
def test_incident_verdict_kept_after_recovery(keep_runtime):
    cfg = Config()
    eng = MonitorEngine(cfg)
    day = datetime.now().strftime("%Y-%m-%d")
    eng._today = day
    eng.workers = {ch: FakeWorker(ch) for ch in range(1, 9)}
    w8 = eng.workers[8]
    w8.status, w8.issues = "fault", [issue("freeze", 1, 2.4, "프리즈")]
    try:
        eng._tick()
        inc = eng.open_incidents[8]
        cause = inc["verdict"]["cause"]
        assert "MUX OUT" in cause

        w8.status, w8.issues = "ok", []          # 장애 복구
        inc["_clear_since"] = time.time() - (CLOSE_HOLD_SEC + 0.1)
        eng._tick()

        assert inc["status"] == "종료"
        assert inc["verdict"]["cause"] == cause, \
            f"복구되면서 이력 판정이 덮어써졌습니다: {inc['verdict']}"
        assert "이상 없음" not in inc["verdict"]["cause"]
        pub = eng.public_incident(inc)
        assert "이상 없음" not in pub["verdict"]["cause"]
        saved = json.loads((INCIDENT_DIR / f"{day}.json").read_text(encoding="utf-8"))
        row = next(r for r in saved if r["id"] == inc["id"])
        assert row["verdict"]["cause"] == cause
    finally:
        eng.workers = {}
        p = INCIDENT_DIR / f"{day}.json"
        if p.exists():
            p.unlink()


# ============================================================ API (A1·A3·A7·A2·B1)
@pytest.fixture(scope="module")
def client():
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    with TestClient(app) as c:
        time.sleep(1.5)
        yield c


def test_api_apply_returns_updated_channel_and_state(client):
    r = client.post("/api/channels/1/input", json={"kind": "sample"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["channel"]["kind"] == "sample"
    assert j["channel"]["source"].endswith("ch1.mp4")
    st = client.get("/api/state").json()["channels"][0]
    assert st["source"].endswith("ch1.mp4") and st["kind"] == "sample"
    assert st["input_state"]["text"] in ("연결 중", "수신 중", "끊김", "오류")


def test_api_apply_url_kind_and_back_to_sample(client):
    r = client.post("/api/channels/2/input",
                    json={"kind": "url", "path": "https://example.com/live/index.m3u8"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["channel"]["kind"] == "url" and j["channel"]["source"].startswith("https://")
    r2 = client.post("/api/channels/2/input", json={"kind": "sample"})
    assert r2.json()["channel"]["source"].endswith("ch2.mp4")
    assert r2.json()["channel"]["origin"] == ""


def test_api_decklink_kind_rejected_without_device_or_board(client):
    dev = client.get("/api/decklink/devices").json()
    assert dev["ok"] is False and dev["devices"] == []     # 이 환경에는 보드가 없다
    r = client.post("/api/channels/3/input", json={"kind": "decklink", "device": ""})
    assert r.status_code == 400


def test_api_state_reports_port_no_and_input_state(client):
    st = client.get("/api/state").json()
    assert [c["port_no"] for c in st["channels"]] == list(range(1, 9))
    for c in st["channels"]:
        assert set(c["input_state"]) >= {"state", "text", "detail"}


def test_api_bulk_sources_reports_ok_and_fail_counts(client):
    urls = [str(SAMPLES_DIR / f"ch{i}.mp4") for i in range(1, 6)]
    urls += ["/no/such/6.mp4", str(SAMPLES_DIR / "ch7.mp4"), "/no/such/8.mp4"]
    r = client.post("/api/channels/sources", json={"sources": urls})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["summary"] == {"ok": 6, "fail": 2}, j
    assert len(j["errors"]) == 2 and "CH6" in j["errors"][0]


def test_api_bulk_apply_counts_and_warnings(client):
    chans = [{"ch": ch, "kind": "sample"} for ch in range(1, 9)]
    chans[2] = {"ch": 3, "kind": "file", "path": "/no/such/ch3.mp4"}
    r = client.post("/api/input/apply", json={"channels": chans})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["summary"] == {"ok": 7, "fail": 1}, j
    assert j["errors"] and j["errors"][0]["ch"] == 3

    dup = [{"ch": 1, "kind": "decklink", "device": "DeckLink SDI (1)", "port_no": 1},
           {"ch": 2, "kind": "decklink", "device": "DeckLink SDI (1)", "port_no": 1}]
    j2 = client.post("/api/input/apply", json={"channels": dup}).json()
    assert j2["warnings"], "같은 포트 중복 배정 경고가 응답에 없습니다"
    client.post("/api/input/apply", json={"channels": [{"ch": ch, "kind": "sample"}
                                                        for ch in range(1, 9)]})


def test_api_duplicate_port_warning_on_single_apply(client):
    j = client.post("/api/channels/2/input",
                    json={"kind": "decklink", "device": "DeckLink SDI (1)", "port_no": 1}).json()
    assert j["warnings"], j
    client.post("/api/channels/2/input", json={"kind": "sample"})
    client.post("/api/channels/2/input",
                json={"kind": "decklink", "device": "DeckLink SDI (1)", "port_no": 2})
    client.post("/api/input/apply", json={"channels": [{"ch": ch, "kind": "sample"}
                                                        for ch in range(1, 9)]})
