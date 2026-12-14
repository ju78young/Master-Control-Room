"""멀티뷰어 레이아웃 템플릿 — 방송 주조정실 멀티뷰어 프리셋 (v1.1.16).

v1.1.5까지는 `2×4`·`4×4`·PGM 3종, 다섯 가지뿐이었다. 주조정실 멀티뷰어처럼
"큰 화면 하나 + 작은 것 여럿" 구성이 필요하다는 요청으로 15종으로 늘렸다.

  균등 분할  2×2(4) · 3×2(6) · 4×2(8·기본) · 3×3(9) · 4×3(12) · 4×4(16)
  대형 강조  듀얼(2) · 1+3 · 1+4 · 1+5 · 1+7 · 2+8
  PGM        PGM 대형 좌측 · PGM 대형 중앙 · PGM + Preview 대형

좌표계
  타일 하나 = `[c1, r1, c2, r2]` — 1부터 세는 격자 칸의 **포함** 범위다.
  화면은 이 사각형을 CSS grid의 `grid-column: c1 / c2`, `grid-row: r1 / r2`로
  그대로 옮겨 그린다. 칸 수는 `cols × rows`, 타일 수는 `len(tiles)`.

  이 파일이 유일한 기준이다 — 화면(app.js)은 `/api/settings`의 `layout_templates`로
  이 표를 받아 쓰고, 서버는 저장값을 이 표로 검증한다. 그래서 두 곳의 레이아웃
  목록이 어긋날 수 없고, 배치가 겹치거나 빈칸이 남는지는 pytest가 잡는다.
"""
from __future__ import annotations

import copy

GROUP_EVEN = "even"
GROUP_ASYM = "asym"
GROUP_PGM = "pgm"

GROUP_LABELS = {
    GROUP_EVEN: "균등 분할",
    GROUP_ASYM: "대형 강조",
    GROUP_PGM: "PGM·Preview",
}


def _even(cols: int, rows: int) -> list[list[int]]:
    """cols×rows 균등 격자 — 왼쪽 위부터 오른쪽으로, 줄 단위."""
    return [[c, r, c, r] for r in range(1, rows + 1) for c in range(1, cols + 1)]


def _singles(cols: int, rows: list[int]) -> list[list[int]]:
    """지정한 행들을 한 칸짜리 타일로 채운다(가로 순서)."""
    return [[c, r, c, r] for r in rows for c in range(1, cols + 1)]


# ── 표 ────────────────────────────────────────────────────────────────────
# key        저장 파일·localStorage에 남는 이름(바꾸면 옛 설정이 기본값으로 떨어진다)
# big_slots  PGM 채널을 넣을 타일 번호 — 대형 타일이 여럿이면 앞에서부터
# pvw_slot   Preview 채널을 넣을 타일 번호(-1이면 없음)
LAYOUTS: dict[str, dict] = {
    # ---------- 균등 분할 ----------
    "even-2x2": {
        "label": "2×2 균등", "group": GROUP_EVEN, "cols": 2, "rows": 2,
        "desc": "2열×2행 — 4채널을 같은 크기로",
        "tiles": _even(2, 2),
    },
    "even-3x2": {
        "label": "3×2 균등", "group": GROUP_EVEN, "cols": 3, "rows": 2,
        "desc": "3열×2행 — 6채널을 같은 크기로",
        "tiles": _even(3, 2),
    },
    # 옛 이름 even-2x4(2행×4열) 그대로 — 이미 저장된 설정·브라우저 기억을 살린다.
    "even-2x4": {
        "label": "4×2 균등", "group": GROUP_EVEN, "cols": 4, "rows": 2,
        "desc": "4열×2행 — 8채널 기본, 보조 소스는 아래 띠",
        "tiles": _even(4, 2),
    },
    "even-3x3": {
        "label": "3×3 균등", "group": GROUP_EVEN, "cols": 3, "rows": 3,
        "desc": "3열×3행 — 9채널을 같은 크기로",
        "tiles": _even(3, 3),
    },
    "even-4x3": {
        "label": "4×3 균등", "group": GROUP_EVEN, "cols": 4, "rows": 3,
        "desc": "4열×3행 — 12채널(요청) 같은 크기로",
        "tiles": _even(4, 3),
    },
    "even-4x4": {
        "label": "4×4 균등", "group": GROUP_EVEN, "cols": 4, "rows": 4,
        "desc": "4열×4행 — 16채널까지 같은 크기",
        "tiles": _even(4, 4),
    },
    # ---------- 대형 강조(방송 멀티뷰어형) ----------
    "mv-dual": {
        "label": "듀얼 대형 (1×2)", "group": GROUP_ASYM, "cols": 2, "rows": 1,
        "desc": "2채널 — 화면을 좌우로 크게 나눠 봄(듀얼 모니터 느낌)",
        "tiles": [[1, 1, 1, 1], [2, 1, 2, 1]],
    },
    "mv-1plus3": {
        "label": "메인 1 + 우 3", "group": GROUP_ASYM, "cols": 3, "rows": 3,
        "desc": "4채널 — 왼쪽 큰 화면 하나, 오른쪽에 3개 세로로",
        "tiles": [[1, 1, 2, 3], [3, 1, 3, 1], [3, 2, 3, 2], [3, 3, 3, 3]],
        "big_slots": [0],
    },
    "mv-1plus4": {
        "label": "메인 1 + 우 4", "group": GROUP_ASYM, "cols": 4, "rows": 2,
        "desc": "5채널 — 왼쪽 절반을 큰 화면, 오른쪽 2×2에 4개",
        "tiles": [[1, 1, 2, 2], [3, 1, 3, 1], [4, 1, 4, 1], [3, 2, 3, 2], [4, 2, 4, 2]],
        "big_slots": [0],
    },
    "mv-1plus5": {
        "label": "메인 1 + 우·하 5", "group": GROUP_ASYM, "cols": 3, "rows": 3,
        "desc": "6채널 — 왼쪽 위 큰 화면, 나머지 5개를 오른쪽·아래로",
        "tiles": [[1, 1, 2, 2], [3, 1, 3, 1], [3, 2, 3, 2], [3, 3, 3, 3],
                  [1, 3, 1, 3], [2, 3, 2, 3]],
        "big_slots": [0],
    },
    "mv-1plus7": {
        "label": "메인 1 + 우·하 7", "group": GROUP_ASYM, "cols": 4, "rows": 3,
        "desc": "8채널 — 왼쪽 위 큰 화면, 작은 7개(아래 한 칸은 두 칸 폭)",
        "tiles": [[1, 1, 2, 2], [3, 1, 3, 1], [4, 1, 4, 1], [3, 2, 3, 2],
                  [4, 2, 4, 2], [3, 3, 3, 3], [4, 3, 4, 3], [1, 3, 2, 3]],
        "big_slots": [0],
    },
    "mv-2plus8": {
        "label": "대형 2 + 하단 8", "group": GROUP_ASYM, "cols": 4, "rows": 4,
        "desc": "10채널 — 위에 큰 화면 2개, 아래에 8개(MAIN·SUB 짝 감시)",
        "tiles": [[1, 1, 2, 2], [3, 1, 4, 2]] + _singles(4, [3, 4]),
        "big_slots": [0, 1],
    },
    # ---------- PGM·Preview ----------
    "pgm-left": {
        "label": "PGM 대형 좌측", "group": GROUP_PGM, "cols": 4, "rows": 3,
        "desc": "PGM을 왼쪽 크게, 나머지 8개는 옆·아래로",
        "tiles": [[1, 1, 2, 2], [3, 1, 3, 1], [4, 1, 4, 1], [3, 2, 3, 2],
                  [4, 2, 4, 2]] + _singles(4, [3]),
        "big_slots": [0],
    },
    "pgm-center": {
        "label": "PGM 대형 중앙", "group": GROUP_PGM, "cols": 4, "rows": 4,
        "desc": "PGM을 가운데 크게, 나머지 12개는 둘레에",
        "tiles": ([[2, 2, 3, 3]]
                  + [[1, 1, 1, 1], [2, 1, 2, 1], [3, 1, 3, 1], [4, 1, 4, 1]]
                  + [[1, 2, 1, 2], [4, 2, 4, 2]]
                  + [[1, 3, 1, 3], [4, 3, 4, 3]]
                  + _singles(4, [4])),
        "big_slots": [0],
    },
    "pgm-preview": {
        "label": "PGM + Preview 대형", "group": GROUP_PGM, "cols": 4, "rows": 4,
        "desc": "PGM·Preview를 위에 크게, 나머지 8개는 아래에",
        "tiles": [[1, 1, 2, 2], [3, 1, 4, 2]] + _singles(4, [3, 4]),
        "big_slots": [0, 1], "pvw_slot": 1,
    },
}

LAYOUT_ORDER = [
    # 균등 → 대형 강조 → PGM 순서(화면 선택 목록도 이 순서)
    "even-2x2", "even-3x2", "even-2x4", "even-3x3", "even-4x3", "even-4x4",
    "mv-dual", "mv-1plus3", "mv-1plus4", "mv-1plus5", "mv-1plus7", "mv-2plus8",
    "pgm-left", "pgm-center", "pgm-preview",
]

DEFAULT_LAYOUT = "even-2x4"

# 옛 이름·흔한 표기 → 지금 키. 저장값이 무엇이든 기본값으로 떨어지지 않게 받아 준다.
LAYOUT_ALIASES = {
    "even-4x2": "even-2x4",        # 4열×2행인데 이름만 반대
    "even-2x3": "even-3x2",
    "even-2x2x": "even-2x2",
    "4x2": "even-2x4", "4x4": "even-4x4", "4x3": "even-4x3",
    "3x2": "even-3x2", "2x2": "even-2x2", "3x3": "even-3x3",
    "auto": "even-2x4",
}

# 기본 표시 이름(화면 select·설정 카드)
for _key in LAYOUT_ORDER:                                    # noqa: F821 — 위 표를 그대로 검증
    LAYOUTS[_key].setdefault("big_slots", [])
    LAYOUTS[_key].setdefault("pvw_slot", -1)


def normalize_key(value) -> str:
    """저장된 레이아웃 이름 → 지금 표의 키(모르면 기본값)."""
    key = str(value or "").strip()
    if key in LAYOUTS:
        return key
    return LAYOUT_ALIASES.get(key, DEFAULT_LAYOUT)


def is_valid_key(value) -> bool:
    return str(value or "").strip() in LAYOUTS


def channel_slots(key: str) -> int:
    """그 레이아웃이 격자에 담는 채널 수(=타일 수)."""
    return len(LAYOUTS[normalize_key(key)]["tiles"])


def layout(key: str) -> dict:
    """레이아웃 하나(깊은 사본) — 호출 쪽이 고쳐도 표가 상하지 않게."""
    return copy.deepcopy(LAYOUTS[normalize_key(key)])


def meta() -> list[dict]:
    """화면이 그릴 목록 — 순서·묶음·격자·타일 사각형까지 함께 준다."""
    out = []
    for key in LAYOUT_ORDER:
        lay = LAYOUTS[key]
        out.append({
            "key": key,
            "label": lay["label"],
            "desc": lay["desc"],
            "group": lay["group"],
            "group_label": GROUP_LABELS[lay["group"]],
            "cols": lay["cols"],
            "rows": lay["rows"],
            "tiles": [list(t) for t in lay["tiles"]],
            "slots": len(lay["tiles"]),
            "big_slots": list(lay.get("big_slots") or []),
            "pvw_slot": int(lay.get("pvw_slot", -1)),
        })
    return out


def assign(channels: list[int], key: str, pgm: int | None = None,
           pvw: int | None = None) -> dict:
    """채널 번호 목록 → 타일 배치(화면과 같은 규칙, 시험에서 검증한다).

    돌려주는 값
      tiles    화면에 그릴 타일 목록 [{rect, ch}] — ch가 None이면 빈 칸
      strip    격자에 다 못 들어간 채널(아래 보조 띠로)
    규칙
      · 채널은 순서대로 타일을 채운다.
      · PGM 레이아웃은 PGM 채널을 big_slots[0], Preview를 pvw_slot에 먼저 앉힌다.
      · 타일보다 채널이 많으면 남는 채널은 strip.
    """
    lay = layout(key)
    tiles = [{"rect": [int(v) for v in t], "ch": None} for t in lay["tiles"]]
    chs = [int(c) for c in channels]
    big = list(lay.get("big_slots") or [])
    pvw_slot = int(lay.get("pvw_slot", -1))

    pinned: dict[int, int] = {}          # tile index -> ch
    used: set[int] = set()
    if big and pgm in chs:
        pinned[big[0]] = int(pgm)
        used.add(int(pgm))
    if pvw_slot >= 0 and pvw in chs and int(pvw) != int(pgm or -1):
        pinned[pvw_slot] = int(pvw)
        used.add(int(pvw))

    rest = [c for c in chs if c not in used]
    it = iter(rest)
    for idx, tile in enumerate(tiles):
        if idx in pinned:
            tile["ch"] = pinned[idx]
            continue
        tile["ch"] = next(it, None)
    strip = [c for c in it]
    return {"tiles": tiles, "strip": strip, "key": normalize_key(key),
            "cols": lay["cols"], "rows": lay["rows"]}


def check() -> list[str]:
    """표 점검 — 격자 밖·겹침·빈칸·키 불일치를 문장으로 돌려준다(비면 정상)."""
    problems: list[str] = []
    if sorted(LAYOUTS) != sorted(LAYOUT_ORDER):
        problems.append("LAYOUT_ORDER와 LAYOUTS의 키가 다릅니다")
    for key in LAYOUT_ORDER:
        lay = LAYOUTS.get(key)
        if not lay:
            problems.append(f"{key}: 정의 없음")
            continue
        cols, rows = int(lay["cols"]), int(lay["rows"])
        seen: dict[tuple[int, int], int] = {}
        for i, (c1, r1, c2, r2) in enumerate(lay["tiles"]):
            if not (1 <= c1 <= c2 <= cols and 1 <= r1 <= r2 <= rows):
                problems.append(f"{key}: 타일 {i}가 격자({cols}×{rows})를 벗어남")
                continue
            for c in range(c1, c2 + 1):
                for r in range(r1, r2 + 1):
                    if (c, r) in seen:
                        problems.append(f"{key}: 타일 {i}와 {seen[(c, r)]}가 겹침")
                    seen[(c, r)] = i
        for r in range(1, rows + 1):
            for c in range(1, cols + 1):
                if (c, r) not in seen:
                    problems.append(f"{key}: ({c},{r}) 칸이 비어 있음")
        for slot in lay.get("big_slots") or []:
            if not 0 <= int(slot) < len(lay["tiles"]):
                problems.append(f"{key}: big_slots {slot} 범위 밖")
        pvw_slot = int(lay.get("pvw_slot", -1))
        if pvw_slot >= len(lay["tiles"]):
            problems.append(f"{key}: pvw_slot {pvw_slot} 범위 밖")
        if len(lay["tiles"]) > cols * rows:
            problems.append(f"{key}: 타일이 칸 수보다 많음")
    return problems
