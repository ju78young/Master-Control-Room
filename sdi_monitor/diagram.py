"""입출력 계통도 배치 — 노드 위치·크기와 화살표 연결을 `runtime/diagram.json`에 저장한다.

화면([계통도 편집])에서 옮긴 네모칸의 좌표(x·y)와 크기(w·h), 직접 이은 화살표(주 main /
예비 spare)를 그대로 보관해 앱을 다시 열거나 사내망 휴대폰·태블릿에서 열어도 같은 도면이
나오게 한다. 좌표·크기는 캔버스에 대한 **비율(0~1)** 로 저장하므로 창 크기·해상도가 달라도
같은 배치가 유지된다.

저장 파일이 없으면 `default_layout()`의 기본 2열 계통도(8채널)를 돌려준다. 보조 소스
(CH9~CH16)는 기본 배치에서 아래 입력 띠의 빈 칸에 놓이고, 편집 모드에서 어느 채널로든
화살표를 이을 수 있다.

장애 원인 판정은 `edges_for_judge()`로 저장된 연결을 읽어 상류·하류를 다시 계산한다
(verdict.judge(..., edges=...)). 기본 연결 그대로면 이전 판정(STAGES)을 그대로 쓴다.
"""
from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path

from .config import STORAGE, load_json, save_json

BASE_COUNT = 8
DIAGRAM_VERSION = 1

# 크기 제한(캔버스 대비 비율). 화면은 픽셀 기준 최소 크기(약 92×80px)도 함께 지킨다.
MIN_W, MIN_H = 0.06, 0.08
MAX_W, MAX_H = 0.60, 0.96
GRID = 0.005                      # 0.5% 격자 스냅

# 기본 화살표 — v1.0.5까지 화면에 그리던 신호 흐름과 같다.
DEFAULT_EDGES: list[dict] = [
    {"a": 1, "b": 2, "kind": "main", "label": "MAIN"},
    {"a": 2, "b": 3, "kind": "spare", "label": "예비"},
    {"a": 2, "b": 4, "kind": "main", "label": ""},
    {"a": 3, "b": 5, "kind": "spare", "label": ""},
    {"a": 4, "b": 6, "kind": "main", "label": ""},
    {"a": 5, "b": 7, "kind": "spare", "label": ""},
    {"a": 6, "b": 8, "kind": "main", "label": ""},
    {"a": 7, "b": 8, "kind": "main", "label": ""},
]

# 기본 배치 — 왼쪽부터 세로 4열 + 마지막 출력 열.
COL_X = (0.000, 0.200, 0.400, 0.600, 0.820)
COL_W = (0.175, 0.175, 0.175, 0.198, 0.180)
_PLACE = {1: (0, 0), 2: (1, 0), 3: (1, 1), 4: (2, 0), 5: (2, 1), 6: (3, 0), 7: (3, 1)}
ROWS_PLAIN = ((0.040, 0.380), (0.580, 0.380))          # 보조 소스 없음
ROWS_EXTRA = ((0.000, 0.330), (0.375, 0.330))          # 보조 소스 있음 — 아래에 입력 띠
BAND_Y = 0.720                                 # 보조 소스 입력 띠 시작 높이
BAND_H1 = 0.260                                # 한 줄(보조 1~5개)일 때 칸 높이
BAND_H2 = 0.125                                # 두 줄(6~8개)일 때 칸 높이
BAND_GAP = 0.015
BAND_COLS = (0.000, 0.192, 0.384, 0.576, 0.768)


def path() -> Path:
    """지금 저장 폴더의 계통도 파일 — 폴더를 바꾸면 그 폴더를 따른다."""
    return STORAGE.runtime / "diagram.json"


def limits() -> dict:
    return {"min": {"w": MIN_W, "h": MIN_H}, "max": {"w": MAX_W, "h": MAX_H}, "grid": GRID}


def _rect(x: float, y: float, w: float, h: float) -> dict:
    return {"x": round(x, 5), "y": round(y, 5), "w": round(w, 5), "h": round(h, 5)}


def default_nodes(chs: list[int]) -> dict[str, dict]:
    """기본 배치 — 8채널은 2열 흐름, 보조 소스는 아래 입력 띠의 빈 칸."""
    extras = [ch for ch in chs if ch > BASE_COUNT]
    rows = ROWS_EXTRA if extras else ROWS_PLAIN
    nodes: dict[str, dict] = {}
    for ch, (col, row) in _PLACE.items():
        if ch in chs:
            nodes[str(ch)] = _rect(COL_X[col], rows[row][0], COL_W[col], rows[row][1])
    if 8 in chs:
        nodes["8"] = _rect(COL_X[4], rows[0][0], COL_W[4], rows[1][0] + rows[1][1] - rows[0][0])
    # 입력 띠 — 보조 소스가 한 줄(5개)이면 칸을 크게, 넘으면 두 줄로 나눈다.
    band_h = BAND_H1 if len(extras) <= len(BAND_COLS) else BAND_H2
    for i, ch in enumerate(extras):
        sub, col = divmod(i, len(BAND_COLS))
        y = BAND_Y + sub * (band_h + BAND_GAP)
        nodes[str(ch)] = _rect(BAND_COLS[col], y, COL_W[0], band_h)
    return nodes


def default_edges(chs: list[int]) -> list[dict]:
    have = set(chs)
    return [dict(e) for e in DEFAULT_EDGES if e["a"] in have and e["b"] in have]


# 계통도 템플릿(v1.1.5) — 초보자도 바로 쓸 수 있는 배치 3종.
#   flow-2col: 기본 2열 흐름(지금 기본 배치와 같음)
#   flow-row: 채널 순서대로 가로 2줄 일렬 — 흐름이 한눈에 보인다
#   flow-spare: 주 계열은 위, 예비·보조는 아래로 분리
DIAGRAM_TEMPLATES = {
    "flow-2col": {"label": "기본 2열 흐름", "desc": "주조정실 표준 — 왼쪽에서 오른쪽으로"},
    "flow-row": {"label": "가로 일렬", "desc": "CH1부터 순서대로 가로로 — 처음 그릴 때"},
    "flow-spare": {"label": "주/예비 분리", "desc": "주 계열은 위, 예비·보조는 아래"},
}
DIAGRAM_TEMPLATE_ORDER = ["flow-2col", "flow-row", "flow-spare"]


def template_meta() -> list[dict]:
    return [{"key": k, "label": DIAGRAM_TEMPLATES[k]["label"],
             "desc": DIAGRAM_TEMPLATES[k]["desc"]} for k in DIAGRAM_TEMPLATE_ORDER]


def auto_edges(chs: list[int]) -> list[dict]:
    """화살표 자동 연결 — 채널 번호 순서대로 주(Main) 화살표로 잇는다."""
    seq = sorted(chs)
    return [{"a": a, "b": b, "kind": "main", "label": ""} for a, b in zip(seq, seq[1:])]


def template_layout(name: str, chs: list[int]) -> dict:
    """템플릿 한 벌(노드 배치 + 화살표) — 모르는 이름이면 기본 2열."""
    key = str(name or "").strip()
    if key == "flow-row":
        nodes: dict[str, dict] = {}
        for i, ch in enumerate(sorted(chs)):
            col, row = i % 4, i // 4
            nodes[str(ch)] = _rect(col * 0.25, row * 0.5, 0.24, 0.46)
        return {"nodes": nodes, "edges": auto_edges(chs)}
    if key == "flow-spare":
        main = [c for c in sorted(chs) if c in (1, 2, 4, 6, 8)]
        spare = [c for c in sorted(chs) if c not in main]
        nodes = {}
        for i, ch in enumerate(main):
            nodes[str(ch)] = _rect(i * 0.20, 0.04, 0.19, 0.40)
        for i, ch in enumerate(spare):
            nodes[str(ch)] = _rect(i * 0.20, 0.56, 0.19, 0.40)
        edges = auto_edges(main)
        edges += [{"a": a, "b": b, "kind": "spare", "label": ""} for a, b in zip(spare, spare[1:])]
        if main and spare:
            edges.append({"a": spare[-1], "b": main[-1], "kind": "main", "label": ""})
        return {"nodes": nodes, "edges": edges}
    return {"nodes": default_nodes(chs), "edges": default_edges(chs)}


def default(chs: list[int]) -> dict:
    return {"nodes": default_nodes(chs), "edges": default_edges(chs),
            "custom": False, "updated_at": "", "version": DIAGRAM_VERSION}


def _num(value, lo: float, hi: float, fallback: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return fallback
    if v != v:                      # NaN
        return fallback
    return max(lo, min(hi, v))


def _node(raw, base: dict) -> dict:
    """저장된 한 칸 — 범위를 벗어난 값은 잘라내고, 크기는 캔버스를 넘지 않게."""
    if not isinstance(raw, dict):
        return dict(base)
    x = _num(raw.get("x"), 0.0, 1.0, base["x"])
    y = _num(raw.get("y"), 0.0, 1.0, base["y"])
    w = _num(raw.get("w"), MIN_W, MAX_W, base["w"])
    h = _num(raw.get("h"), MIN_H, MAX_H, base["h"])
    # 크기를 먼저 정하고 좌표를 당긴다 — 가장자리로 밀려도 최소 크기를 잃지 않는다.
    x = min(x, 1.0 - w)
    y = min(y, 1.0 - h)
    return _rect(x, y, w, h)


def _norm_edges(raw, chs: list[int]) -> list[dict]:
    """화살표 정리 — 없는 채널·자기 자신·중복은 버리고, 종류는 주/예비만."""
    have = set(chs)
    out: list[dict] = []
    seen: set[tuple[int, int]] = set()
    if not isinstance(raw, list):
        return out
    for e in raw[:64]:
        if not isinstance(e, dict):
            continue
        try:
            a, b = int(e.get("a")), int(e.get("b"))
        except (TypeError, ValueError):
            continue
        if a == b or a not in have or b not in have or (a, b) in seen:
            continue
        kind = "spare" if str(e.get("kind")) == "spare" else "main"
        label = str(e.get("label") or "").strip()[:12]
        seen.add((a, b))
        out.append({"a": a, "b": b, "kind": kind, "label": label})
    return out


def normalize(nodes, edges, chs: list[int]) -> dict:
    """화면이 보낸 배치를 저장 가능한 모양으로 — 기본값 위에 덮어쓴다."""
    base = default_nodes(chs)
    clean: dict[str, dict] = {}
    src = nodes if isinstance(nodes, dict) else {}
    for ch in chs:
        key = str(ch)
        clean[key] = _node(src.get(key), base.get(key, _rect(0.0, 0.0, 0.2, 0.3)))
    clean_edges = _norm_edges(edges, chs)
    return {"nodes": clean, "edges": clean_edges}


def _read() -> dict | None:
    raw = load_json(path(), None)
    if not isinstance(raw, dict) or not isinstance(raw.get("nodes"), dict):
        return None
    return raw


def load(chs: list[int]) -> dict:
    """지금 화면에 쓸 계통도 — 저장값이 없거나 깨졌으면 기본 배치."""
    raw = _read()
    base = default(chs)
    if raw is None:
        return base
    data = normalize(raw.get("nodes"), raw.get("edges"), chs)
    # 화살표를 모두 지운 것도 저장된 상태다 — 키가 없을 때만 기본값으로 채운다.
    edges = data["edges"] if isinstance(raw.get("edges"), list) else base["edges"]
    # 저장값에 없던 채널(새 보조 소스)은 기본 칸을 채워 준다.
    fill = default_nodes(chs)
    for ch in chs:
        data["nodes"].setdefault(str(ch), fill[str(ch)])
    return {"nodes": data["nodes"], "edges": edges, "custom": True,
            "updated_at": str(raw.get("updated_at") or ""), "version": DIAGRAM_VERSION}


def save(nodes, edges, chs: list[int]) -> dict:
    if edges is None:                     # 화살표를 보내지 않았을 때만 기본 연결
        edges = default_edges(chs)
    data = normalize(nodes, edges, chs)
    payload = {"version": DIAGRAM_VERSION, "nodes": data["nodes"], "edges": data["edges"],
               "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    save_json(path(), payload)
    return load(chs)


def reset() -> None:
    """저장된 배치를 지워 기본 계통도로 되돌린다."""
    try:
        path().unlink()
    except FileNotFoundError:
        pass


_SIG = {"key": None, "edges": None}


def edges_for_judge(chs: list[int] | None = None) -> list[dict] | None:
    """장애 판정에 쓸 사용자 화살표 — 저장값이 없거나 기본 연결 그대로면 None.

    None이면 verdict.judge가 기존 STAGES(계획서 계통 순서)를 그대로 쓴다.
    """
    p = path()
    try:
        st = p.stat()
    except OSError:
        _SIG["key"] = _SIG["edges"] = None
        return None
    key = (str(p), st.st_mtime_ns, st.st_size)
    if _SIG["key"] != key:
        raw = load_json(p, {})
        _SIG["key"] = key
        _SIG["edges"] = raw.get("edges") if isinstance(raw, dict) else None
    raw_edges = _SIG["edges"]
    if not isinstance(raw_edges, list):
        return None
    have = list(chs) if chs is not None else list(range(1, BASE_COUNT + 1))
    edges = _norm_edges(raw_edges, have)
    if not edges:
        return None
    # 기본 화살표(주/예비 종류까지) 그대로면 판정도 이전 방식을 쓴다.
    got = {(e["a"], e["b"]): e["kind"] for e in edges}
    base = {(e["a"], e["b"]): e["kind"] for e in DEFAULT_EDGES
            if e["a"] in have and e["b"] in have}
    if got == base:
        return None
    return copy.deepcopy(edges)
