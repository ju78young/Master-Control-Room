"""v1.0.6 시험 — 계통도 편집 모드(노드 이동·크기 조절·화살표 연결), 저장/복원, 판정 연동.

  · 기본 배치 — 8채널 2열 흐름, 보조 소스는 아래 입력 띠, 서로 겹치지 않고 캔버스 안
  · 검증 — 범위를 벗어난 좌표·크기는 잘라내고, 자기 자신·중복·없는 채널 화살표는 버린다
  · API — GET/PUT/DELETE, 재실행(새 앱)에서도 같은 배치, 원격 읽기 전용 403
  · 저장 폴더를 바꾸면 diagram.json도 따라가고 같은 배치가 유지된다
  · 저장된 화살표가 있으면 장애 원인 판정이 그 상류를 따르고, 기본 화살표면 이전 판정 그대로
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import diagram, verdict
from sdi_monitor.config import BASE_DIR, SAMPLES_DIR, STORAGE, VERSION, Config, set_data_dir
from sdi_monitor.engine import MonitorEngine
from sdi_monitor.server import create_app

ALL8 = list(range(1, 9))
ALL16 = list(range(1, 17))


# ---------------------------------------------------------------- 도우미
@pytest.fixture
def store(tmp_path, monkeypatch):
    """데이터 폴더를 시험용 임시 폴더로 — 실제 runtime/을 건드리지 않는다."""
    monkeypatch.setenv("SDI_MONITOR_HOME", str(tmp_path / "home"))
    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    yield tmp_path / "data"
    STORAGE.set_root(old)


def _client(host: str | None = None):
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    kw = {"client": (host, 50000)} if host else {}
    return TestClient(create_app(cfg), **kw)


def _overlap(a: dict, b: dict) -> bool:
    return (a["x"] < b["x"] + b["w"] - 1e-6 and b["x"] < a["x"] + a["w"] - 1e-6
            and a["y"] < b["y"] + b["h"] - 1e-6 and b["y"] < a["y"] + a["h"] - 1e-6)


def _inside(n: dict) -> bool:
    return (n["x"] >= -1e-6 and n["y"] >= -1e-6 and n["w"] > 0 and n["h"] > 0
            and n["x"] + n["w"] <= 1.0001 and n["y"] + n["h"] <= 1.0001)


# ---------------------------------------------------------------- 0) 버전·문서·화면
def test_version_is_current():
    """버전은 한 곳(config.py)만 고치면 설치·정보 파일·릴리즈 노트가 따라온다."""
    assert VERSION.count(".") == 2
    assert f'VERSION = "{VERSION}"' in (BASE_DIR / "sdi_monitor" / "config.py").read_text(encoding="utf-8")
    assert f'"{VERSION}"' in (BASE_DIR / "packaging" / "windows" / "SDI_Monitor.iss").read_text(encoding="utf-8-sig")
    info = (BASE_DIR / "packaging" / "windows" / "version_info.txt").read_text(encoding="utf-8-sig")
    major, minor, patch = (int(x) for x in VERSION.split("."))
    assert f"filevers=({major}, {minor}, {patch}, 0)" in info
    assert f"'FileVersion', '{VERSION}'" in info
    assert (BASE_DIR / f"RELEASE_NOTES_v{VERSION}.md").exists()


def test_release_notes_cover_edit_size_and_save():
    text = (BASE_DIR / "RELEASE_NOTES_v1.0.6.md").read_text(encoding="utf-8")
    for needle in ("계통도 편집", "크기", "손잡이", "diagram.json", "화살표", "기본값 복원",
                   "새로고침", "보조 소스", "상류"):
        assert needle in text, needle


def test_readme_lists_v106_assets():
    text = (BASE_DIR / "README.md").read_text(encoding="utf-8")
    for name in (f"SDI_Monitor-Setup-v{VERSION}.exe",
                 f"SDI_Monitor-v{VERSION}-windows-portable.zip",
                 f"SDI_Monitor-v{VERSION}-macos-arm64.dmg"):
        assert name in text, name


def test_screen_has_edit_controls_and_js_api_calls():
    html = (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")
    for needle in ('id="btn-edit-diagram"', 'id="btn-diagram-reset"', 'id="dg-canvas"',
                   'id="dgb-link"', 'id="dgb-flip"', 'id="dgb-del"', 'id="dgb-cancel"',
                   'id="dg-msg"', 'id="dg-hint"'):
        assert needle in html, needle
    js = (BASE_DIR / "static" / "app.js").read_text(encoding="utf-8")
    for needle in ("/api/diagram", "loadDiagram", "saveDiagram", "resetDiagram",
                   "node-resize", "orthoPath", "dgDown", "dgMove", "dgUp",
                   "setDiagramEditing", "selectNode", "addEdge", "deleteEdge", "flipEdge",
                   "dgConnect"):
        assert needle in js, needle


# ---------------------------------------------------------------- 1) 기본 배치
def test_default_layout_is_two_row_flow():
    nodes = diagram.default_nodes(ALL8)
    assert set(nodes) == {str(ch) for ch in ALL8}
    for n in nodes.values():
        assert _inside(n)
    keys = sorted(nodes, key=int)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            assert not _overlap(nodes[a], nodes[b]), (a, b)
    # CH1 왼쪽 위 → CH8 오른쪽, 두 줄 흐름
    assert nodes["1"]["x"] == pytest.approx(0.0)
    assert nodes["1"]["y"] < nodes["3"]["y"]
    assert nodes["2"]["y"] == pytest.approx(nodes["1"]["y"])
    assert nodes["8"]["x"] > nodes["7"]["x"]
    assert nodes["8"]["h"] > nodes["1"]["h"] * 1.5          # 출력은 두 줄을 아우른다


def test_default_edges_match_verdict_pairs():
    pairs = tuple((e["a"], e["b"]) for e in diagram.DEFAULT_EDGES)
    assert pairs == verdict.DEFAULT_PAIRS
    kinds = {e["b"]: e["kind"] for e in diagram.DEFAULT_EDGES if e["kind"] == "spare"}
    assert kinds.get(3) == "spare" and kinds.get(5) == "spare"
    assert len(diagram.default_edges(ALL8)) == 8
    # 채널이 빠지면 그 채널을 쓰는 화살표도 빠진다
    assert all(e["b"] != 8 for e in diagram.default_edges([1, 2, 3, 4, 5, 6, 7]))


def test_default_layout_places_extras_in_input_band():
    nodes = diagram.default_nodes(ALL16)
    assert len(nodes) == 16
    for n in nodes.values():
        assert _inside(n)
    keys = sorted(nodes, key=int)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            assert not _overlap(nodes[a], nodes[b]), (a, b)
    # 보조 소스는 주 계통(위) 아래 입력 띠에 모인다
    base_bottom = max(nodes[str(ch)]["y"] + nodes[str(ch)]["h"] for ch in ALL8)
    for ch in range(9, 17):
        assert nodes[str(ch)]["y"] >= 0.70
        assert nodes[str(ch)]["y"] >= base_bottom - 1e-6


# ---------------------------------------------------------------- 2) 검증
def test_layout_validation_clamps_and_cleans_edges():
    data = diagram.normalize(
        {"1": {"x": -3, "y": 5, "w": 9, "h": 0.001},
         "2": {"x": 0.9, "y": 0.9, "w": 0.5, "h": 0.5}},
        [{"a": 1, "b": 1}, {"a": 1, "b": 2}, {"a": 1, "b": 2},
         {"a": 1, "b": 99}, {"a": 2, "b": 3, "kind": "weird"},
         {"a": 3, "b": 99}],
        [1, 2, 3])
    n1 = data["nodes"]["1"]
    assert n1["x"] == 0.0 and n1["y"] <= 1.0 - n1["h"]
    assert n1["w"] <= diagram.MAX_W + 1e-6 and n1["h"] >= diagram.MIN_H - 1e-6
    n2 = data["nodes"]["2"]
    assert n2["x"] + n2["w"] <= 1.0001 and n2["y"] + n2["h"] <= 1.0001
    assert [(e["a"], e["b"]) for e in data["edges"]] == [(1, 2), (2, 3)]
    assert data["edges"][1]["kind"] == "main"          # 알 수 없는 종류는 주로
    assert all(_inside(n) for n in data["nodes"].values())


def test_limits_are_sane():
    lim = diagram.limits()
    assert 0 < lim["min"]["w"] < lim["max"]["w"] <= 1
    assert 0 < lim["min"]["h"] < lim["max"]["h"] <= 1
    assert lim["grid"] == pytest.approx(0.005)


# ---------------------------------------------------------------- 3) API 저장·복원
def test_api_default_save_and_reset(store):
    with _client() as c:
        j = c.get("/api/diagram").json()
        assert j["ok"] is True
        d = j["diagram"]
        assert d["custom"] is False and len(d["nodes"]) == 8 and len(d["edges"]) == 8

        d["nodes"]["1"] = {"x": 0.31, "y": 0.12, "w": 0.21, "h": 0.44}
        d["nodes"]["9"] = {"x": 0.0, "y": 0.72, "w": 0.17, "h": 0.14}
        d["edges"].append({"a": 1, "b": 8, "kind": "spare", "label": ""})
        r = c.put("/api/diagram", json={"nodes": d["nodes"], "edges": d["edges"]})
        assert r.status_code == 200, r.text
        saved = r.json()["diagram"]
        assert saved["custom"] is True
        assert saved["nodes"]["1"] == pytest.approx({"x": 0.31, "y": 0.12, "w": 0.21, "h": 0.44})
        assert any(e["a"] == 1 and e["b"] == 8 and e["kind"] == "spare" for e in saved["edges"])
        assert saved["updated_at"]
        path = STORAGE.runtime / "diagram.json"
        assert path.exists()
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        assert on_disk["nodes"]["1"]["w"] == pytest.approx(0.21)
        assert on_disk["version"] == 1
        # 없는 채널(9)은 저장 대상에서 빠진다
        assert "9" not in on_disk["nodes"]

        # 앱을 다시 열어도(새 앱 객체) 같은 배치
    with _client() as c2:
        d2 = c2.get("/api/diagram").json()["diagram"]
        assert d2["custom"] is True
        assert d2["nodes"]["1"]["w"] == pytest.approx(0.21)
        assert len(d2["edges"]) == 9

        r = c2.delete("/api/diagram")
        assert r.status_code == 200
        back = r.json()["diagram"]
        assert back["custom"] is False
        assert back["nodes"]["1"]["w"] == pytest.approx(diagram.default_nodes(ALL8)["1"]["w"])
        assert len(back["edges"]) == 8
        assert not (STORAGE.runtime / "diagram.json").exists()


def test_api_empty_edges_is_kept(store):
    with _client() as c:
        d = c.get("/api/diagram").json()["diagram"]
        r = c.put("/api/diagram", json={"nodes": d["nodes"], "edges": []})
        assert r.status_code == 200
        assert r.json()["diagram"]["edges"] == []
        assert c.get("/api/diagram").json()["diagram"]["edges"] == []
        # 저장값이 아니라 '화살표를 보내지 않은' 요청만 기본 화살표로 채운다
        r = c.put("/api/diagram", json={"nodes": d["nodes"]})
        assert len(r.json()["diagram"]["edges"]) == 8


def test_api_rejects_bad_shapes_and_remote_saves(store):
    with _client() as c:
        assert c.put("/api/diagram", json={"nodes": []}).status_code == 400
        assert c.put("/api/diagram", json={"edges": "x"}).status_code == 400
    with _client(host="10.1.2.3") as remote:
        assert remote.get("/api/diagram").status_code == 200
        r = remote.put("/api/diagram", json={"nodes": {}, "edges": []})
        assert r.status_code == 403
        assert remote.delete("/api/diagram").status_code == 403


def test_extra_source_gets_and_loses_diagram_slot(store):
    with _client() as c:
        r = c.post("/api/channels/extras",
                   json={"kind": "file", "title": "현장 카메라",
                         "path": str(SAMPLES_DIR / "ch1.mp4")})
        assert r.status_code == 200, r.text
        d = c.get("/api/diagram").json()["diagram"]
        assert "9" in d["nodes"]
        n9 = d["nodes"]["9"]
        assert n9["y"] >= 0.70
        assert all(not _overlap(n9, d["nodes"][str(ch)]) for ch in ALL8)
        assert c.delete("/api/channels/9").status_code == 200
        d = c.get("/api/diagram").json()["diagram"]
        assert "9" not in d["nodes"]


def test_storage_move_copies_diagram(store, tmp_path):
    with _client() as c:
        d = c.get("/api/diagram").json()["diagram"]
        d["nodes"]["2"] = {"x": 0.22, "y": 0.02, "w": 0.18, "h": 0.30}
        assert c.put("/api/diagram", json={"nodes": d["nodes"], "edges": d["edges"]}).status_code == 200
        target = tmp_path / "새저장소"
        r = c.post("/api/storage", json={"path": str(target)})
        assert r.status_code == 200, r.text
        assert "diagram.json" in r.json()["copied"]
        moved = json.loads((target / "diagram.json").read_text(encoding="utf-8"))
        assert moved["nodes"]["2"]["w"] == pytest.approx(0.18)
        d2 = c.get("/api/diagram").json()["diagram"]
        assert d2["nodes"]["2"]["x"] == pytest.approx(0.22)


# ---------------------------------------------------------------- 4) 판정 연동
def test_graph_judgement_prefers_custom_upstream(store):
    states = {ch: "ok" for ch in range(1, 10)}
    states[6] = "fault"
    states[9] = "fault"
    base = verdict.judge(6, "무신호", states)
    assert "라우드니스" in base.cause              # 기본 계통: CH2~CH5 정상이면 CH6이 원인

    edges = diagram.default_edges(list(range(1, 10)))
    edges.append({"a": 9, "b": 6, "kind": "main", "label": ""})
    diagram.save(diagram.default_nodes(list(range(1, 10))), edges, list(range(1, 10)))
    got = diagram.edges_for_judge(list(range(1, 10)))
    assert got and any(e["a"] == 9 and e["b"] == 6 for e in got)
    v = verdict.judge(6, "무신호", states, edges=got)
    assert "CH9" in v.cause and "보조 소스" in v.note
    assert "라우드니스" not in v.cause
    assert "계통" in v.rule


def test_default_edges_give_previous_judgement(store):
    # 기본 화살표를 저장해도 판정은 이전(STAGES) 방식을 그대로 쓴다
    diagram.save(diagram.default_nodes(ALL8), diagram.default_edges(ALL8), ALL8)
    assert diagram.edges_for_judge(ALL8) is None
    states = {ch: "ok" for ch in ALL8}
    states[8] = "fault"
    states[1] = "fault"
    a = verdict.judge(8, "무신호", states).as_dict()
    b = verdict.judge(8, "무신호", states, edges=None).as_dict()
    assert a == b and "SBS NET" in a["cause"]


def test_engine_judge_reads_saved_diagram(store):
    edges = diagram.default_edges(list(range(1, 10)))
    edges.append({"a": 9, "b": 6, "kind": "main", "label": ""})
    diagram.save(diagram.default_nodes(list(range(1, 10))), edges, list(range(1, 10)))
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    cfg.add_extra("file", "보조 입력", str(SAMPLES_DIR / "ch1.mp4"))     # CH9
    engine = MonitorEngine(cfg)
    states = {ch: "ok" for ch in range(1, 10)}
    states[6] = "fault"
    states[9] = "fault"
    v = engine._judge(6, "무신호", states)
    assert "CH9" in v.cause


def test_graph_judgement_handles_cycles_and_unknown_channels():
    states = {1: "fault", 2: "fault", 3: "ok"}
    edges = [{"a": 1, "b": 2}, {"a": 2, "b": 1}]
    v = verdict.judge(1, "무신호", states, edges=edges)
    assert v.cause and "이상" not in v.cause
    # 자기 자신·없는 채널 화살표는 무시
    v2 = verdict.judge(1, "무신호", {1: "fault"}, edges=[{"a": 1, "b": 1}, {"a": 1, "b": 42}])
    assert v2.rule and v2.cause


def test_edges_for_judge_cache_follows_file(store):
    chs = list(range(1, 10))
    assert diagram.edges_for_judge(chs) is None
    diagram.save(diagram.default_nodes(chs),
                 diagram.default_edges(chs) + [{"a": 9, "b": 1, "kind": "main", "label": ""}], chs)
    first = diagram.edges_for_judge(chs)
    assert first and len(first) == 9
    diagram.reset()
    assert diagram.edges_for_judge(chs) is None
