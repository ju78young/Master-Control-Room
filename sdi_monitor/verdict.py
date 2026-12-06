"""상·하류 구간 자동 판정 (계획서 표 8, 사용자 지정 계통에 맞춰 재구성).

신호 흐름(사용자 지정 순서):
  CH1 SBS NET main → CH2 Master SW 출력 → CH3 EMER OUT(예비)
  → CH4/CH5 VANC MAIN·SUB → CH6/CH7 라우드니스 main·SUB → CH8 MUX OUT

같은 시각의 8채널 상태를 대조해 "어디까지 정상이고 어디부터 이상인지"로 원인 구간을
좁히고, 1차 조치를 함께 낸다. 판정은 채널 번호 순서가 아니라 위 계통 순서를 따른다:
가장 앞(상류) 구간이 정상인데 그 다음 구간부터 이상이면, 그 다음 구간이 원인이다.
따라서 8채널이 모두 이상이거나 스위처(CH2) 아래가 모두 이상일 때 VANC를 원인으로
지목하지 않고, 실제로 가장 먼저 끊긴 상류 지점을 낸다.

주/예비 짝(VANC·라우드니스·EMER)은 상대 계통의 정상 여부를 판정 문구에 넣는다.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict


@dataclass
class Verdict:
    cause: str
    note: str
    action: str
    chain: str
    rule: str

    def as_dict(self) -> dict:
        return asdict(self)


# 등급 우선순위: 1등급 > 2등급 > 경고(0). (경고가 1·2등급을 덮어쓰지 않도록)
GRADE_PRIORITY = {1: 0, 2: 1, 0: 2}


def priority(grade: int) -> int:
    return GRADE_PRIORITY.get(grade, 3)


DEFAULT_ACTION = {
    1: ("SBS NET 수신 구간", "프로그램 출발점 — 즉시 확인",
        "수신기·IRU·회선 상태와 수신 레벨 확인"),
    2: ("Master SW(MAESTRO HD) 또는 그 출력단", "온에어 영향 — 예비 계통 전환 판단",
        "스위처 출력·DSK 설정 확인, EMER OUT 전환 검토"),
    3: ("EMER(예비) 계통 구간", "주계통 정상 — 온에어 영향 없음(예비 상실)",
        "EMG SW·F/S-9 상태 확인, 예비 계통 복구"),
    4: ("VANC MAIN 자막 인서터 구간", "자막 MAIN — SUB 대체 가능 여부 확인",
        "VANC MAIN 입력·인서터 상태, VANC SUB 정상 여부 대조"),
    5: ("VANC SUB(예비) 자막 구간", "MAIN 정상 — 예비 자막 경로 상실",
        "VANC SUB 입력·인서터, 예비 자막 계통 점검"),
    6: ("라우드니스 MAIN 오디오 처리 구간", "오디오 MAIN — SUB와 대조 후 온에어 판단",
        "ACO 절체·오디오 처리 상태, 라우드니스 SUB와 레벨 대조"),
    7: ("라우드니스 SUB(예비) 오디오 구간", "MAIN 정상 — 예비 오디오 상실",
        "예비 오디오 계통·측정 지점 점검"),
    8: ("MUX OUT 최종 출력·송출 입력단", "온에어 영향 확인 필요",
        "MUX 출력·인코더 입력·케이블 확인, 예비 DMUX 경로 검토"),
}

# 계통 순서 — 같은 구간의 주/예비 채널은 한 단계로 묶는다.
STAGES: tuple[tuple[int, ...], ...] = (
    (1,),      # SBS NET main
    (2,),      # Master SW 출력
    (3,),      # EMER OUT (예비)
    (4, 5),    # VANC MAIN / SUB
    (6, 7),    # 라우드니스 main / SUB
    (8,),      # MUX OUT
)


def _ranges(nums: list[int]) -> str:
    """[1,2,3,5] → 'CH1~CH3·CH5'"""
    nums = sorted(nums)
    if not nums:
        return "-"
    out, start, prev = [], nums[0], nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        out.append(f"CH{start}" if start == prev else f"CH{start}~CH{prev}")
        start = prev = n
    out.append(f"CH{start}" if start == prev else f"CH{start}~CH{prev}")
    return "·".join(out)


def chain_text(states: dict[int, str]) -> str:
    ok = [ch for ch, s in states.items() if s == "ok"]
    bad = [ch for ch, s in states.items() if s != "ok"]
    parts = []
    if bad:
        parts.append(f"이상 {_ranges(bad)}")
    if ok:
        parts.append(f"정상 {_ranges(ok)}")
    return " / ".join(parts)


def first_break(bad: set[int]) -> tuple[int, tuple[int, ...]]:
    """계통 순서에서 가장 먼저 끊긴 단계 인덱스와 그 단계의 채널들.

    앞 단계가 모두 정상인 첫 단계를 원인 구간 후보로 본다.
    """
    for idx, stage in enumerate(STAGES):
        if any(ch in bad for ch in stage):
            return idx, stage
    return -1, ()


# 기본 계통도 화살표 — diagram.DEFAULT_EDGES와 같은 연결(시험으로 대조한다).
DEFAULT_PAIRS: tuple[tuple[int, int], ...] = (
    (1, 2), (2, 3), (2, 4), (3, 5), (4, 6), (5, 7), (6, 8), (7, 8),
)


def _parents(edges) -> dict[int, set[int]]:
    """도착 채널 → 출발 채널들(사용자가 편집한 화살표)."""
    out: dict[int, set[int]] = {}
    for e in edges or ():
        try:
            a, b = int(e["a"]), int(e["b"])
        except (KeyError, TypeError, ValueError):
            continue
        if a != b:
            out.setdefault(b, set()).add(a)
    return out


def ancestors(ch: int, parents: dict[int, set[int]]) -> set[int]:
    """상류 전체 — 화살표를 거슬러 올라가며 만나는 채널."""
    seen: set[int] = set()
    stack = list(parents.get(ch, ()))
    while stack:
        cur = stack.pop()
        if cur in seen or cur == ch:
            continue
        seen.add(cur)
        stack.extend(parents.get(cur, ()))
    return seen


def _depth(ch: int, parents: dict[int, set[int]], memo: dict[int, int] | None = None,
           visiting: set[int] | None = None) -> int:
    """상류에서 몇 단계 떨어졌는가 — 고리가 있으면 그 자리에서 끊는다."""
    memo = memo if memo is not None else {}
    if ch in memo:
        return memo[ch]
    visiting = visiting or set()
    if ch in visiting:
        return 0
    visiting.add(ch)
    ups = parents.get(ch) or ()
    d = 0 if not ups else 1 + max(_depth(p, parents, memo, visiting) for p in ups)
    visiting.discard(ch)
    memo[ch] = d
    return d


def judge_graph(trigger: int, label: str, states: dict[int, str], edges) -> Verdict:
    """사용자가 편집한 계통도 화살표로 원인 구간을 찾는다.

    이상 채널 중 **상류에 이상이 없는 첫 채널**(=신호가 처음 끊긴 지점)을 원인으로 본다.
    상류의 정상 여부를 화살표로 판단하므로, 화살표를 새로 이으면 그 연결이 판정에 바로
    반영된다. 기본 화살표 그대로면 judge()가 기존 STAGES 판정을 쓴다(이 함수는 부르지 않음).
    """
    bad = {ch for ch, s in states.items() if s != "ok"}
    if not bad:
        return Verdict("이상 없음", "전 채널 정상", "정상 감시 유지",
                       chain_text(states), "정상")
    parents = _parents(edges)
    memo: dict[int, int] = {}
    roots = [ch for ch in bad if not (ancestors(ch, parents) & bad)]
    if not roots:                       # 고리만 남은 경우 — 번호 순서로 물러난다
        roots = sorted(bad)
    roots.sort(key=lambda c: (_depth(c, parents, memo), c))
    root = roots[0]
    others = sorted(bad - {root})

    if root in DEFAULT_ACTION:
        cause, note, action = DEFAULT_ACTION[root]
        rule = f"계통도 연결 기준 — 상류 정상 다음 {_ranges([root])}부터 이상"
    else:
        cause = f"CH{root} 입력 구간"
        note = "보조 소스 입력 이상 — 상류에 연결된 채널은 정상"
        action = "보조 소스 주소·회선·파일과 입력 상태 확인"
        rule = f"계통도 연결 기준 — {_ranges([root])} 입력 단독"
    if others:
        note = f"복수 지점 이상({_ranges(sorted(bad))}) — {note}"
    if len(roots) > 1:
        note = f"{note} · 상류가 끊긴 곳 {_ranges(roots)}"
    return Verdict(cause, note, action, chain_text(states), rule)


def judge(trigger: int, label: str, states: dict[int, str], edges=None) -> Verdict:
    """trigger 채널의 이상을 8채널 상태와 대조해 원인 구간·1차 조치를 낸다.

    edges를 주면(사용자가 편집한 계통도) 그 연결로 상류를 따진다. 없으면 계획서 계통 순서.
    """
    if edges:
        return judge_graph(trigger, label, states, edges)
    bad = {ch for ch, s in states.items() if s != "ok"}
    if not bad:
        return Verdict("이상 없음", "전 채널 정상", "정상 감시 유지",
                       chain_text(states), "정상")

    def v(cause, note, action, rule):
        return Verdict(cause, note, action, chain_text(states), rule)

    idx, stage = first_break(bad)
    if idx < 0:  # 계통에 없는 채널만 이상(설정 오류 등)
        c, n, a = DEFAULT_ACTION.get(trigger, (f"CH{trigger} 구간", "인접 지점 대조 불가",
                                              "해당 지점 입력·출력과 인접 지점 상태 확인"))
        return v(c, n, a, f"CH{trigger} 단독")

    upstream = {ch for st in STAGES[:idx] for ch in st}
    stage_bad = [ch for ch in stage if ch in bad]
    handled = set(stage)
    if idx == 1 and 3 in bad:
        handled.add(3)   # 스위처 MAIN·EMER 동시 이상은 같은 원인 구간으로 본다
    downstream = sorted(bad - upstream - handled)
    note = ""
    rule = ""

    if idx == 0:  # CH1 — 수신 단절은 하류 전부를 끌고 간다
        cause, act = DEFAULT_ACTION[1][0], DEFAULT_ACTION[1][2]
        if downstream:
            note = f"CH1 무신호 — 하류 {_ranges(downstream)} 동반 이상은 수신 단절의 결과로 판단"
            rule = "CH1(상류) 단독 원인"
        else:
            note = DEFAULT_ACTION[1][1]
            rule = "CH1 단독"
    elif idx == 1:  # CH2
        if 3 in bad:
            cause, note, act = ("스위처 MAIN·EMER 공통 구간", "주·예비 동시 이상 — 온에어 위험",
                                "스위처 전원·출력 분배와 공통 입력 확인")
            rule = "CH2·CH3 공통"
        else:
            cause, note, act = DEFAULT_ACTION[2]
            rule = "CH1 정상·CH2 이상"
    elif idx == 2:  # CH3 EMER
        cause, act = DEFAULT_ACTION[3][0], DEFAULT_ACTION[3][2]
        rule = "CH2 정상·CH3(예비) 이상"
        if downstream:
            note = "예비 계통 이상 + 하류 동반 — 온에어 영향 확인"
            act = "EMG SW·F/S-9 상태 확인 후 하류(VANC·MUX) 신호 추적"
        else:
            note = DEFAULT_ACTION[3][1]
    elif idx == 3:  # VANC MAIN / SUB
        if 4 in bad and 5 in bad:
            cause, note, act = ("VANC MAIN·SUB 공통 입력단", "자막 양 계통 동시 이상 — 온에어 자막 위험",
                                "VANC 공통 입력·분배기와 자막 데이터 소스 확인")
            rule = "VANC 공통"
        elif 4 in bad:
            cause, note, act = DEFAULT_ACTION[4]
            rule = "CH2 정상·CH4 이상"
        else:
            cause, note, act = DEFAULT_ACTION[5]
            rule = "CH4 정상·CH5(예비) 이상"
    elif idx == 4:  # 라우드니스 main / SUB
        if 6 in bad and 7 in bad:
            cause, note, act = ("라우드니스 MAIN·SUB 공통 오디오 구간", "오디오 양 계통 동시 이상 — 온에어 위험",
                                "ACO 출력·오디오 분배기와 공통 입력 확인")
            rule = "오디오 공통"
        elif 6 in bad:
            cause, note, act = DEFAULT_ACTION[6]
            rule = "CH2~CH5 정상·CH6 이상"
        else:
            cause, note, act = DEFAULT_ACTION[7]
            rule = "CH6 정상·CH7(예비) 이상"
    else:  # CH8 MUX OUT
        cause, note, act = DEFAULT_ACTION[8]
        rule = "CH1~CH7 정상·CH8 이상"

    if downstream:
        note = f"복수 지점 이상({_ranges(sorted(bad))}) — {note}"
        if rule != "CH1(상류) 단독 원인":
            rule = f"{rule} + 하류 {_ranges(downstream)}"
    return v(cause, note, act, rule)
