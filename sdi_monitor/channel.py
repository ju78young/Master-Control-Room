"""채널 수신 워커 — 영상 파일(향후 DeckLink) 1채널을 받아 분석·링버퍼·강제 장애를 담당.

실제 장비에서는 이 클래스의 수신부만 DeckLink SDK/FFmpeg decklink 입력으로 바꾸면 되고,
분석·판정·클립·알림은 그대로 쓴다. 시연에서는 MP4/MOV/MKV/TS 파일을 무한 반복한다.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Optional

import cv2
import numpy as np

from .analysis import AudioAnalyzer, FrameAnalyzer, Rules, evaluate, status_of
from .recorder import FrameRing

FAULT_KINDS = {
    "black": "블랙",
    "freeze": "프리즈",
    "nosignal": "무신호",
    "mute": "무음",
    "subtitle": "자막 정지",
    "clip": "클리핑",
}


class ChannelWorker(threading.Thread):
    def __init__(self, ch_cfg: dict, config) -> None:
        super().__init__(name=f"CH{ch_cfg['ch']}-video", daemon=True)
        self.ch = ch_cfg["ch"]
        self.cfg = ch_cfg
        self.config = config
        self.path = ch_cfg.get("source", "")
        self.mode = ch_cfg.get("mode", "file")
        self.device = ch_cfg.get("device", "")
        self.format_code = ch_cfg.get("format_code", "Hi59")

        rules = Rules.from_dict(config.rules())
        audio_rules = ch_cfg.get("audio", {})
        self.analyzer = FrameAnalyzer(rules, ch_cfg.get("subtitle_region"))
        self.audio_analyzer = AudioAnalyzer(
            rules,
            silence=audio_rules.get("silence", True),
            loudness=audio_rules.get("loudness", False),
            clip=audio_rules.get("clip", False),
        )
        self.rules = rules

        ring_sec = config.settings["alerts"]["clip_pre"] + config.settings["alerts"]["clip_post"] + 6
        self.ring = FrameRing(ring_sec)

        self.frame: Optional[np.ndarray] = None
        self.jpeg: Optional[bytes] = None
        self.jpeg_ts = 0.0
        self.last_frame_ts = 0.0
        self.frame_meas: dict = {}
        self.audio_meas: dict = {}
        self.issues: list[dict] = []
        self.status = "ok"
        self.signal_ok = True
        self.audio_available = False
        self.error = ""
        self.fps = 15.0
        self.position = 0.0
        self.stream_start = time.time()
        self.history: deque[tuple[float, float, float]] = deque(maxlen=2400)
        self.faults: set[str] = set()
        self._hold: Optional[np.ndarray] = None
        self._sub_patch: Optional[np.ndarray] = None
        self._sub_box: Optional[tuple[int, int, int, int]] = None
        self._stop = threading.Event()
        self._reload = threading.Event()
        self._audio_thread: Optional[threading.Thread] = None
        self._audio_gain = 1.0
        self._last_jpeg = 0.0
        self._last_analysis = 0.0
        self._last_history = 0.0
        self.stats: dict = {}

    # ---------- 제어 ----------
    def stop(self) -> None:
        self._stop.set()

    def reload(self, path: Optional[str] = None, mode: Optional[str] = None,
               device: Optional[str] = None, format_code: Optional[str] = None) -> None:
        if path is not None:
            self.path = path
        if mode is not None:
            self.mode = mode
        if device is not None:
            self.device = device
        if format_code is not None:
            self.format_code = format_code
        self._reload.set()

    def set_fault(self, kind: str, on: bool) -> None:
        if kind not in FAULT_KINDS:
            raise ValueError(f"알 수 없는 장애 종류: {kind}")
        if on:
            if kind == "subtitle" and self.frame is not None and self.cfg.get("subtitle_region"):
                h, w = self.frame.shape[:2]
                x, y, rw, rh = self.cfg["subtitle_region"]
                self._sub_box = (int(x * w), int(y * h), int(rw * w), int(rh * h))
                x0, y0, ww, hh = self._sub_box
                self._sub_patch = self.frame[y0:y0 + hh, x0:x0 + ww].copy()
            self.faults.add(kind)
        else:
            self.faults.discard(kind)
            if kind == "freeze":
                self._hold = None
            if kind == "subtitle":
                self._sub_patch = None
        if "mute" in self.faults:
            self._audio_gain = 0.0
        elif "clip" in self.faults:
            self._audio_gain = 24.0
        else:
            self._audio_gain = 1.0

    def clear_faults(self) -> None:
        for k in list(self.faults):
            self.set_fault(k, False)

    # ---------- 조회 ----------
    def jpeg_snapshot(self) -> tuple[float, Optional[bytes]]:
        return self.jpeg_ts, self.jpeg

    def snapshot_frame(self) -> Optional[np.ndarray]:
        return None if self.frame is None else self.frame.copy()

    def audio_history(self, since: float) -> list[tuple[float, float, float]]:
        return [h for h in self.history if h[0] >= since]

    # ---------- 실행 ----------
    def run(self) -> None:
        self._audio_thread = threading.Thread(target=self._audio_loop, name=f"CH{self.ch}-audio",
                                             daemon=True)
        self._audio_thread.start()
        self._video_loop()

    def join(self, timeout: float = 3.0) -> None:
        """종료 시 디코더를 정리한 뒤 스레드를 기다린다(맥·윈도우 종료 크래시 방지)."""
        end = time.time() + timeout
        for th in (self, self._audio_thread):
            if th and th.is_alive() and th is not threading.current_thread():
                th.join(max(0.1, end - time.time()))

    def _video_loop(self) -> None:
        while not self._stop.is_set():
            if self._reload.is_set():
                self._reload.clear()
                self.analyzer.reset()
                self.ring = FrameRing(self.ring.seconds)
                self._hold = None
            if self.mode == "decklink":
                self._decklink_loop()
                continue
            path = self.path
            if not path:
                self.error = "소스 없음"
                self.signal_ok = False
                time.sleep(0.5)
                continue
            cap = cv2.VideoCapture(path)
            if not cap.isOpened():
                self.error = "영상 파일을 열 수 없습니다"
                self.signal_ok = False
                time.sleep(2.0)
                continue
            self.error = ""
            fps = cap.get(cv2.CAP_PROP_FPS) or 15.0
            if not (1 < fps <= 120):
                fps = 15.0
            self.fps = float(fps)
            self.stream_start = time.time()
            self.position = 0.0
            next_t = time.monotonic()
            try:
                while not self._stop.is_set() and not self._reload.is_set():
                    ok, frame = cap.read()
                    if not ok:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        self.stream_start = time.time()
                        self.position = 0.0
                        ok, frame = cap.read()
                        if not ok:
                            self.signal_ok = False
                            self.error = "프레임 읽기 실패"
                            time.sleep(0.5)
                            continue
                    self.signal_ok = True
                    self.error = ""
                    now = time.monotonic()
                    if next_t > now:
                        time.sleep(min(next_t - now, 0.25))
                    next_t += 1.0 / self.fps
                    if next_t < now - 0.5:
                        next_t = now + 1.0 / self.fps
                    self.position += 1.0 / self.fps
                    self._process(frame, time.time())
            except Exception as exc:  # 수신 스레드는 어떤 경우에도 죽지 않는다
                self.error = f"수신 오류: {exc}"[:120]
                time.sleep(1.0)
            finally:
                cap.release()

    def _placeholder(self, line1: str, line2: str = "") -> None:
        """입력이 없을 때 화면에 띄우는 안내 프레임."""
        img = np.full((360, 640, 3), 14, np.uint8)
        cv2.putText(img, line1, (28, 160), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (90, 160, 220), 2)
        if line2:
            cv2.putText(img, line2, (28, 205), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (140, 160, 180), 1)
        cv2.putText(img, "INPUT: decklink", (28, 250), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                    (110, 120, 135), 1)
        self.frame = img
        self.jpeg = cv2.imencode(".jpg", img)[1].tobytes()
        self.jpeg_ts = time.time()
        self.signal_ok = False
        self.audio_available = False
        self.frame_meas = {"nosignal_sec": 99.0}
        self.issues = evaluate(self.frame_meas, self.audio_meas, self.rules,
                               has_region=None, signal_ok=False, audio_available=False)
        self.status = "fault"
        time.sleep(0.5)

    # ---------- DeckLink 실신호 ----------
    def _decklink_loop(self) -> None:
        """Blackmagic DeckLink SDI 1채널 수신 (맥미니 + DeckLink Quad 2)."""
        from .decklink import DeckLinkLive
        from .sysenv import find_ffmpeg

        if not self.device:
            self.error = "DeckLink 장치 미지정 — 설정 → 입력에서 장치를 고르세요"
            self._placeholder("DECKLINK DEVICE NOT SET", "settings > input")
            return
        dls = self.config.settings.get("decklink", {})
        ffmpeg = find_ffmpeg(dls.get("ffmpeg_path", ""))
        if not ffmpeg:
            self.error = "FFmpeg 없음 — 설정 → 입력에서 경로 지정"
            self._placeholder("FFMPEG NOT FOUND", "install ffmpeg with decklink")
            time.sleep(2)
            return
        live = DeckLinkLive(
            self.device, self.format_code, on_video=self._on_dl_video,
            on_audio=self._on_dl_audio,
            width=int(dls.get("width", 640)), height=int(dls.get("height", 360)),
            fps=float(dls.get("fps", 15)), ffmpeg_path=ffmpeg,
        )
        if not live.start():
            self.error = live.error or "DeckLink 시작 실패"
            self._placeholder("DECKLINK START FAILED", self.error[:48])
            time.sleep(2)
            return
        self.error = ""
        while not self._stop.is_set() and not self._reload.is_set():
            if not live.alive():
                self.error = live.error or "DeckLink 수신 끊김"
                self.signal_ok = False
                break
            time.sleep(0.25)
        live.stop()
        self.audio_available = False
        if not self._stop.is_set():
            time.sleep(0.5)

    def _on_dl_video(self, img: np.ndarray) -> None:
        self.signal_ok = True
        self.error = ""
        self._process(img, time.time())

    def _on_dl_audio(self, block: np.ndarray) -> None:
        self.audio_available = True
        self.audio_meas = self.audio_analyzer.push(block, time.time())

    def _process(self, frame: np.ndarray, ts: float) -> None:
        # --- 강제 장애 주입 ---
        if "nosignal" in self.faults:
            self.signal_ok = False
        elif "black" in self.faults:
            frame = np.zeros_like(frame)
        if "freeze" in self.faults:
            if self._hold is None:
                self._hold = frame.copy()
            frame = self._hold
        if "subtitle" in self.faults and self._sub_patch is not None and self._sub_box:
            x0, y0, ww, hh = self._sub_box
            try:
                frame[y0:y0 + hh, x0:x0 + ww] = self._sub_patch
            except Exception:
                pass

        self.frame = frame
        if ts - self._last_jpeg >= 1.0 / max(self.config.settings["alerts"].get("video_fps", 7), 1):
            q = int(self.config.settings["alerts"].get("jpeg_quality", 70))
            ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), q])
            if ok:
                self.jpeg = buf.tobytes()
                self.jpeg_ts = ts
                self.ring.add(ts, self.jpeg)
            self._last_jpeg = ts

        if ts - self._last_analysis >= 1.0 / self.rules.analyze_fps:
            if self.signal_ok:
                self.frame_meas = self.analyzer.update(frame, ts)
            self._last_analysis = ts
            if ts - self._last_history >= 0.5 and self.audio_meas.get("l_db", -120) > -119:
                self.history.append((ts, self.audio_meas.get("l_db", -120),
                                     self.audio_meas.get("r_db", -120)))
                self._last_history = ts
            self._refresh_issues()

    def _refresh_issues(self) -> None:
        region_kind = "subtitle" if self.cfg.get("subtitle_region") else None
        self.issues = evaluate(self.frame_meas, self.audio_meas, self.rules,
                               has_region=region_kind, signal_ok=self.signal_ok,
                               audio_available=self.audio_available)
        if not self.signal_ok and not any(i["type"] == "nosignal" for i in self.issues):
            # 신호 소실 1초 미만: 상태만 미리 표시하지 않고 곧 확정된다
            pass
        self.status = status_of(self.issues)

    # ---------- 오디오 ----------
    def _audio_loop(self) -> None:
        try:
            import av
        except Exception as exc:
            self.audio_available = False
            self.error = f"오디오 디코더 없음: {exc}"[:100]
            return
        while not self._stop.is_set():
            path = self.path
            if self.mode == "decklink" or not path:
                self.audio_available = False
                time.sleep(0.5)
                continue
            try:
                container = av.open(path)
            except Exception:
                self.audio_available = False
                time.sleep(2.0)
                continue
            if not container.streams.audio:
                self.audio_available = False
                container.close()
                time.sleep(2.0)
                continue
            stream = container.streams.audio[0]
            resampler = av.AudioResampler(format="fltp", layout="stereo", rate=48000)
            self.audio_available = True
            t0 = time.monotonic()
            consumed = 0
            try:
                while not self._stop.is_set() and not self._reload.is_set():
                    for decoded in container.decode(stream):
                        if self._stop.is_set() or self._reload.is_set():
                            break
                        for rf in resampler.resample(decoded):
                            arr = rf.to_ndarray()
                            if arr.ndim == 1:
                                arr = np.stack([arr, arr], axis=0)
                            block = np.ascontiguousarray(arr.T, dtype=np.float32)
                            target = t0 + consumed / 48000.0
                            now = time.monotonic()
                            if target > now:
                                time.sleep(min(target - now, 0.2))
                            consumed += block.shape[0]
                            gain = self._audio_gain
                            if gain != 1.0:
                                block = np.clip(block * gain, -1.0, 1.0)
                            self.audio_meas = self.audio_analyzer.push(block, time.time())
                    if self._stop.is_set() or self._reload.is_set():
                        break
                    container.seek(0)
                    t0 = time.monotonic()
                    consumed = 0
            except Exception:
                time.sleep(0.5)
            finally:
                try:
                    container.close()
                except Exception:
                    pass
