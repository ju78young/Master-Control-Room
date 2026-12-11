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
    # v1.1.6 — 로고 없음 판정 지속 시간(기본 10초). 채널별 로고 설정 sec이 있으면
    # 워커가 항목 기준을 그 값으로 덮어쓴다.
    logo_sec: float = 10.0
    analyze_fps: float = 5.0
    # v1.1.2 — 화면깨짐(블록 노이즈·글리치) 판정 임계값
    artifact_ratio: float = 4.0       # 블록 경계 불연속 비율(정상 화면은 1~2, 블록 깨짐은 10 이상)
    artifact_spike: float = 1.8       # 평소 값 대비 몇 배로 튀면 깨짐으로 볼지
    artifact_sec: float = 1.5         # 기본 지속 시간(설정에서 바꾼다)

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
        self._artifact = _Since(step)
        self._last_region_change: Optional[float] = None
        self.last_change_ts: Optional[float] = None
        self.luma = 0.0
        self.diff_pct = 0.0
        self.pix_std = 0.0        # 화면 밝기 편차(그레이 판정)
        self.sat = 0.0            # 평균 채도(그레이 판정)
        self.art_ratio = 1.0      # 블록 경계 불연속 비율
        self._last_art_ts = -1e9    # v1.1.4 — 블록 깨짐 재측정 시각(0.4초 캐시, P3)
        self.art_base: Optional[float] = None
        self._art_hist: deque[float] = deque(maxlen=40)
        self.frames = 0

    def update(self, frame: np.ndarray, ts: float, black: bool = False,
               native: Optional[np.ndarray] = None) -> dict:
        """한 프레임 판정. `native`를 주면 블록 깨짐은 그 원본 프레임에서 잰다.

        v1.1.3 — 감시 화면은 480p로 줄여 보내도, 블록 노이즈(8×8 경계)는 축소하면
        뭉개져 보이지 않으므로 원본에서 잰다. 나머지(휘도·차분·편차·채도)는 넘겨받은
        프레임(프리뷰)을 160×90으로 줄여 재므로 해상도와 무관하게 같은 값을 쓴는다.
        """
        self.frames += 1
        small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.int16)
        self.luma = float(gray.mean())
        self.pix_std = float(gray.std())
        smallf = small.astype(np.float32)
        self.sat = float((smallf.max(axis=2) - smallf.min(axis=2)).mean())
        # 블록 깨짐은 원본 해상도에서 잰다 — 축소하면 블록 경계가 뭉개져 보이지 않는다.
        # v1.1.4 — 0.4초에 한 번만 다시 잰다. 5fps 분석 × 8채널의 풀 해상도 전수 검사가
        # 2.5배로 줄고, 그 사이에는 직전 값을 쓴다(지속시간 판정에는 0.4초 지연이 생긴다).
        art_src = frame if native is None else native
        if self.frames <= 1 or ts - self._last_art_ts >= 0.4:
            self.art_ratio = _blockiness(cv2.cvtColor(art_src, cv2.COLOR_BGR2GRAY))
            self._last_art_ts = ts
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
        # 화면깨짐 — 블록 경계가 눈에 띄게 불연속이고, 이 화면의 평소 값보다 갑자기 튀었을 때.
        baseline = self.art_base
        is_artifact = (self.frames > 1) and self.art_ratio >= max(
            self.rules.artifact_ratio, (baseline or 0.0) * max(1.0, self.rules.artifact_spike))
        artifact_sec = self._artifact.update(is_artifact, ts)
        if not is_artifact:
            self._art_hist.append(self.art_ratio)
            if len(self._art_hist) >= 8:
                self.art_base = float(np.median(np.array(self._art_hist)))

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
            "pix_std": round(self.pix_std, 2),
            "sat": round(self.sat, 1),
            "black_sec": round(black_sec, 2),
            "freeze_sec": round(freeze_sec, 2),
            "artifact_sec": round(artifact_sec, 2),
            "art_ratio": round(self.art_ratio, 2),
            "black": is_black,
            "freeze": is_freeze,
            "artifact": is_artifact,
            "region_quiet_sec": round(quiet, 1),
            "region_changed": changed,
        }

    def reset(self) -> None:
        self.prev = None
        self.prev_sig = None
        self.last_change_ts = None
        self._black.reset()
        self._freeze.reset()
        self._artifact.reset()
        self._art_hist.clear()
        self.art_base = None
        self.pix_std = 0.0
        self.sat = 0.0


def _blockiness(gray: np.ndarray) -> float:
    """블록 경계의 밝기 단차 / 블록 안쪽 단차 — 8픽셀 격자 압축 깨짐(블록 노이즈)을 잰다.

    정상 영상은 경계와 안쪽의 단차가 비슷해 1~2 근처다. 블록이 깨져 8×8 칸이
    서로 다른 단색으로 갈라지면 경계 단차만 커져 값이 크게 올라간다(10 이상).

    v1.1.3 — 1080p 8채널에서도 부담이 없도록 계산을 가볍게 바꿨다(결과는 같다):
    float32 변환과 큰 배열 복사(np.delete)를 없애고, 안쪽 단차는 열·행 합계의
    차이로 구해 같은 평균을 낸다.

    v1.1.4 — 안쪽 평균은 4칸마다 샘플링으로 어림한다. 경계 열·행(≡7 mod 8)은
    표본(0,4,8,…칸)에 들어가지 않으므로 '안쪽' 추정이 그대로 유지되고,
    열·행 합계(float64 배열) 전체를 만드는 비용이 사라진다. uint8이면
    cv2.absdiff로 단차를 재 int16 변환·복사도 없앤다. 정상 화면(1~2)과
    블록 깨짐(10 이상)의 간격이 커서 샘플링 오차로 판정이 뒤집히지 않는다.
    """
    g = np.asarray(gray)
    if g.ndim != 2 or g.shape[0] < 16 or g.shape[1] < 16:
        return 1.0
    if g.dtype == np.uint8:
        dh = cv2.absdiff(g[:, 1:], g[:, :-1])      # (h, w-1) 가로 단차
        dv = cv2.absdiff(g[1:, :], g[:-1, :])      # (h-1, w) 세로 단차
    else:
        gi = g.astype(np.int16)
        dh = np.abs(np.diff(gi, axis=1))
        dv = np.abs(np.diff(gi, axis=0))
    if dh.size == 0 or dv.size == 0:
        return 1.0
    edge = float(dh[:, 7::8].mean()) + float(dv[7::8, :].mean())
    inner = float(dh[::4, ::4].mean()) + float(dv[::4, ::4].mean())
    if inner <= 1e-6:
        return 1.0 if edge <= 1e-6 else 99.0
    return edge / inner


class AudioAnalyzer:
    """무음·클리핑·라우드니스(LUFS 근사) 판정.

    LUFS는 BS.1770의 K-weighting 없이 3초 창의 채널별 평균 제곱합으로 근사한다
    (1kHz 기준 오차 0.1dB 이내, 광대역 음원에서는 다소 차이 — README 참고).

    v1.1.2 — 톤 신호 판별: 최근 4096표본의 FFT 지배 주파수 비율(순도)과 1초 남짓의
    레벨 안정성·좌우 차이를 잰다. 그레이 화면과 함께 오면 정상 테스트 패턴으로 본다.
    """

    TONE_WINDOW = 4096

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
        # 톤 신호 — 최근 표본을 이어 붙여 FFT 지배 주파수를 본다.
        self._tone_buf = np.zeros(0, dtype=np.float32)
        self.tone_purity = 0.0
        self.tone_freq = 0.0
        self.tone_level_db = -120.0
        self.tone_flat_db = 0.0
        self.tone_lr_db = 0.0
        self.tone = False
        self._last_tone_fft = -1e9    # v1.1.4 — 톤 FFT는 0.5초에 한 번만(P3)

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
        self._track_tone(block, ts)
        self.hist.append((ts, float(ms[0] + ms[1]), peak))
        while self.hist and ts - self.hist[0][0] > 3.2:
            self.hist.popleft()
        if len(self.hist) >= 8 and (self.hist[-1][0] - self.hist[0][0]) > 0.5:
            mean_ms = sum(h[1] for h in self.hist) / len(self.hist)
            self.lufs = -0.691 + 10.0 * math.log10(max(mean_ms, 1e-12))
        return self.measure(ts)

    def _track_tone(self, block: np.ndarray, ts: float) -> None:
        """톤(정현파) 신호 여부 — 지배 주파수 순도 + 레벨 안정성 + 좌우 균형."""
        mono = block.mean(axis=1).astype(np.float32)
        if mono.size:
            self._tone_buf = np.concatenate([self._tone_buf, mono])[-self.TONE_WINDOW * 2:]
        if self._tone_buf.size < 512:
            self.tone = False
            return
        # v1.1.4 — FFT는 0.5초에 한 번만 돌린다. 톤 판별은 1초에 1~2번이면 충분하고,
        # 매 오디오 블록마다 4096점 FFT를 돌리는 건 낭비다. 그 사이에는 직전 값을 쓴다.
        if ts - self._last_tone_fft < 0.5 and self._tone_buf.size >= 512:
            return
        self._last_tone_fft = ts
        win = self._tone_buf[-self.TONE_WINDOW:]
        self.tone_level_db = dbfs(math.sqrt(float(np.mean(win.astype(np.float64) ** 2))))
        self.tone_lr_db = abs(self.l_db - self.r_db)
        # 1.2초 창의 블록 레벨 흔들림 — 톤은 거의 일정하고, 말·음악은 크게 변한다.
        recent = [dbfs(math.sqrt(max(h[1] / 2.0, 0.0))) for h in self.hist if ts - h[0] <= 1.2]
        self.tone_flat_db = (max(recent) - min(recent)) if len(recent) >= 3 else 99.0
        spectrum = np.abs(np.fft.rfft(win * np.hanning(win.size)))
        if spectrum.size <= 1 or not np.isfinite(spectrum).all():
            self.tone = False
            return
        peak = int(np.argmax(spectrum[1:])) + 1
        power = (spectrum ** 2)[1:]
        k = peak - 1
        lo, hi = max(0, k - 2), min(power.size, k + 3)
        total = float(power.sum())
        # 지배 주파수 근처(±2빈)가 전체 에너지에서 차지하는 몫 — 정현파는 1.0, 잡음은 0에 가깝다.
        self.tone_purity = float(power[lo:hi].sum() / total) if total > 0 else 0.0
        self.tone_freq = peak * self.sr / float(win.size)
        # 완전 무음·디지털 0은 톤이 아니다.
        self.tone = bool(self.tone_level_db > -70.0 and self.tone_purity >= 0.5
                         and 20.0 <= self.tone_freq <= 16000.0)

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
            "tone": self.tone,
            "tone_freq": round(self.tone_freq, 1),
            "tone_purity": round(self.tone_purity, 3),
            "tone_level_db": round(self.tone_level_db, 1),
            "tone_flat_db": round(self.tone_flat_db, 2),
            "tone_lr_db": round(self.tone_lr_db, 2),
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
        self._tone_buf = np.zeros(0, dtype=np.float32)
        self.tone = False
        self._last_tone_fft = -1e9
        self.tone_purity = 0.0
        self.tone_freq = 0.0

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
    "artifact": {"label": "화면깨짐", "grade": 2},
    "silence": {"label": "무음", "grade": 2},
    "subtitle": {"label": "자막 정지", "grade": 2},
    "keyer": {"label": "키어 정지", "grade": 2},
    # v1.1.6 — 로고 없음. 기본 2등급(경고 수준)이고, 1등급으로 올리는 건 설정에서 고른다.
    # 로고는 프로그램 시간에만 나오므로 광고 시간 오알람을 막으려고 검사 시간대·
    # 프로그램 모드 안에서만 판정한다(logo_mode) — 기본값은 꺼져 있다.
    "logo": {"label": "로고 없음", "grade": 2},
    "clip": {"label": "클리핑", "grade": 0},
    "loudness": {"label": "라우드니스", "grade": 0},
}

# 화면(영상) 판정 항목 — 그레이+톤 테스트 패턴이면 이 항목들은 장애로 보지 않는다.
# 로고도 여기에 둔다 — 테스트 패턴 화면에는 로고가 없으므로, 정파 시간에
# '로고 없음'이 뜨면 안 된다.
VIDEO_ISSUES = ("black", "freeze", "artifact", "subtitle", "keyer", "format", "logo")


def default_item_cfg(rules: Rules) -> dict:
    """설정이 없을 때의 항목별 기준 — Rules·ISSUE_META에서 그대로 채운다(이전 동작 유지)."""
    secs = {"black": rules.black_sec, "freeze": rules.freeze_sec,
            "nosignal": rules.nosignal_sec, "artifact": rules.artifact_sec,
            "silence": rules.silence_sec, "subtitle": rules.subtitle_sec,
            "keyer": rules.subtitle_sec, "logo": rules.logo_sec,
            "loudness": rules.loud_sec,
            "clip": 0.0, "format": 0.5}
    out = {}
    for key, meta in ISSUE_META.items():
        out[key] = {"enabled": True, "grade": meta["grade"], "sec": secs.get(key, 0.0),
                    "alarm": True}
    return out


def _merged_items(rules: Rules, item_cfg: Optional[dict]) -> dict:
    """설정값을 기본값 위에 덮는다 — 빠진 키·잘못된 형은 기본값으로 되돌린다."""
    items = default_item_cfg(rules)
    for key, val in (item_cfg or {}).items():
        if key not in items or not isinstance(val, dict):
            continue
        cur = dict(items[key])
        cur.update({k: v for k, v in val.items() if k in ("enabled", "grade", "sec", "alarm")})
        items[key] = cur
    return items


# v1.1.4 — 병합된 항목 기준 캐시(P5). evaluate()는 워치독(0.2초)·분석(5fps)마다
# 불리는데, 매번 10개 항목 dict를 처음부터 다시 만드는 건 낭비다. 설정이 바뀔
# 때만(규칙 객체·설정 내용이 바뀔 때만) 다시 만들고, 그 사이에는 같은 dict를
# 그대로 쓴다. evaluate()는 이 dict를 읽만 하므로 공유해도 안전하다.
_MERGED_CACHE: dict = {}


def _freeze_cfg(item_cfg: Optional[dict]) -> str:
    try:
        import json
        return json.dumps(item_cfg or {}, sort_keys=True, default=str)
    except Exception:
        return repr(item_cfg)


def merged_items(rules: Rules, item_cfg: Optional[dict]) -> dict:
    """_merged_items의 캐시 버전 — 같은 규칙·설정이면 같은 dict를 돌려준다.

    키는 규칙 객체의 id가 아니라 규칙 값 자체다. id는 객체가 지워진 뒤
    재사용돼 다른 규칙과 충돌할 수 있다(같은 id·다른 임계값 → 잘못된 판정).
    """
    import dataclasses
    try:
        frozen_rules = tuple(sorted(dataclasses.asdict(rules).items()))
    except Exception:
        frozen_rules = repr(rules)
    key = (frozen_rules, _freeze_cfg(item_cfg))
    hit = _MERGED_CACHE.get(key)
    if hit is not None:
        return hit
    items = _merged_items(rules, item_cfg)
    if len(_MERGED_CACHE) >= 16:
        _MERGED_CACHE.clear()
    _MERGED_CACHE[key] = items
    return items


def _num(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def gray_tone_state(frame: Optional[dict], audio: Optional[dict], excl: Optional[dict]) -> dict:
    """그레이 화면 + 지속 톤 — 방송사고가 아니라 ‘정상 테스트 패턴’으로 볼지 판정한다.

    그레이: 밝기가 중간 범위(블랙도 화이트 클립도 아님)이고 화면 안 밝기 편차와
    채도가 작은 단색에 가까운 화면.  톤: 지배 주파수가 뚜렷하고 레벨이 중간대에서
    거의 변하지 않으며 좌우 차이가 작은 소리.  둘이 함께면 장비 점검용 정파 화면이다.
    """
    f = frame or {}
    a = audio or {}
    e = excl or {}
    luma = _num(f.get("luma"), 0.0)
    pix_std = _num(f.get("pix_std"), 999.0)
    sat = _num(f.get("sat"), 999.0)
    purity = _num(a.get("tone_purity"), 0.0)
    freq = _num(a.get("tone_freq"), 0.0)
    level = _num(a.get("tone_level_db"), -120.0)
    flat = _num(a.get("tone_flat_db"), 99.0)
    lr = _num(a.get("tone_lr_db"), 99.0)
    gray = (bool(f) and _num(e.get("gray_luma_min"), 40.0) <= luma
            <= _num(e.get("gray_luma_max"), 215.0)
            and pix_std <= _num(e.get("gray_std"), 8.0)
            and sat <= _num(e.get("gray_saturation"), 14.0))
    tone = (bool(a.get("tone")) and purity >= _num(e.get("tone_purity"), 0.7)
            and _num(e.get("tone_freq_min"), 100.0) <= freq <= _num(e.get("tone_freq_max"), 12000.0)
            and _num(e.get("tone_dbfs_min"), -30.0) <= level <= _num(e.get("tone_dbfs_max"), -4.0)
            and flat <= _num(e.get("tone_flat_db"), 1.5)
            and lr <= _num(e.get("tone_lr_db"), 3.0))
    ok = bool(e.get("ignore_gray_tone", True)) and gray and tone
    return {"gray": gray, "tone": tone, "ok": ok,
            "luma": round(luma, 1), "pix_std": round(pix_std, 1), "sat": round(sat, 1),
            "tone_freq": round(freq, 1), "tone_level_db": round(level, 1)}


def evaluate(frame: Optional[dict], audio: Optional[dict], rules: Rules,
             has_region: str | None = None, signal_ok: bool = True,
             audio_available: bool = True, item_cfg: Optional[dict] = None,
             test_pattern: bool = False, excluded=(),
             logo_mode: str = "off") -> list[dict]:
    """측정값 → 확정된 이상 목록. 각 항목: {type, label, grade, sec, detail}

    item_cfg: 항목별 {enabled, grade, sec, alarm} — 설정 화면에서 저장한 기준.
    test_pattern: 그레이+톤 정상 패턴이면 영상 항목(블랙·프리즈·깨짐·자막·로고)을 제외한다.
    excluded: 이 채널에서 아예 보지 않기로 한 항목(설정 → 장애 기준 → 채널별 제외).
    logo_mode: 로고 검사 방식 — "off"(검사 안 함) · "check"(정상 판정) ·
        "warn"(시간대 밖 — 로고 없음이 있어도 경고(0등급)만 띄운다).
        로고는 프로그램 시간에만 나오므로 광고 시간에는 check를 쓰지 않는다.
    """
    items = merged_items(rules, item_cfg)
    skip = {str(t) for t in (excluded or ())}
    if test_pattern:
        skip |= set(VIDEO_ISSUES)

    def on(key: str) -> bool:
        c = items.get(key) or {}
        return bool(c.get("enabled", True)) and key not in skip

    def limit(key: str) -> float:
        return _num((items.get(key) or {}).get("sec"), 0.0)

    issues: list[dict] = []
    f = frame or {}
    a = audio or {}

    if not signal_ok:
        sec = float(f.get("nosignal_sec", 0.0))
        if on("nosignal") and sec >= limit("nosignal"):
            issues.append({"type": "nosignal", "sec": round(sec, 1)})
    else:
        if f.get("black") and on("black") and f.get("black_sec", 0) >= limit("black"):
            issues.append({"type": "black", "sec": round(f["black_sec"], 1)})
        elif f.get("freeze") and on("freeze") and f.get("freeze_sec", 0) >= limit("freeze"):
            issues.append({"type": "freeze", "sec": round(f["freeze_sec"], 1)})
        elif (f.get("artifact") and on("artifact")
              and f.get("artifact_sec", 0) >= limit("artifact")):
            issues.append({"type": "artifact", "sec": round(f["artifact_sec"], 1),
                           "detail": f"블록 경계 {f.get('art_ratio')}"})
        if (f.get("format_sec") is not None and float(f.get("format_sec") or 0) >= limit("format")
                and on("format") and f.get("format_change")):
            issues.append({"type": "format", "sec": round(float(f["format_sec"]), 1),
                           "detail": str(f.get("format_detail") or "")})
        if has_region and not issues and on(has_region) \
                and f.get("region_quiet_sec", 0) >= limit(has_region):
            issues.append({"type": has_region, "sec": round(f["region_quiet_sec"], 1)})
        # 로고 없음(v1.1.6) — 블랙·프리즈 등 다른 영상 이상이 이미 있으면 그 원인을
        # 먼저 본다(검은 화면에 로고가 없는 건 당연하므로 중복 판정하지 않는다).
        # 시간대 밖 "warn"이면 경고(0등급)만 띄운다.
        if logo_mode in ("check", "warn") and not issues and on("logo"):
            missing = float(f.get("logo_missing_sec") or 0)
            if missing >= limit("logo"):
                item = {"type": "logo", "sec": round(missing, 1),
                        "detail": f"로고 {missing:.0f}초째 안 보임"}
                if logo_mode == "warn":
                    item["force_grade"] = 0
                issues.append(item)

    if audio_available:
        if on("silence") and a.get("silence_sec", 0) >= limit("silence"):
            issues.append({"type": "silence", "sec": round(a.get("silence_sec", 0.0), 1)})
        if on("clip") and a.get("clip_sec", 0) > 0:
            issues.append({"type": "clip", "sec": round(a.get("clip_sec", 0.0), 1)})
        level_db = max(a.get("l_db", -120.0), a.get("r_db", -120.0))
        silent_now = a.get("silence_sec", 0) > 0 or level_db <= rules.silence_dbfs
        if on("loudness") and not silent_now and a.get("loud_dev_sec", 0) >= limit("loudness"):
            issues.append({"type": "loudness", "sec": round(a["loud_dev_sec"], 1),
                           "detail": f"{a.get('lufs')} LUFS"})

    for it in issues:
        meta = ISSUE_META.get(it["type"], {"label": it["type"], "grade": 2})
        cfg = items.get(it["type"]) or {}
        it["label"] = meta["label"]
        # force_grade: 시간대 밖 "warn"처럼 등급을 강제로 낮추는 경우(로고 시간대 밖 경고).
        forced = it.pop("force_grade", None)
        it["grade"] = int(forced) if forced is not None else int(cfg.get("grade", meta["grade"]))
    return issues


def status_of(issues: list[dict]) -> str:
    if any(i["grade"] == 1 for i in issues):
        return STATUS_FAULT
    if issues:
        return STATUS_WARN
    return STATUS_OK
