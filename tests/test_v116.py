"""v1.1.6 테스트 — 로고 검출(참조 로고 + YOLO) · 광고 시간 오알람 방지
(검사 시간대·프로그램 모드·EPG) · EPG 연동(UBC 자동 가져오기·XMLTV·플레이아웃).
하드웨어 없이 검증 가능한 부분만 다룬다."""

import io
from datetime import datetime, timedelta

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from sdi_monitor import config as cfgmod
from sdi_monitor.analysis import Rules, evaluate
from sdi_monitor.config import STORAGE, Config
from sdi_monitor.epg import (
    EpgData,
    EpgManager,
    KST,
    ScheduleSource,
    UBC_SCHEDULE_URL_DEFAULT,
    fetch_ubc_schedule,
    parse_playout_json,
    parse_ubc_html,
    parse_xmltv,
)
from sdi_monitor.logo import (
    LOGO_DEFAULT,
    LogoDetector,
    in_windows,
    logo_mode_for,
    normalize_logo_config,
    parse_hhmm,
)
from sdi_monitor.server import create_app


@pytest.fixture()
def store(tmp_path):
    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    yield
    STORAGE.set_root(old)


@pytest.fixture()
def client(store):
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    with TestClient(create_app(cfg)) as c:
        yield c


# ---------------------------------------------------------------- 합성 로고 화면
def _logo_pattern(w=60, h=30):
    """또렷한 가짜 로고 — 흰 바탕에 검은 대각선 + 빨간 네모(템플릿 매칭용)."""
    img = np.full((h, w, 3), 255, np.uint8)
    cv2.line(img, (0, 0), (w - 1, h - 1), (0, 0, 0), 4)
    cv2.rectangle(img, (w - 18, 4), (w - 4, h - 5), (0, 0, 255), -1)
    return img


def _frame_with_logo():
    frame = np.full((360, 640, 3), 40, np.uint8)   # 어두운 배경
    frame[10:40, 500:560] = _logo_pattern()
    return frame


def _frame_without_logo():
    return np.full((360, 640, 3), 40, np.uint8)


def _detector(tmp_path, cfg=None):
    return LogoDetector(1, tmp_path / "logos", tmp_path / "models", cfg or {})


# ---------------------------------------------------------------- 템플릿 매칭 검출
def test_template_detects_registered_logo(tmp_path):
    det = _detector(tmp_path)
    assert not det.configured
    det.save_reference(_logo_pattern())
    assert det.configured
    meas = det.update(_frame_with_logo(), 1000.0)
    assert meas["logo_seen"] is True
    assert meas["logo_score"] >= 0.6
    assert meas["logo_backend"] == "template"
    assert meas["logo_missing_sec"] == 0.0


def test_missing_logo_accumulates_seconds(tmp_path):
    det = _detector(tmp_path)
    det.save_reference(_logo_pattern())
    det.update(_frame_with_logo(), 1000.0)
    assert det.update(_frame_without_logo(), 1005.0)["logo_missing_sec"] == 5.0
    assert det.update(_frame_without_logo(), 1011.0)["logo_missing_sec"] == 11.0


def test_no_reference_means_no_false_alarm(tmp_path):
    det = _detector(tmp_path)
    meas = det.update(_frame_without_logo(), 1000.0)
    assert meas["logo_configured"] is False
    assert meas["logo_missing_sec"] == 0.0   # 참조 로고가 없으면 안 보인 시간도 쌓지 않는다


def test_missing_sec_is_zero_before_first_check(tmp_path):
    det = _detector(tmp_path)
    det.save_reference(_logo_pattern())
    assert det.update(_frame_without_logo(), 1000.0)["logo_missing_sec"] == 0.0


def test_region_limits_search_area(tmp_path):
    det = _detector(tmp_path, {"region": [0.78, 0.02, 0.15, 0.12]})
    det.save_reference(_logo_pattern())
    assert det.update(_frame_with_logo(), 1000.0)["logo_seen"] is True
    det2 = _detector(tmp_path, {"region": [0.0, 0.0, 0.2, 0.2]})
    det2.save_reference(_logo_pattern())
    assert det2.update(_frame_with_logo(), 1000.0)["logo_seen"] is False


def test_forced_missing_for_test_injection(tmp_path):
    det = _detector(tmp_path)
    det.save_reference(_logo_pattern())
    det.update(_frame_with_logo(), 1000.0)
    det.set_forced_missing(True)
    assert det.update(_frame_with_logo(), 1005.0)["logo_missing_sec"] == 5.0
    det.set_forced_missing(False)
    assert det.update(_frame_with_logo(), 1006.0)["logo_missing_sec"] == 0.0


def test_reference_save_and_remove(tmp_path):
    det = _detector(tmp_path)
    det.save_reference(_logo_pattern())
    assert det.has_reference()
    assert det.remove_reference() is True
    assert not det.has_reference()
    assert det.remove_reference() is False


def test_detector_measures_regardless_of_enabled(tmp_path):
    # 검출기는 측정만 한다 — 켜기/끄기 게이팅은 logo_mode_for(워커)에서 한다.
    det = _detector(tmp_path, {"enabled": False})
    det.save_reference(_logo_pattern())
    meas = det.update(_frame_with_logo(), 1000.0)
    assert meas["logo_seen"] is True
    assert logo_mode_for({"enabled": False}, True,
                         datetime(2026, 12, 12, 12, 0), epg_now=True) == "off"


# ---------------------------------------------------------------- 로고 설정 검증
def test_logo_config_defaults():
    cfg = normalize_logo_config(None)
    assert cfg == LOGO_DEFAULT
    assert cfg["enabled"] is False   # 기본은 꺼짐 — 켜는 건 채널별로
    assert cfg["sec"] == 10.0
    assert cfg["schedule"]["mode"] == "epg"
    assert cfg["schedule"]["outside"] == "off"


def test_logo_config_validation_errors():
    for bad in ({"sec": 0}, {"sec": 301}, {"threshold": 0.2}, {"threshold": 0.96},
                {"backend": "clip"}, {"schedule": {"mode": "soon"}},
                {"schedule": {"outside": "alarm"}},
                {"schedule": {"windows": [{"start": "25:00", "end": "26:00"}]}},
                {"schedule": {"windows": [{"start": f"0{i}:00", "end": "23:00"}
                                          for i in range(25)]}},
                {"region": [0, 0, 2, 1]}, {"region": [0, 0, 1]}):
        with pytest.raises(ValueError):
            normalize_logo_config(bad)


def test_parse_hhmm_and_windows():
    assert parse_hhmm("06:30") == 390
    assert parse_hhmm("24:00") is None   # 24시는 시각이 아니라 "그날 끝" — 창에서만 허용
    assert parse_hhmm("25:00") is None
    # 자정 넘김 시간대
    wins = [{"start": "22:00", "end": "02:00"}]
    assert in_windows(wins, datetime(2026, 12, 12, 23, 0)) is True
    assert in_windows(wins, datetime(2026, 12, 13, 1, 0)) is True
    assert in_windows(wins, datetime(2026, 12, 12, 12, 0)) is False
    # 24:00 끝 시간 — 그날 자정까지
    assert in_windows([{"start": "06:00", "end": "24:00"}],
                      datetime(2026, 12, 12, 23, 30)) is True
    # 요일 필터 (2026-12-12는 토요일, weekday()=5) — 요일은 창마다 정한다
    assert datetime(2026, 12, 12).weekday() == 5
    assert in_windows([{"start": "00:00", "end": "24:00", "days": [5]}],
                      datetime(2026, 12, 12, 12, 0)) is True
    assert in_windows([{"start": "00:00", "end": "24:00", "days": [0]}],
                      datetime(2026, 12, 12, 12, 0)) is False


def test_logo_mode_for_all_modes():
    now = datetime(2026, 12, 12, 12, 0)   # 토요일 낮
    base = normalize_logo_config({"enabled": True, "schedule": {"mode": "always"}})
    assert logo_mode_for(base, False, now) == "check"
    win_cfg = normalize_logo_config({"enabled": True, "schedule": {
        "mode": "windows", "windows": [{"start": "06:00", "end": "18:00"}]}})
    assert logo_mode_for(win_cfg, False, now) == "check"
    assert logo_mode_for(win_cfg, False, datetime(2026, 12, 12, 20, 0)) == "off"
    warn_cfg = normalize_logo_config({"enabled": True, "schedule": {
        "mode": "windows", "windows": [{"start": "06:00", "end": "18:00"}],
        "outside": "warn"}})
    assert logo_mode_for(warn_cfg, False, datetime(2026, 12, 12, 20, 0)) == "warn"
    pgm_cfg = normalize_logo_config({"enabled": True, "schedule": {"mode": "program"}})
    assert logo_mode_for(pgm_cfg, True, now) == "check"
    assert logo_mode_for(pgm_cfg, False, now) == "off"
    # EPG — 프로그램 중이면 검사, 아니면 쉬고, 모르면 시간대로 폴백
    epg_cfg = normalize_logo_config({"enabled": True, "schedule": {
        "mode": "epg", "windows": [{"start": "06:00", "end": "18:00"}]}})
    assert logo_mode_for(epg_cfg, False, now, epg_now=True) == "check"
    assert logo_mode_for(epg_cfg, False, now, epg_now=False) == "off"
    assert logo_mode_for(epg_cfg, False, now, epg_now=None) == "check"
    assert logo_mode_for(epg_cfg, False, datetime(2026, 12, 12, 20, 0),
                         epg_now=None) == "off"
    # 로고 검출 꺼져 있으면 어떤 모드든 off
    off_cfg = normalize_logo_config({"enabled": False})
    assert logo_mode_for(off_cfg, True, now, epg_now=True) == "off"


# ---------------------------------------------------------------- evaluate() 로고 판정
def _fm(**kw):
    base = {"logo_seen": False, "logo_missing_sec": 11.0, "logo_configured": True}
    base.update(kw)
    return base


def test_evaluate_logo_fires_at_limit():
    issues = evaluate(_fm(), {}, Rules(), logo_mode="check")
    logo = [i for i in issues if i["type"] == "logo"]
    assert len(logo) == 1
    assert logo[0]["grade"] == 2
    assert logo[0]["sec"] == 11.0


def test_evaluate_logo_warn_mode_forces_grade_zero():
    issues = evaluate(_fm(), {}, Rules(), logo_mode="warn")
    logo = [i for i in issues if i["type"] == "logo"]
    assert len(logo) == 1
    assert logo[0]["grade"] == 0


def test_evaluate_logo_off_suppresses():
    assert evaluate(_fm(), {}, Rules(), logo_mode="off") == []


def test_evaluate_logo_below_sec_no_issue():
    assert evaluate(_fm(logo_missing_sec=9.0), {}, Rules(), logo_mode="check") == []


def test_evaluate_logo_suppressed_when_black():
    fm = _fm(black=True, black_sec=11.0)
    assert [i for i in evaluate(fm, {}, Rules(), logo_mode="check")
            if i["type"] == "logo"] == []


def test_evaluate_logo_suppressed_when_test_pattern():
    assert evaluate(_fm(), {}, Rules(), logo_mode="check", test_pattern=True) == []


def test_evaluate_logo_grade_one_via_item_cfg():
    cfg = {"logo": {"enabled": True, "grade": 1, "sec": 10.0, "alarm": True}}
    issues = evaluate(_fm(), {}, Rules(), logo_mode="check", item_cfg=cfg)
    assert [i for i in issues if i["type"] == "logo"][0]["grade"] == 1


def test_evaluate_logo_sec_override_via_item_cfg():
    cfg = {"logo": {"enabled": True, "grade": 2, "sec": 20.0, "alarm": True}}
    assert evaluate(_fm(), {}, Rules(), logo_mode="check", item_cfg=cfg) == []


# ---------------------------------------------------------------- Config — 로고·EPG
def test_version_is_1_1_6():
    assert cfgmod.VERSION == "1.1.12"


def test_config_logo_defaults(store):
    cfg = Config()
    logo = cfg.logo_config(1)
    assert logo["enabled"] is False   # 기본은 꺼짐
    assert logo["sec"] == 10.0
    assert logo["schedule"]["mode"] == "epg"
    assert cfg.channel(1)["logo"]["sec"] == 10.0


def test_config_set_logo_config_roundtrip(store):
    cfg = Config()
    out = cfg.set_logo_config(1, {"sec": 30, "schedule": {"mode": "windows",
                              "windows": [{"start": "06:00", "end": "24:00"}]}})
    assert out["sec"] == 30
    # days를 안 정하면 매일([0..6])로 채워진다
    assert out["schedule"]["windows"] == [{"start": "06:00", "end": "24:00",
                                           "days": [0, 1, 2, 3, 4, 5, 6]}]
    assert cfg.logo_config(1)["schedule"]["mode"] == "windows"
    with pytest.raises(ValueError):
        cfg.set_logo_config(1, {"sec": 0})


def test_config_program_mode(store):
    cfg = Config()
    assert cfg.program_mode() is False
    assert cfg.set_program_mode(True) is True
    assert cfg.program_mode() is True
    assert cfg.set_program_mode(False) is False


def test_config_epg_defaults(store):
    cfg = Config()
    epg = cfg.epg_settings()
    assert epg["enabled"] is True
    assert epg["ubc_url"] == UBC_SCHEDULE_URL_DEFAULT
    assert epg["refresh_minutes"] == 30
    assert epg["mapping"] == {}


def test_config_set_epg_settings_validation(store):
    cfg = Config()
    out = cfg.set_epg_settings({"refresh_minutes": 60,
                                "mapping": {"1": "ubc-tv"}})
    assert out["refresh_minutes"] == 60
    assert out["mapping"] == {"1": "ubc-tv"}
    for bad in ({"refresh_minutes": 1}, {"refresh_minutes": 300}):
        with pytest.raises(ValueError):
            cfg.set_epg_settings(bad)
    # 없는 채널·빈 ID 매핑은 조용히 빠진다(400이 아니다)
    out = cfg.set_epg_settings({"mapping": {"99": "x", "1": ""}})
    assert out["mapping"] == {}


def test_config_issue_meta_includes_logo(store):
    meta = Config.issue_meta()
    logo = [m for m in meta if m["key"] == "logo"]
    assert len(logo) == 1
    assert logo[0]["default"]["grade"] == 2
    assert logo[0]["default"]["sec"] == 10.0
    assert "logo" in cfgmod.ISSUE_ORDER


# ---------------------------------------------------------------- EPG 파싱
def test_parse_xmltv_with_timezone_offsets():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<tv><channel id="ubc-tv"><display-name>UBC</display-name></channel>
<programme channel="ubc-tv" start="20261212090000 +0900" stop="20261212100000 +0900">
<title>아침 뉴스</title></programme>
<programme channel="kbs1" start="20261212000000 +0000" stop="20261212010000 +0000">
<title>심야</title></programme></tv>"""
    data = parse_xmltv(xml, "xmltv")
    assert data.error == ""
    assert set(data.programmes) == {"ubc-tv", "kbs1"}
    p = data.programmes["ubc-tv"][0]
    assert p.title == "아침 뉴스"
    assert p.start == datetime(2026, 12, 12, 9, 0, tzinfo=KST)
    # +0000 → KST로 9시간 뒤
    assert data.programmes["kbs1"][0].start == datetime(2026, 12, 12, 9, 0, tzinfo=KST)
    assert data.current("ubc-tv", datetime(2026, 12, 12, 9, 30, tzinfo=KST)) is not None
    assert data.current("ubc-tv", datetime(2026, 12, 12, 11, 0, tzinfo=KST)) is None


def test_parse_ubc_html_includes_24h():
    html = """<html><body>
    <div>06:00 모닝와이드</div>
    <div>07:30 아침 뉴스</div>
    <div>24:10 심야 영화</div>
    </body></html>"""
    today = datetime(2026, 12, 12, tzinfo=KST)
    progs = parse_ubc_html(html, today)
    assert [p.title for p in progs] == ["모닝와이드", "아침 뉴스", "심야 영화"]
    assert progs[0].start == datetime(2026, 12, 12, 6, 0, tzinfo=KST)
    assert progs[0].stop == datetime(2026, 12, 12, 7, 30, tzinfo=KST)
    # 24:10 → 다음 날 00:10
    assert progs[2].start == datetime(2026, 12, 13, 0, 10, tzinfo=KST)


def test_fetch_ubc_schedule_monkeypatched(monkeypatch):
    html = b"<div>09:00 \xeb\x89\xb4\xec\x8a\xa4</div>"

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return html

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: _Resp())
    data = fetch_ubc_schedule("https://example.invalid/onair/tv")
    assert data.error == ""
    assert len(data.programmes["ubc-tv"]) == 1
    assert data.programmes["ubc-tv"][0].title == "뉴스"


def test_fetch_ubc_schedule_failure_is_error_string(monkeypatch):
    def _boom(*a, **k):
        raise OSError("연결 안 됨")

    monkeypatch.setattr("urllib.request.urlopen", _boom)
    data = fetch_ubc_schedule("https://example.invalid/onair/tv")
    assert "연결 안 됨" in data.error
    assert data.programmes == {}


def test_parse_playout_json():
    data = parse_playout_json('{"programmes": [{"channel": "ubc-tv", '
                              '"title": "뉴스", "start": "2026-12-12T09:00:00+09:00", '
                              '"stop": "2026-12-12T10:00:00+09:00"}]}')
    assert data.error == ""
    assert data.programmes["ubc-tv"][0].title == "뉴스"
    bad = parse_playout_json('{"programmes": "아님"}')
    assert bad.error


# ---------------------------------------------------------------- EPG 소스 우선순위
class _StubSource(ScheduleSource):
    name = "stub"
    label = "가짜"
    configured = True

    def __init__(self, name, data):
        self.name = name
        self._data = data

    def fetch(self):
        return self._data


def _epg_data(source, title, hours=(-1, 2), error=""):
    from sdi_monitor.epg import Programme

    now = datetime.now(KST)
    progs = {} if error else {"ubc-tv": [Programme(
        "ubc-tv", title,
        now + timedelta(hours=hours[0]),
        now + timedelta(hours=hours[1]))]}
    return EpgData(source=source, programmes=progs, error=error)


def _mgr(sources):
    return EpgManager(lambda: {"enabled": True, "refresh_minutes": 30},
                      lambda: {}, sources=sources)


def test_epg_priority_ubc_ok():
    mgr = _mgr([_StubSource("ubc", _epg_data("ubc", "뉴스")),
                _StubSource("xmltv", _epg_data("xmltv", "다른"))])
    mgr.refresh(force=True)
    now, source, title = mgr.program_now(1)
    assert now is True
    assert source == "ubc"
    assert title == "뉴스"


def test_epg_priority_ubc_fails_falls_back_to_xmltv():
    mgr = _mgr([_StubSource("ubc", _epg_data("ubc", "", error="홈페이지 구조 변경")),
                _StubSource("xmltv", _epg_data("xmltv", "드라마"))])
    mgr.refresh(force=True)
    now, source, title = mgr.program_now(1)
    assert now is True
    assert source == "xmltv"
    assert title == "드라마"


def test_epg_priority_all_fail_returns_none():
    mgr = _mgr([_StubSource("ubc", _epg_data("ubc", "", error="실패")),
                _StubSource("xmltv", _epg_data("xmltv", "", error="파일 없음"))])
    mgr.refresh(force=True)
    now, source, title = mgr.program_now(1)
    assert now is None
    assert source == "none"
    assert title == ""


def test_epg_program_now_outside_program_time():
    mgr = _mgr([_StubSource("ubc", _epg_data("ubc", "뉴스", hours=(2, 3)))])
    mgr.refresh(force=True)
    now, source, _ = mgr.program_now(1)
    assert now is False
    assert source == "ubc"


def test_epg_status_reports_sources_and_log():
    mgr = _mgr([_StubSource("ubc", _epg_data("ubc", "", error="실패"))])
    mgr.refresh(force=True)
    st = mgr.status()
    ubc = [x for x in st["sources"] if x["source"] == "ubc"][0]
    assert ubc["error"] == "실패"
    assert len(st["log"]) == 1


# ---------------------------------------------------------------- API
def test_api_logo_view_and_save(client):
    r = client.get("/api/channels/1/logo")
    assert r.status_code == 200
    assert r.json()["logo"]["sec"] == 10.0
    r = client.post("/api/channels/1/logo", json={"sec": 30, "schedule": {"mode": "windows",
              "windows": [{"start": "06:00", "end": "24:00"}]}})
    assert r.status_code == 200
    assert r.json()["logo"]["sec"] == 30
    assert r.json()["logo"]["schedule"]["mode"] == "windows"
    r = client.post("/api/channels/1/logo", json={"sec": 0})
    assert r.status_code == 400


def test_api_logo_reference_upload_and_delete(client):
    img = _logo_pattern()
    ok, buf = cv2.imencode(".png", img)
    assert ok
    r = client.post("/api/channels/1/logo/reference",
               files={"file": ("logo.png", io.BytesIO(buf.tobytes()), "image/png")})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert r.json()["width"] == 60
    assert r.json()["reference_url"] == "/media/logos/ch1.png"
    r = client.get("/media/logos/ch1.png")
    assert r.status_code == 200
    r = client.delete("/api/channels/1/logo/reference")
    assert r.status_code == 200
    assert r.json()["removed"] is True


def test_api_logo_reference_upload_bad_image(client):
    r = client.post("/api/channels/1/logo/reference",
               files={"file": ("x.txt", io.BytesIO(b"not an image"), "text/plain")})
    assert r.status_code == 400


def test_api_logo_reference_capture(client):
    # 기본 채널은 테스트 영상이 돌아 화면이 있다 — 지금 화면 전체를 참조 로고로 등록
    r = client.post("/api/channels/1/logo/reference/capture", json={})
    assert r.status_code == 200, r.text
    assert r.json()["reference_url"] == "/media/logos/ch1.png"
    assert client.get("/media/logos/ch1.png").status_code == 200
    # 화면 밖 자리는 자를 수 없다
    r = client.post("/api/channels/1/logo/reference/capture",
                    json={"region": [2.0, 2.0, 0.5, 0.5]})
    assert r.status_code == 400


def test_api_program_mode(client):
    assert client.get("/api/logo/program").json()["program_mode"] is False
    r = client.post("/api/logo/program", json={"on": True})
    assert r.status_code == 200
    assert r.json()["program_mode"] is True
    assert client.get("/api/logo/program").json()["program_mode"] is True


def test_api_epg_status_and_refresh(client):
    r = client.get("/api/epg/status")
    assert r.status_code == 200
    names = [s["source"] for s in r.json()["sources"]]
    assert names == ["playout", "ubc", "xmltv"]   # 우선순위 순서
    # 실제 UBC 홈페이지에 닿지 않게 — 연결이 바로 거부되는 주소로 바꿔 둔다
    client.post("/api/settings", json={"epg": {"ubc_url": "http://127.0.0.1:9/onair/tv"}})
    r = client.post("/api/epg/refresh")
    assert r.status_code == 200
    assert r.json()["ubc"]["error"]   # 가져오기 실패가 상태에 남는다
    r = client.get("/api/epg/program/1")
    assert r.status_code == 200
    assert r.json()["program_now"] is None   # 소스 미설정 → 모름(시간대로 폴백)


def test_api_settings_includes_epg(client):
    j = client.get("/api/settings").json()
    assert j["epg"]["ubc_url"] == UBC_SCHEDULE_URL_DEFAULT
    assert j["epg"]["refresh_minutes"] == 30
    assert j["logo_program_mode"] is False
    assert "epg_status" in j
    r = client.post("/api/settings", json={"epg": {"refresh_minutes": 60}})
    assert r.status_code == 200
    assert r.json()["epg"]["refresh_minutes"] == 60
    r = client.post("/api/settings", json={"epg": {"refresh_minutes": 1}})
    assert r.status_code == 400


def test_api_state_includes_logo_mode(client):
    j = client.get("/api/state").json()
    assert j["logo_program_mode"] is False
    assert "epg" in j
    ch1 = [x for x in j["channels"] if x["ch"] == 1][0]
    assert ch1["logo_mode"] == "off"
    assert ch1["logo"]["sec"] == 10.0


# ---------------------------------------------------------------- QR 코드 — 텔레그램 봇 · 사내망 접속
def _decode_qr_png(data: bytes) -> str:
    arr = np.frombuffer(data, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    assert img is not None
    text, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
    return text


def test_config_telegram_bot_url_default(store):
    cfg = Config()
    assert cfg.telegram_bot_url() == "https://t.me/UBC_master_bot"
    assert cfg.settings["telegram"]["bot_url"] == "https://t.me/UBC_master_bot"
    assert cfg.web_settings()["internal_url"] == ""   # 비어 있음 = 자동 생성


def test_config_set_telegram_bot_url_validation(store):
    cfg = Config()
    out = cfg.set_telegram({"bot_url": "https://t.me/Other_bot"})
    assert out["bot_url"] == "https://t.me/Other_bot"
    for bad in ("notaurl", "ftp://t.me/x", "https://t.me/ a", "http://"):
        with pytest.raises(ValueError):
            cfg.set_telegram({"bot_url": bad})
    # 빈 값이면 기본 봇 주소로 돌아간다
    assert cfg.set_telegram({"bot_url": ""})["bot_url"] == "https://t.me/UBC_master_bot"


def test_config_set_web_settings_validation(store):
    cfg = Config()
    out = cfg.set_web_settings({"internal_url": "http://192.168.10.20:8080"})
    assert out["internal_url"] == "http://192.168.10.20:8080"
    assert cfg.set_web_settings({"internal_url": ""})["internal_url"] == ""
    for bad in ({"internal_url": "notaurl"}, {"internal_url": "ftp://192.168.1.1"},
                {"port": 0}, {"port": 70000}, {"unknown_key": 1}):
        with pytest.raises(ValueError):
            cfg.set_web_settings(bad)


def test_engine_web_url_manual_override(store):
    cfg = Config()
    from sdi_monitor.engine import MonitorEngine

    eng = MonitorEngine(cfg)
    auto = eng.web_url()
    assert auto.startswith("http://") and ":8080" in auto   # 사내 IP 자동 생성
    assert eng.web_url_auto() is True
    cfg.set_web_settings({"internal_url": "http://192.168.10.20:8080"})
    assert eng.web_url() == "http://192.168.10.20:8080"
    assert eng.web_url_auto() is False


def test_api_telegram_qr_decodes_to_bot_url(client):
    r = client.get("/api/telegram/qr")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert _decode_qr_png(r.content) == "https://t.me/UBC_master_bot"


def test_api_telegram_bot(client):
    j = client.get("/api/telegram/bot").json()
    assert j["bot_url"] == "https://t.me/UBC_master_bot"
    assert j["qr_png"] == "/api/telegram/qr"


def test_api_qr_auto_then_manual(client):
    j = client.get("/api/qr").json()
    assert j["auto"] is True
    assert j["url"].startswith("http://") and j["url"].endswith(":8080")
    r = client.post("/api/settings", json={"web": {"internal_url": "http://192.168.10.20:8080"}})
    assert r.status_code == 200
    j = client.get("/api/qr").json()
    assert j["auto"] is False
    assert j["url"] == "http://192.168.10.20:8080"
    # 사내 QR도 새 주소를 가리킨다
    assert _decode_qr_png(client.get("/qr.png").content) == "http://192.168.10.20:8080"
    # 비우면 다시 자동 생성
    client.post("/api/settings", json={"web": {"internal_url": ""}})
    assert client.get("/api/qr").json()["auto"] is True


def test_api_settings_web_validation(client):
    r = client.post("/api/settings", json={"web": {"internal_url": "notaurl"}})
    assert r.status_code == 400
    r = client.post("/api/settings", json={"telegram": {"bot_url": "notaurl"}})
    assert r.status_code == 400
    r = client.post("/api/settings", json={"telegram": {"bot_url": "https://t.me/Other_bot"}})
    assert r.status_code == 200
    assert _decode_qr_png(client.get("/api/telegram/qr").content) == "https://t.me/Other_bot"


def test_settings_ui_has_both_qr_codes():
    js = (cfgmod.BASE_DIR / "static" / "app.js").read_text(encoding="utf-8")
    assert "/api/telegram/qr" in js
    assert "tg-bot-url" in js
    assert "web-internal-url" in js
    assert "qr-pair" in js
    css = (cfgmod.BASE_DIR / "static" / "style.css").read_text(encoding="utf-8")
    assert ".qr-pair" in css
