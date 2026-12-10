"""증거 저장 — 20초 링 버퍼 클립, 스냅샷, 라우드니스 그래프.

계획서 X장: 장애 전 10초 ~ 후 10초 클립(MP4), 오디오 파형·라우드니스 그래프(PNG),
일일 리포트. 링 버퍼는 채널별로 초당 7프레임 JPEG를 들고 있다가 장애가 확정되면
그 구간을 그대로 MP4로 엮는다(별도 캡처 장치 불필요).
"""
from __future__ import annotations

import bisect
import time
from collections import deque
from pathlib import Path
from typing import Iterable, Optional

import cv2
import numpy as np


class FrameRing:
    """최근 N초 JPEG 프레임 링 버퍼.

    v1.1.4 — 시간 상한에 바이트 상한을 더했다. 고화질 원본(1080p·30fps,
    장당 약 83KB) 모드에서는 26초만 쌓아도 채널당 약 65MB·8채널 약 520MB까지
    갔는데, 상한(기본 40MB)을 두면 오래된 JPEG부터 버려 메모리가 고정된다.
    클립은 7fps로 엮으므로 링에는 7fps까지만 쌓는다(채널이 그 속도로 넣는다).
    """

    DEFAULT_MAX_BYTES = 40 * 1024 * 1024

    def __init__(self, seconds: float = 22.0, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        self.seconds = seconds
        self.max_bytes = max(1, int(max_bytes))
        self.items: deque[tuple[float, bytes]] = deque()
        self._bytes = 0

    @property
    def bytes_used(self) -> int:
        return self._bytes

    def add(self, ts: float, jpeg: bytes) -> None:
        self.items.append((ts, jpeg))
        self._bytes += len(jpeg)
        self.trim(ts)

    def trim(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        while self.items and (now - self.items[0][0] > self.seconds
                              or self._bytes > self.max_bytes):
            _ts, old = self.items.popleft()
            self._bytes = max(0, self._bytes - len(old))

    def between(self, t0: float, t1: float) -> list[tuple[float, bytes]]:
        return [(ts, jpg) for ts, jpg in self.items if t0 <= ts <= t1]

    def latest(self) -> Optional[bytes]:
        return self.items[-1][1] if self.items else None

    def __len__(self) -> int:
        return len(self.items)


def save_snapshot(jpeg: bytes, path: Path) -> bool:
    if not jpeg:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(jpeg)
    return True


def write_clip(frames: Iterable[tuple[float, bytes]], path: Path, fps: float = 7.0,
               duration: Optional[float] = None) -> Optional[Path]:
    """(ts, jpeg) 목록 → MP4.

    duration을 주면 그 길이가 되도록 프레임을 고르게 채운다(수신이 잠깐 밀려
    프레임이 성길 때도 "장애 전 10초 ~ 후 10초" 길이를 지킨다). 실패하면 None.
    """
    frames = sorted(frames, key=lambda f: f[0])
    if not frames:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    first = cv2.imdecode(np.frombuffer(frames[0][1], np.uint8), cv2.IMREAD_COLOR)
    if first is None:
        return None
    h, w = first.shape[:2]
    span = max(frames[-1][0] - frames[0][0], 0.5)
    out_fps = max(3.0, min(15.0, fps))
    total = int(round((duration if duration else span) * out_fps))
    total = max(1, min(total, 900))
    times = [f[0] for f in frames]
    for fourcc_name in ("mp4v", "avc1"):
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*fourcc_name), out_fps, (w, h))
        if not writer.isOpened():
            continue
        try:
            for i in range(total):
                t = times[0] + i / out_fps
                j = bisect.bisect_left(times, t)
                j = min(max(j, 0), len(frames) - 1)
                if j > 0 and abs(times[j - 1] - t) <= abs(times[j] - t):
                    j -= 1
                img = cv2.imdecode(np.frombuffer(frames[j][1], np.uint8), cv2.IMREAD_COLOR)
                if img is None:
                    continue
                if img.shape[:2] != (h, w):
                    img = cv2.resize(img, (w, h))
                writer.write(img)
        finally:
            writer.release()
        if path.exists() and path.stat().st_size > 1000:
            return path
    return None


def loudness_graph(history: list[tuple[float, float, float]], path: Path,
                   title: str, marks: Optional[list[tuple[float, str]]] = None) -> Optional[Path]:
    """(ts, l_db, r_db) 이력 → 라우드니스/레벨 그래프 PNG."""
    if not history:
        return None
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib import font_manager
    except Exception as exc:
        try:
            from .config import LOG_DIR
            with (LOG_DIR / "graph_error.log").open("a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {exc!r}\n")
        except Exception:
            pass
        return None

    font = None
    from .sysenv import korean_font_candidates
    for cand in korean_font_candidates():
        try:
            if Path(cand).exists():
                font = font_manager.FontProperties(fname=cand)
                break
        except Exception:
            font = None

    path.parent.mkdir(parents=True, exist_ok=True)
    t0 = history[0][0]
    xs = [h[0] - t0 for h in history]
    fig, ax = plt.subplots(figsize=(6.4, 2.4), dpi=120)
    ax.plot(xs, [h[1] for h in history], lw=1.2, color="#3ddc84", label="L")
    ax.plot(xs, [h[2] for h in history], lw=1.2, color="#61beff", label="R")
    ax.axhline(-50, ls="--", lw=0.8, color="#ff4d4f")
    ax.set_ylim(-70, 0)
    ax.set_xlim(0, max(xs[-1], 1))
    ax.set_ylabel("dBFS", fontproperties=font)
    ax.set_xlabel("초 (장애 시점 기준)", fontproperties=font)
    ax.set_title(title, fontproperties=font, fontsize=10)
    ax.grid(alpha=0.25)
    ax.legend(loc="lower right", fontsize=7, prop=font)
    for mk_t, mk_label in (marks or []):
        ax.axvline(mk_t - t0, color="#ff4d4f", lw=1.0, alpha=0.8)
        ax.text(mk_t - t0, -8, mk_label, color="#ff4d4f", fontsize=7,
                fontproperties=font, rotation=90, va="top")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return path


def warm_up() -> None:
    """matplotlib 첫 호출(수 초)을 시작 시점에 미리 끝내 둔다."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig = plt.figure(figsize=(1, 1))
        plt.close(fig)
    except Exception:
        pass
