"""실시간 오디오 감청 — 채널 수신 스레드가 만든 PCM을 화면(WebSocket)으로 흘려보낸다.

영상은 `/ws/video` 한 줄로 8채널 JPEG를 다중화하지만, 소리는 사람이 듣는 것이라 채널
하나씩 따로 보낸다(`/ws/audio/{ch}`). 수신 스레드는 구독자가 있을 때만 PCM을 만들어
큐에 넣고, 화면이 느리면 오래된 블록을 버려 지연이 쌓이지 않게 한다.

형식: 48kHz · 16bit · 스테레오 인터리브(L,R,L,R…) — 브라우저가 그대로 AudioBuffer로
바꿔 재생할 수 있는 모양이다. 받는 쪽은 WebSocket 첫 메시지로 이 형식을 먼저 받는다.
"""
from __future__ import annotations

import queue
import threading

import numpy as np

SAMPLE_RATE = 48000
CHANNELS = 2

# 구독자 큐 길이 — 20ms 블록 기준 약 120ms. 넘치면 가장 오래된 것을 버려 지연을 줄인다.
QUEUE_BLOCKS = 6


def to_pcm16(block: np.ndarray) -> bytes:
    """(N, 2) float32 [-1, 1] → 인터리브 int16 바이트. 모양이 다르면 맞춰 준다."""
    arr = np.asarray(block, dtype=np.float32)
    if arr.ndim == 1:
        arr = np.stack([arr, arr], axis=1)
    if arr.ndim != 2:
        raise ValueError("오디오 블록은 1·2차원 배열이어야 합니다")
    if arr.shape[1] == 1:
        arr = np.repeat(arr, 2, axis=1)
    elif arr.shape[1] > 2:
        arr = arr[:, :2]
    pcm = np.clip(arr, -1.0, 1.0) * 32767.0
    return np.ascontiguousarray(pcm.astype(np.int16)).tobytes()


class AudioHub:
    """한 채널의 실시간 오디오 구독소 — 화면이 붙었을 때만 복사·전송한다."""

    def __init__(self, sample_rate: int = SAMPLE_RATE, channels: int = CHANNELS,
                 max_blocks: int = QUEUE_BLOCKS) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self.max_blocks = max_blocks
        self._subs: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self.blocks = 0
        self.bytes = 0

    # ---- 구독 ----
    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=self.max_blocks)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    def has_subscribers(self) -> bool:
        with self._lock:
            return bool(self._subs)

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    # ---- 발행 ----
    def publish(self, pcm: bytes) -> None:
        if not pcm:
            return
        with self._lock:
            subs = list(self._subs)
            self.blocks += 1
            self.bytes += len(pcm)
        for q in subs:
            try:
                q.put_nowait(pcm)
            except queue.Full:
                # 화면이 밀렸다 — 가장 오래된 블록을 버리고 최신을 넣는다(지연 억제).
                try:
                    q.get_nowait()
                    q.put_nowait(pcm)
                except (queue.Empty, queue.Full):
                    pass

    def publish_block(self, block: np.ndarray) -> None:
        if not self.has_subscribers():
            return
        try:
            self.publish(to_pcm16(block))
        except Exception:                                    # noqa: BLE001 — 감청은 감시를 방해하지 않는다
            pass
