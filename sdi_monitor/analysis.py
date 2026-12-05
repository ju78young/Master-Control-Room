"""영상·오디오 이상 탐지 (계획서 표 9·표 10).

프레임/오디오 분석기는 시각(ts)을 인자로 받는 순수 객체라서, 실제 수신 스레드 없이도
테스트에서 시간을 빠르게 진행시켜 검증할 수 있다. 판정은 "측정 + 지속시간"이 모두
만족할 때만 확정한다(계획서 IX장).
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np


@dataclass
class Rules:
    black_luma: float = 16.0
    black_sec: float = 3.0
    freeze_pct: float = 0.5
    freeze_sec: float = 2.0
    nosignal_sec: float = 1.0
    startup_grace_sec: float = 5.0
    silence_dbfs: float = -50.0
    silence_sec: float = 2.0
    silence_release_db: float = 6.0
    silence_release_sec: float = 0.5
    clip_dbfs: float = -0.5
    clip_runs: int = 5
    clip_events: int = 3
    clip_window: float = 60.0
    loud_target: float = -24.0
    loud_tol: float = 2.0
    loud_sec: float = 10.0
    subtitle_sec: float = 60.0
    analyze_fps: float = 5.0

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "Rules":
        base = cls()
        for k, v in (d or {}).items():
            if hasattr(base, k):
                setattr(base, k, v)
        return base


def dbfs(x: float) -> float:
    return 20.0 * math.log10(max(float(x), 1e-9))


class _Since:
    """조건이 참인 동안의 지속시간을 잰다.

    조건은 두 표본 사이에서 시작될 수 있으므로, 시작 시각을 "이전 표본 간격"과
    "분석 주기(lookback)" 중 큰 쪽만큼 앞당겨 잡는다(프레임 간격 오차 보정).
    이렇게 하면 블랙 3.0초 판정이 분석 주기(5fps → 0.2초, 프레임 도착 지연 포함
    실제 간격≈0.27초)만큼 늦어져 3초를 넘기는 일이 없다 — 계획서 "3초 내 알림".
    """

    def __init__(self, lookback: float = 0.0) -> None:
        self.start: Optional[float] = None
        self.last: Optional[float] = None
        self.lookback = max(0.0, float(lookback))

    def update(self, cond: bool, ts: float) -> float:
        prev, self.last = self.last, ts
        if not cond:
            self.start = None
            return 0.0
        if self.start is None:
            dt = (ts - prev) if prev is not None else 0.0
            self.start = ts - max(min(max(dt, 0.0), 0.5), self.lookback)
        return max(0.0, ts - self.start)

    def reset(self) -> None:
        self.start = None
        self.last = None


class FrameAnalyzer:
    """블랙·프리즈·자막/키어 영역 정지 판정.

    휘도는 160×90 축소 그레이 평균(0~255). 프레임 차분은 같은 축소 프레임에서
    6레벨 넘게 변한 픽셀의 비율(%)로 잰다. 압축 잡음(1~2레벨)은 세지 않으므로
    정지 화면은 0%에 가깝고, 실제 프로그램은 대개 3~20%가 나온다
    (계획서 표 9: 평균 휘도 ≤16, 프레임 차분 0.5% 미만).
    """

    def __init__(self, rules: Rules, subtitle_region: Optional[list[float]] = None) -> None:
        self.rules = rules
        self.region = subtitle_region
        self.prev: Optional[np.ndarray] = None
        self.prev_sig: Optional[np.ndarray] = None
        self.luma_gray: Optional[np.ndarray] = None
        # 분석 주기보다 조금 더 앞당겨 잰다(프레임 도착 지연으로 실제 표본 간격이 늘어난다).
        step = 1.4 / max(float(rules.analyze_fps or 5.0), 1.0)
        self._black = _Since(step)
        self._freeze = _Since(step)
        self._last_region_change: Optional[float] = None
        self.last_change_ts: Optional[float] = None
        self.luma = 0.0
        self.diff_pct = 0.0
        self.frames = 0

    def update(self, frame: np.ndarray, ts: float, black: bool = False) -> dict:
        self.frames += 1
        small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.int16)
        self.luma = float(gray.mean())
        if self.prev is None:
            diff = 0.0
        else:
            diff = float((np.abs(gray - self.prev) > 6).mean() * 100.0)
        self.diff_pct = diff
        self.prev = gray

        is_black = self.luma <= self.rules.black_luma
        black_sec = self._black.update(is_black, ts)
        # 블랙 화면은 프리즈로 중복 판정하지 않는다(1차 원인은 블랙).
        is_freeze = (self.frames > 1) and (not is_black) and (diff < self.rules.freeze_pct)
        freeze_sec = self._freeze.update(is_freeze, ts)

        quiet = 0.0
        changed = False
        if self.region:
            h, w = frame.shape[:2]
            x, y, rw, rh = self.region
            crop = frame[int(y * h):int((y + rh) * h), int(x * w):int((x + rw) * w)]
            if crop.size:
                sig = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (48, 12),
                                 interpolation=cv2.INTER_AREA).astype(np.int16)
                if self.prev_sig is not None:
                    changed = float(np.mean(cv2.absdiff(sig, self.prev_sig))) > 1.0
                self.prev_sig = sig
                if changed or self.last_change_ts is None:
                    self.last_change_ts = ts
                quiet = ts - self.last_change_ts

        return {
            "luma": round(self.luma, 2),
            "diff_pct": round(diff, 3),
            "black_sec": round(black_sec, 2),
            "freeze_sec": round(freeze_sec, 2),
            "black": is_black,
            "freeze": is_freeze,
            "region_quiet_sec": round(quiet, 1),
            "region_changed": changed,
        }

    def reset(self) -> None:
        self.prev = None
        self.prev_sig = None
        self.last_change_ts = None
        self._black.reset()
        self._freeze.reset()


class AudioAnalyzer:
    """무음·클리핑·라우드니스(LUFS 근사) 판정.

    LUFS는 BS.1770의 K-weighting 없이 3초 창의 채널별 평균 제곱합으로 근사한다
    (1kHz 기준 오차 0.1dB 이내, 광대역 음원에서는 다소 차이 — README 참고).
    """

    def __init__(self, rules: Rules, sample_rate: int = 48000, loudness: bool = True,
                 clip: bool = True, silence: bool = True) -> None:
        self.rules = rules
        self.sr = sample_rate
        self.use_loudness = loudness
        self.use_clip = clip
        self.use_silence = silence
        self.hist: deque[tuple[float, float, float]] = deque()   # (ts, mean square 합, peak)
        self.clip_events: deque[float] = deque()
        # 무음은 한 번 확정되면 히스테리시스를 두고 유지한다. 연속 입력에서 잠깐
        # 레벨이 튀었다고 무음이 0으로 떨어지면 장애 1건이 여러 건으로 쪼개진다.
        self._silence_start: Optional[float] = None
        self._silence_latched = False
        self._silence_release_start: Optional[float] = None
        self._loud = _Since()
        self.l_db = -120.0
        self.r_db = -120.0
        self.peak_db = -120.0
        self.lufs: Optional[float] = None
        self.clip_runs = 0
        self.total_samples = 0

    def push(self, block: np.ndarray, ts: float) -> dict:
        if block is None or len(block) == 0:
            return self.measure(ts)
        if block.ndim == 1:
            block = np.stack([block, block], axis=1)
        block = np.asarray(block, dtype=np.float32)
        if block.shape[1] == 1:
            block = np.repeat(block, 2, axis=1)
        self.total_samples += len(block)

        peak = float(np.max(np.abs(block)))
        self.peak_db = dbfs(peak)
        if self.use_clip:
            thr = 10 ** (self.rules.clip_dbfs / 20.0)
            mask = np.abs(block).max(axis=1) >= thr
            if mask.any():
                run = self._max_run(mask)
                self.clip_runs = max(self.clip_runs, int(run))
                if run >= self.rules.clip_runs:
                    self.clip_events.append(ts)
            while self.clip_events and ts - self.clip_events[0] > self.rules.clip_window:
                self.clip_events.popleft()

        ms = np.mean(block.astype(np.float64) ** 2, axis=0)
        self.l_db = dbfs(math.sqrt(max(ms[0], 0.0)))
        self.r_db = dbfs(math.sqrt(max(ms[1], 0.0)))
        self.hist.append((ts, float(ms[0] + ms[1]), peak))
        while self.hist and ts - self.hist[0][0] > 3.2:
            self.hist.popleft()
        if len(self.hist) >= 8 and (self.hist[-1][0] - self.hist[0][0]) > 0.5:
            mean_ms = sum(h[1] for h in self.hist) / len(self.hist)
            self.lufs = -0.691 + 10.0 * math.log10(max(mean_ms, 1e-12))
        return self.measure(ts)

    def measure(self, ts: float) -> dict:
        level = max(self.l_db, self.r_db)
        silence_sec = self._silence_sec(level, ts)
        loud_dev = 0.0
        # 무음(2등급)이 확정된 동안에는 라우드니스 이탈(경고)을 계산하지 않는다.
        # 완전 무음은 LUFS가 목표에서 크게 벗어나므로, 그대로 두면 10초 뒤 경고가
        # 무음 판정을 덮어써 등급이 낮아진다(경고 < 2등급).
        if self.use_loudness and self.lufs is not None and silence_sec <= 0 and level > self.rules.silence_dbfs:
            deviation = abs(self.lufs - self.rules.loud_target)
            if deviation > self.rules.loud_tol:
                loud_dev = self._loud.update(True, ts)
            else:
                self._loud.update(False, ts)
        else:
            self._loud.update(False, ts)
        clip_sec = 0.0
        if self.use_clip and len(self.clip_events) >= self.rules.clip_events:
            clip_sec = ts - self.clip_events[0]
        return {
            "l_db": round(self.l_db, 1),
            "r_db": round(self.r_db, 1),
            "peak_db": round(self.peak_db, 1),
            "lufs": round(self.lufs, 1) if self.lufs is not None else None,
            "silence_sec": round(silence_sec, 2),
            "loud_dev_sec": round(loud_dev, 1),
            "clip_sec": round(clip_sec, 1),
            "clip_events": len(self.clip_events),
            "samples": self.total_samples,
        }

    def _silence_sec(self, level: float, ts: float) -> float:
        """무음 지속시간 — 확정 후에는 release_db 이상·release_sec 이상일 때만 해제."""
        if not self.use_silence:
            return 0.0
        rules = self.rules
        if not self._silence_latched:
            if level <= rules.silence_dbfs:
                if self._silence_start is None:
                    self._silence_start = ts
            else:
                self._silence_start = None
            if (self._silence_start is not None
                    and ts - self._silence_start >= rules.silence_sec):
                self._silence_latched = True
                self._silence_release_start = None
            return (ts - self._silence_start) if self._silence_start is not None else 0.0
        # 확정 상태 — 충분히 크고 오래 유지될 때만 해제한다(히스테리시스).
        if level > rules.silence_dbfs + rules.silence_release_db:
            if self._silence_release_start is None:
                self._silence_release_start = ts
            if ts - self._silence_release_start >= rules.silence_release_sec:
                self._silence_latched = False
                self._silence_start = None
                self._silence_release_start = None
                return 0.0
        else:
            self._silence_release_start = None
        return max(0.0, ts - self._silence_start) if self._silence_start is not None else 0.0

    def reset(self) -> None:
        """소스가 바뀌면 이전 소스의 오디오 측정값을 버린다."""
        self.hist.clear()
        self.clip_events.clear()
        self._silence_start = None
        self._silence_latched = False
        self._silence_release_start = None
        self._loud.reset()
        self.l_db = self.r_db = self.peak_db = -120.0
        self.lufs = None
        self.clip_runs = 0
        self.total_samples = 0

    @staticmethod
    def _max_run(mask: np.ndarray) -> int:
        best = cur = 0
        for v in mask:
            cur = cur + 1 if v else 0
            best = max(best, cur)
        return best


STATUS_OK, STATUS_WARN, STATUS_FAULT = "ok", "warn", "fault"

# 판정 항목(계획서 표 9·10) — 등급 1=즉시(1등급), 2=2등급, 0=경고
ISSUE_META = {
    "black": {"label": "블랙", "grade": 1},
    "freeze": {"label": "프리즈", "grade": 1},
    "nosignal": {"label": "무신호", "grade": 1},
    "format": {"label": "포맷 변경", "grade": 1},
    "silence": {"label": "무음", "grade": 2},
    "subtitle": {"label": "자막 정지", "grade": 2},
    "keyer": {"label": "키어 정지", "grade": 2},
    "clip": {"label": "클리핑", "grade": 0},
    "loudness": {"label": "라우드니스", "grade": 0},
}


def evaluate(frame: Optional[dict], audio: Optional[dict], rules: Rules,
             has_region: str | None = None, signal_ok: bool = True,
             audio_available: bool = True) -> list[dict]:
    """측정값 → 확정된 이상 목록. 각 항목: {type, label, grade, sec, detail}"""
    issues: list[dict] = []
    f = frame or {}
    a = audio or {}

    if not signal_ok:
        sec = float(f.get("nosignal_sec", 0.0))
        if sec >= rules.nosignal_sec:
            issues.append({"type": "nosignal", "sec": round(sec, 1)})
    else:
        if f.get("black") and f.get("black_sec", 0) >= rules.black_sec:
            issues.append({"type": "black", "sec": round(f["black_sec"], 1)})
        elif f.get("freeze") and f.get("freeze_sec", 0) >= rules.freeze_sec:
            issues.append({"type": "freeze", "sec": round(f["freeze_sec"], 1)})
        if has_region and not issues and f.get("region_quiet_sec", 0) >= rules.subtitle_sec:
            issues.append({"type": has_region, "sec": round(f["region_quiet_sec"], 1)})

    if audio_available:
        if a.get("silence_sec", 0) >= rules.silence_sec:
            issues.append({"type": "silence", "sec": round(a["silence_sec"], 1)})
        if a.get("clip_sec", 0) > 0:
            issues.append({"type": "clip", "sec": round(a["clip_sec"], 1)})
        level = max(a.get("l_db", -120.0), a.get("r_db", -120.0))
        silent_now = a.get("silence_sec", 0) > 0 or level <= rules.silence_dbfs
        if not silent_now and a.get("loud_dev_sec", 0) >= rules.loud_sec:
            issues.append({"type": "loudness", "sec": round(a["loud_dev_sec"], 1),
                           "detail": f"{a.get('lufs')} LUFS"})

    for it in issues:
        meta = ISSUE_META.get(it["type"], {"label": it["type"], "grade": 2})
        it["label"] = meta["label"]
        it["grade"] = meta["grade"]
    return issues


def status_of(issues: list[dict]) -> str:
    if any(i["grade"] == 1 for i in issues):
        return STATUS_FAULT
    if issues:
        return STATUS_WARN
    return STATUS_OK
