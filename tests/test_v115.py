"""v1.1.5 테스트 — 화면 표시(레이아웃·메뉴·알람 위치·듀얼 모니터),
계통도 템플릿·자동 연결, IP 입력 안내. 하드웨어 없이 검증 가능한 부분만 다룬다."""

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import config as cfgmod
from sdi_monitor.config import STORAGE, Config
from sdi_monitor.diagram import (
    DIAGRAM_TEMPLATES,
    auto_edges,
    template_layout,
    template_meta,
)
from sdi_monitor.server import create_app


@pytest.fixture()
def store(tmp_path):
    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    yield
    STORAGE.set_root(old)


def _client():
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    return TestClient(create_app(cfg))


# ---------------------------------------------------------------- 화면 표시 설정
def test_display_defaults(store):
    d = Config().display_settings()
    assert d == {
        "dual_monitor": False,
        "layout": "even-2x4",
        "pgm_channel": 1,
        "pvw_channel": 2,
        "menu": "top",
        "alarm_position": "right",
    }
    assert cfgmod.MAX_CHANNELS == 16  # 24~32채널 확장은 하지 않는다


def test_display_settings_partial_and_clamp(store):
    cfg = Config()
    cfg.settings["display"] = {"layout": "pgm-center", "pgm_channel": 99}
    d = cfg.display_settings()
    assert d["layout"] == "pgm-center"
    assert d["pgm_channel"] == 16  # 1~16으로 묶는다
    assert d["menu"] == "top"  # 나머지는 기본값
    cfg.settings["display"] = {"alarm_position": "bottom", "menu": "right"}
    d2 = cfg.display_settings()
    assert d2["alarm_position"] == "bottom"
    assert d2["menu"] == "right"


def test_set_display_settings_rejects_bad_values(store):
    cfg = Config()
    with pytest.raises(ValueError):
        cfg.set_display_settings({"layout": "even-9x9"})
    with pytest.raises(ValueError):
        cfg.set_display_settings({"menu": "left"})
    with pytest.raises(ValueError):
        cfg.set_display_settings({"alarm_position": "center"})
    with pytest.raises(ValueError):
        cfg.set_display_settings({"unknown_key": True})


def test_layout_meta_covers_all_templates():
    """v1.1.16 — 5종에서 15종으로 늘었다(균등 6 · 대형 강조 6 · PGM 3)."""
    metas = Config.layout_meta()
    assert [m["key"] for m in metas] == cfgmod.LAYOUT_ORDER
    assert len(metas) == 15
    pgm = [m for m in metas if m["group"] == "pgm"][0]
    assert pgm["key"] == "pgm-left"
    assert "PGM" in pgm["label"]


def test_api_settings_returns_display_and_templates(store):
    client = _client()
    j = client.get("/api/settings").json()
    assert j["display"]["layout"] == "even-2x4"
    assert len(j["layout_templates"]) == 15
    r = client.post("/api/settings", json={"display": {"layout": "pgm-left", "alarm_position": "top"}})
    assert r.status_code == 200
    assert r.json()["display"]["layout"] == "pgm-left"
    assert r.json()["display"]["alarm_position"] == "top"
    # 잘못된 값은 400이고, 기존 설정이 그대로 남는다
    r = client.post("/api/settings", json={"display": {"layout": "nope"}})
    assert r.status_code == 400
    assert client.get("/api/settings").json()["display"]["layout"] == "pgm-left"


def test_api_settings_display_merge_keeps_other_keys(store):
    client = _client()
    client.post("/api/settings", json={"display": {"menu": "right"}})
    j = client.get("/api/settings").json()
    assert j["display"]["menu"] == "right"
    assert j["display"]["layout"] == "even-2x4"


# ---------------------------------------------------------------- 계통도 템플릿·자동 연결
def test_diagram_templates_meta():
    metas = template_meta()
    assert [m["key"] for m in metas] == ["flow-2col", "flow-row", "flow-spare"]
    assert all(m["label"] for m in metas)


def test_template_layout_positions_are_valid():
    for name in DIAGRAM_TEMPLATES:
        lay = template_layout(name, [1, 2, 3, 4, 5, 6, 7, 8])
        assert len(lay["nodes"]) == 8
        for n in lay["nodes"].values():
            assert 0 <= n["x"] < 1 and 0 <= n["y"] < 1
            assert 0 < n["w"] <= 1 and 0 < n["h"] <= 1
            assert n["x"] + n["w"] <= 1.001 and n["y"] + n["h"] <= 1.001
    # 모르는 이름은 기본 2열로 물러난다
    lay = template_layout("nope", [1, 2])
    assert len(lay["nodes"]) == 2


def test_template_layout_more_than_8_channels():
    lay = template_layout("flow-2col", list(range(1, 17)))
    assert len(lay["nodes"]) == 16
    # 16채널도 화면 안에 들어간다
    for n in lay["nodes"].values():
        assert n["x"] + n["w"] <= 1.001 and n["y"] + n["h"] <= 1.001


def test_auto_edges_numeric_order():
    edges = auto_edges([1, 2, 3, 4])
    assert [(e["a"], e["b"]) for e in edges] == [(1, 2), (2, 3), (3, 4)]
    assert all(e["kind"] == "main" for e in edges)
    assert auto_edges([5]) == []
    assert auto_edges([]) == []


def test_api_diagram_template_and_auto_connect(store):
    client = _client()
    r = client.post("/api/diagram/template", json={"name": "flow-row"})
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True
    assert j["diagram"]["custom"] is True
    assert len(j["diagram"]["nodes"]) >= 8
    # 잘못된 템플릿 이름은 400
    assert client.post("/api/diagram/template", json={"name": "nope"}).status_code == 400
    assert client.post("/api/diagram/template", json={}).status_code == 400
    # 자동 연결 — 채널 순서대로 화살표
    r = client.post("/api/diagram/auto-connect")
    assert r.status_code == 200
    edges = r.json()["diagram"]["edges"]
    assert edges[0]["a"] == 1 and edges[0]["b"] == 2
    assert all(e["kind"] == "main" for e in edges)


def test_api_diagram_still_returns_templates(store):
    client = _client()
    j = client.get("/api/diagram").json()
    assert len(j["templates"]) == 3
    assert j["diagram"]["nodes"]


# ---------------------------------------------------------------- 듀얼 모니터·IP 입력
def test_dual_window_helpers():
    from sdi_monitor.desktop import diagram_window_url

    assert diagram_window_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080?view=diagram&dual=1"
    assert diagram_window_url("http://127.0.0.1:8080/") == "http://127.0.0.1:8080?view=diagram&dual=1"
    assert "view=diagram&dual=1" in diagram_window_url("http://127.0.0.1:8080/?view=diagram")


def test_ip_sources_still_supported():
    # NDI는 빼고, 기존 IP 입력(RTSP/SRT/HLS 등)으로 추가 채널을 받는다
    from sdi_monitor.sources import is_direct_stream

    assert is_direct_stream("rtsp://192.168.0.10:554/live")
    assert is_direct_stream("srt://192.168.0.10:9000")
    assert is_direct_stream("https://example.com/live.m3u8")
    assert not is_direct_stream("ndi://cam-1")


def test_version_is_1_1_6():
    assert cfgmod.VERSION == "1.1.18"


def test_config_default_settings_include_display():
    assert "display" in cfgmod.DEFAULT_SETTINGS
    assert cfgmod.DEFAULT_SETTINGS["display"]["layout"] == "even-2x4"
