"""상·하류 구간 자동 판정 (계획서 표 8, 사용자 지정 계통에 맞춰 재구성).

신호 흐름:
  SBS NET main → Master SW 출력 (예비: EMER OUT) → VANC MAIN / VANC SUB
  → 라우드니스 main / 라우드니스 SUB → MUX OUT

같은 시각의 8채널 상태를 대조해 "어디까지 정상이고 어디부터 이상인지"로 원인 구간을
좁히고, 1차 조치를 함께 낸다. 주/예비 짝(VANC·라우드니스·EMER)은 상대 계통의 정상
여부를 판정 문구에 넣는다.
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


def judge(trigger: int, label: str, states: dict[int, str]) -> Verdict:
    """trigger 채널의 이상을 8채널 상태와 대조해 원인 구간·1차 조치를 낸다."""
    bad = {ch for ch, s in states.items() if s != "ok"}
    ok = lambda ch: states.get(ch) == "ok"  # noqa: E731

    def v(cause, note, action, rule):
        return Verdict(cause, note, action, chain_text(states), rule)

    # 1) 주/예비 짝의 공통 구간
    if {4, 5} <= bad:
        return v("VANC MAIN·SUB 공통 입력단", "자막 양 계통 동시 이상 — 온에어 자막 위험",
                 "VANC 공통 입력·분배기와 자막 데이터 소스 확인", "VANC 공통")
    if {6, 7} <= bad:
        return v("라우드니스 MAIN·SUB 공통 오디오 구간", "오디오 양 계통 동시 이상 — 온에어 위험",
                 "ACO 출력·오디오 분배기와 공통 입력 확인", "오디오 공통")
    if {2, 3} <= bad:
        return v("스위처 MAIN·EMER 공통 구간", "주·예비 동시 이상 — 온에어 위험",
                 "스위처 전원·출력 분배와 공통 입력 확인", "스위처 공통")
    if {1, 2} <= bad:
        return v("수신 → 스위처 연결 구간", "입력단부터 이상 — 프로그램 출발 확인",
                 "SBS NET 수신과 스위처 입력 케이블 동시 점검", "수신·스위처 연결")

    # 2) 단일 지점 + 직전 지점 정상 → 그 구간으로 특정
    if bad == {1}:
        c, n, a = DEFAULT_ACTION[1]
        return v(c, n, a, "CH1 단독")
    if bad == {2} and ok(1):
        c, n, a = DEFAULT_ACTION[2]
        return v(c, n, a, "CH1 정상·CH2 이상")
    if bad == {3} and ok(2):
        c, n, a = DEFAULT_ACTION[3]
        return v(c, n, a, "CH2 정상·CH3(예비) 이상")
    if bad == {4} and ok(2):
        c, n, a = DEFAULT_ACTION[4]
        return v(c, n, a, "CH2 정상·CH4 이상")
    if bad == {5} and ok(4):
        c, n, a = DEFAULT_ACTION[5]
        return v(c, n, a, "CH4 정상·CH5(예비) 이상")
    if bad == {6} and ok(2):
        c, n, a = DEFAULT_ACTION[6]
        return v(c, n, a, "CH2~CH5 정상·CH6 이상")
    if bad == {7} and ok(6):
        c, n, a = DEFAULT_ACTION[7]
        return v(c, n, a, "CH6 정상·CH7(예비) 이상")
    if bad == {8} and all(ok(ch) for ch in range(1, 8)):
        c, n, a = DEFAULT_ACTION[8]
        return v(c, n, a, "CH1~CH7 정상·CH8 이상")

    # 3) 그 밖의 복수 이상 — 첫 이상 지점 기준 + 대조 불가를 명시
    c, n, a = DEFAULT_ACTION.get(trigger, (f"CH{trigger} 구간", "인접 지점 대조 불가",
                                          "해당 지점 입력·출력과 인접 지점 상태 확인"))
    n = f"복수 지점 이상({_ranges(sorted(bad))}) — {n}"
    return v(c, n, a, "복수 지점")
