"""채널 수신 워커 — 영상 파일(향후 DeckLink) 1채널을 받아 분석·링버퍼·강제 장애를 담당.

실제 장비에서는 이 클래스의 수신부만 DeckLink SDK/FFmpeg decklink 입력으로 바꾸면 되고,
분석·판정·클립·알림은 그대로 쓴다. 시연에서는 MP4/MOV/MKV/TS 파일을 무한 반복한다.
"""
from __future__ import annotations

import os
import queue
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from typing import Optional

import cv2
import numpy as np

from .analysis import (AudioAnalyzer, FrameAnalyzer, Rules, evaluate, gray_tone_state,
                       status_of)
from . import gpu, sources
from .audio import AudioHub
from .config import PREVIEW_PROFILES, PREVIEW_PROFILE_DEFAULT, STORAGE
from .logo import LogoDetector, logo_mode_for
from .recorder import FrameRing

# v1.1.18 — 화면이 <video>로 직접 보고 있을 때 서버가 유지하는 최소 작업량.
#   화면 품질은 브라우저가 원본으로 그리므로, 서버는 장애 판정에 필요한 만큼만 돈다.
# v1.2.0 — 그 최소치를 320×180·2fps로 더 낮췄다(색변환·축소·JPEG·분석이 8분의 1).
#   블랙·프리즈·무신호·깨짐 판정은 초 단위 지속 시간으로 서고, 20초 클립도 2fps로 남는다.
HSV_LIGHT_JPEG_FPS = 2.0       # JPEG는 1초에 2장(폴백·20초 클립·상태 확인용)
HSV_LIGHT_ANALYZE_FPS = 2.0    # 장애 판정도 1초에 2번이면 충분하다
# v1.2.0 — 화면(웹) 접속자가 0명일 때: 아무도 받지 않는 프리뷰 JPEG를 굽지 않는다.
#   클립·스냅샷용으로 1초 2장만 남기고, 1명이라도 붙으면 곧바로 정상 속도로 돌아간다.
IDLE_JPEG_FPS = 2.0
LOGO_CHECK_HEIGHT = 360        # 저해상도 판정 모드에서도 로고 검사는 360p로(참조 로고가 더 커지지 않게)

FAULT_KINDS = {
    "black": "블랙",
    "freeze": "프리즈",
    "nosignal": "무신호",
    "mute": "무음",
    "subtitle": "자막 정지",
    "logo": "로고 없음",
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
        self.origin = ch_cfg.get("origin", "") or ""
        self.kind = ch_cfg.get("kind") or ("decklink" if self.mode == "decklink" else "file")
        self.port_no = int(ch_cfg.get("port_no") or self.ch)

        rules = Rules.from_dict(config.rules())
        audio_rules = ch_cfg.get("audio", {})
        self.analyzer = FrameAnalyzer(rules, ch_cfg.get("subtitle_region"))
        self.audio_analyzer = AudioAnalyzer(
            rules,
            silence=audio_rules.get("silence", True),
            loudness=audio_rules.get("loudness", False),
            clip=audio_rules.get("clip", False),
        )
        # v1.1.6 — 로고 검출기. 채널별 로고 설정(켬·판정 시간·검사 시간대)을 읽는다.
        self.logo_cfg = dict(ch_cfg.get("logo") or {})
        self.logo_detector = LogoDetector(self.ch, STORAGE.logos, STORAGE.models,
                                          self.logo_cfg)
        self.logo_mode = "off"        # 지금 로고 검사 방식(off·check·warn)
        self.logo_epg: dict = {}      # EPG 판단 결과(프로그램 중인지·소스·제목)
        self.rules = rules
        # v1.1.2 — 항목별 기준·등급과 채널별 제외는 설정에서 바로 읽는다(저장 즉시 apply_settings).
        self.issue_cfg = config.issue_items()
        self.ch_exclude = list(config.channel_rules(self.ch).get("exclude") or [])
        # v1.1.17 — 화면이 <video>로 직접 보고 있는 동안의 낮은 감시 모드
        # (이 값들은 _read_profile()보다 먼저 있어야 한다 — 그 함수가 이 값을 본다)
        self._html5_seen = 0.0         # 마지막으로 '보고 있다'는 신호를 받은 시각
        self._html5_checked = 0.0      # 마지막으로 만료를 확인한 시각
        # v1.2.0 — 이 채널 화면을 받아 가는 곳 수(웹 접속자·MJPEG 구독자).
        #   0명이면 아무도 보지 않는 프리뷰 JPEG를 굽지 않는다(엔진·서버가 알려 준다).
        self._viewers = 0
        self._mjpeg_clients = 0
        self._demand_lock = threading.Lock()
        self._hw_off = False           # GPU 가속이 실제로 실패해 CPU로 내려갔는지
        self.lip_note = ""             # 립싱크 상태 한 줄(화면·보고용)
        # v1.1.3 — 감시 화면 화질·부하 모드(프리뷰 최대 높이·목표 fps)
        self._profile = self._read_profile()
        self.test_pattern = False
        self.gray_tone: dict = {}
        # 포맷(해상도·프레임레이트) 변경 감지 — 첫 프레임 포맷을 기준으로 잡는다.
        self._fmt_ref: Optional[tuple] = None
        self._fmt_since: Optional[float] = None
        self._fmt_detail = ""

        ring_sec = config.settings["alerts"]["clip_pre"] + config.settings["alerts"]["clip_post"] + 6
        # v1.1.4 — 링버퍼 바이트 상한(기본 40MB): 고화질 모드 메모리 고정(P2).
        self.ring = FrameRing(ring_sec)
        self._last_ring = 0.0               # 링에는 클립용 7fps까지만 쌓는다(P2)

        self.frame: Optional[np.ndarray] = None
        self.jpeg: Optional[bytes] = None
        self.jpeg_ts = 0.0
        self.last_frame_ts = 0.0
        self.last_frame_at = 0.0          # 벽시계 — 프레임 미수신 시간(nosignal_sec)의 기준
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
        self._fault_started: dict[str, float] = {}
        # 데모용 신호 강제 끊김 — 실제 케이블이 빠진 것처럼 프레임·소리를 모두 멈춘다.
        # faults에 nosignal을 넣어 판정·이력·알람([시험]) 파이프라인을 그대로 탄다.
        self.demo_cut = False
        self._frames_ok = False           # 수신 루프가 마지막으로 프레임을 받았는지
        self._watchdog_dead = False       # 수신 스레드 정지(감시 공백)
        self._watchdog_since = 0.0
        self._started_at = time.time()
        self._rx_started_at = self._started_at   # 수신 시작 시각(첫 프레임 전 기본 기준)
        self._issue_lock = threading.Lock()
        self._hold: Optional[np.ndarray] = None
        self._sub_patch: Optional[np.ndarray] = None
        self._sub_box: Optional[tuple[int, int, int, int]] = None
        # 확대 화면의 실시간 오디오 — 구독자가 붙었을 때만 PCM을 만든다.
        self.audio_hub = AudioHub()
        self._stop_evt = threading.Event()   # Thread._stop()와 이름이 겹치면 join()이 깨진다
        # 소스 전환 — 영상·오디오 스레드가 각자의 신호를 보고 따로 새 입력을 연다.
        # (하나의 Event를 영상 스레드가 먼저 지우면 오디오는 새 소스를 못 본다)
        self._reload_video = threading.Event()
        self._reload_audio = threading.Event()
        self._gen = 0
        self._video_gen = 0
        self._audio_gen = 0
        self._audio_path = ""
        self._reresolve_cooldown = 20.0     # 만료된 스트림 주소를 다시 해석하는 최소 간격(초)
        self._last_reresolve = 0.0
        self._reconnect_delay = 1.0         # 끊긴 스트림 재연걸 대기(초)
        self._audio_thread: Optional[threading.Thread] = None
        self._audio_gain = 1.0
        self._unified_failed = False   # v1.1.4 — 통합 디코딩 실패 시 기존 이중 디코딩으로 폴백(P1)
        # v1.1.16 — 원격 스트림: cv2가 못 열면 앱 내장 FFmpeg 파이프로 받는다(맥에서 https 무신호).
        self._prefer_pipe = False      # 한 번 파이프로 성공하면 이 소스는 계속 파이프로 돈다
        self._pipe_proc: Optional[subprocess.Popen] = None
        self._pipe_err = ""            # FFmpeg가 남긴 마지막 오류 줄(화면 표시용)
        self._open_timeout = 8.0       # 원격 주소 열기 제한 시간(초) — 매달리면 FFmpeg 파이프로 넘어간다
        self._jpeg_due = 0.0           # 다음 프리뷰 JPEG 예정 시각
        self._last_analysis = 0.0
        self._last_history = 0.0
        self.stats: dict = {"frames": 0, "skipped": 0, "jpeg": 0, "analysis": 0,
                            "resized": 0}
        self._profile_gen = 0

    # ---------- 감시 화질·부하 모드(v1.1.3) ----------
    def _read_profile(self) -> dict:
        """설정의 화질 모드 → 워커가 쓰는 한 벌(최대 높이·fps·JPEG 품질).

        v1.1.17 — 화면이 <video>로 직접(GPU) 재생 중이면 장애 판정에 필요한 만큼만
        낮춘다. v1.2.0부터는 320×180·2fps. 그동안 서버는 사실상 CPU를 쓰지 않고,
        화면 품질은 브라우저가 원본으로 그린다.
        """
        try:
            base = dict(self.config.preview_profile_spec())
        except Exception:                     # 설정 객체가 단순한 시험용일 때
            base = dict(PREVIEW_PROFILES[PREVIEW_PROFILE_DEFAULT])
        if self.html5_active():
            return self.analysis_profile(base)
        return base

    @staticmethod
    def analysis_profile(base: dict) -> dict:
        """<video> 재생 중 서버가 쓰는 낮은 모드 — 장애 판정에 충분한 최소치.

        v1.2.0 — **320×180·2fps**. 브라우저가 GPU로 원본을 그리고 있으므로 서버는
        판정에 필요한 만큼만 본다(색변환·축소·JPEG·분석이 8분의 1). 화면에 보이는
        화질은 그대로이고, 20초 클립은 링 버퍼에 2fps로 남아 장애 증거로 충분하다.
        """
        try:
            q = int(base.get("quality") or 65)
        except (TypeError, ValueError):
            q = 65
        return {"key": base.get("key", "low"),
                "label": f"{base.get('label', '저부하')} · 영상 직접 재생",
                "short": "180p", "height": 180, "width": 320,
                "fps": HSV_LIGHT_JPEG_FPS, "quality": min(45, q), "html5": True,
                "desc": "브라우저가 GPU로 원본을 재생하는 동안 서버는 320×180·2fps로 판정만 합니다"}

    def html5_active(self, now: Optional[float] = None) -> bool:
        """화면이 <video>로 이 채널을 보고 있는가 — 45초 신호가 없으면 저절로 꺼진다.

        화면은 20초마다 살아 있다고 알린다. 탭을 닫거나 영상 재생이 실패해
        신호가 끊기면 45초 뒤 원래 화질 모드로 돌아간다(감시는 그동안 계속).
        """
        now = time.time() if now is None else now
        return bool(self._html5_seen) and (now - self._html5_seen) < 45.0

    def set_html5(self, on: bool) -> dict:
        """화면의 '지금 <video>로 보고 있다' 신호 — 감시 모드를 바로 바꾼다."""
        self._html5_seen = time.time() if on else 0.0
        self._html5_checked = time.time()
        self.lip_note = ("브라우저 직접 재생 — 영상·소리가 함께 와서 립싱크가 맞습니다"
                         if on else "")
        self.apply_html5_profile()
        prof = self._profile or {}
        return {"html5": bool(on), "fps": prof.get("fps"), "height": prof.get("height"),
                "quality": prof.get("quality"), "label": prof.get("label", "")}

    def apply_html5_profile(self) -> dict:
        """감시 모드 재계산 — 소스를 다시 열지 않고 건너뛰기 수·JPEG 크기만 바꾼다."""
        self._profile = self._read_profile()
        self._profile_gen += 1                # 파일 루프가 건너뛰기 수를 다시 계산한다
        self._jpeg_due = 0.0                  # 새 모드로 곧바로 한 장 내보낸다
        return dict(self._profile)

    def apply_preview_profile(self) -> dict:
        """화질 모드 변경 — 소스를 다시 열지 않고 바로 갈아 끼운다(480p↔1080p)."""
        self._profile = self._read_profile()
        self._profile_gen += 1                # 파일 루프가 건너뛰기 수를 다시 계산한다
        self._jpeg_due = 0.0                  # 새 모드로 곧바로 한 장 내보낸다
        if self.mode == "decklink" or self._prefer_pipe:
            # DeckLink·FFmpeg 파이프는 출력 크기를 열 때 정한다 — 새 모드 규격으로 다시 연다.
            self._reload_video.set()
        return dict(self._profile)

    # ---------- 프리뷰 수요(v1.2.0) ----------
    #   "이 채널 화면을 지금 누군가 받아 가는가"를 세어, 아무도 없을 때는 JPEG 인코딩을
    #   쉬게 한다. 감시(장애 판정·클립)는 그대로 돌므로 알람은 예전과 똑같이 온다.
    def set_video_viewers(self, n: int) -> None:
        """웹 화면(/ws/video) 접속자 수를 알린다(엔진이 전체 접속자 수를 나눠 준다).

        0 → 1로 바뀌면 다음 프레임을 곧바로 내보내 끊긴 화면이 생기지 않게 한다.
        """
        try:
            n = max(0, int(n))
        except (TypeError, ValueError):
            return
        with self._demand_lock:
            before, self._viewers = self._viewers, n
        if before == 0 and n > 0:
            self._jpeg_due = 0.0          # 기다리지 않고 바로 한 장

    def mjpeg_connected(self) -> None:
        """MJPEG(/stream/{ch}.mjpg) 구독 시작 — 폴백도 프리뷰가 필요하다."""
        with self._demand_lock:
            self._mjpeg_clients += 1
        self._jpeg_due = 0.0

    def mjpeg_disconnected(self) -> None:
        with self._demand_lock:
            self._mjpeg_clients = max(0, self._mjpeg_clients - 1)

    def preview_needed(self) -> bool:
        """지금 이 채널의 프리뷰 JPEG를 누군가 받아 가는가(웹 화면·MJPEG 폴백)."""
        with self._demand_lock:
            return self._viewers > 0 or self._mjpeg_clients > 0

    def viewer_counts(self) -> dict:
        with self._demand_lock:
            return {"viewers": self._viewers, "mjpeg": self._mjpeg_clients,
                    "needed": self._viewers > 0 or self._mjpeg_clients > 0}

    # ---------- 제어 ----------
    def stop(self) -> None:
        self._stop_evt.set()

    def reload(self, path: Optional[str] = None, mode: Optional[str] = None,
               device: Optional[str] = None, format_code: Optional[str] = None,
               origin: Optional[str] = None, kind: Optional[str] = None) -> None:
        """소스·입력 변경 — 영상·오디오 스레드 모두에게 알린다."""
        if path is not None and path != self.path:
            # 주소가 바뀌면 받는 방법도 다시 고른다(cv2 먼저 → 실패하면 FFmpeg 파이프).
            self._prefer_pipe = False
            self._pipe_err = ""
            self.stats.pop("cv2_reopens", None)
        if path is not None:
            self.path = path
        if mode is not None:
            self.mode = mode
        if device is not None:
            self.device = device
        if format_code is not None:
            self.format_code = format_code
        if origin is not None:
            self.origin = origin
        if kind is not None:
            self.kind = kind
        self._gen += 1
        self._reset_signal_clock()
        self._reload_video.set()
        self._reload_audio.set()

    def _reset_signal_clock(self) -> None:
        """전환 직후 신호 시계를 새로 시작한다 — 새 입력이 늦게 열려도 가짜 무신호를 내지 않는다."""
        self.last_frame_at = 0.0
        self.last_frame_ts = 0.0
        self._rx_started_at = time.time()
        self._frames_ok = False
        self._watchdog_dead = False
        self.error = ""
        # 포맷 변경 감지 기준 — 새 입력으로 바꾸면 그 입력의 첫 포맷을 기준으로 다시 잡는다.
        self._fmt_ref: Optional[tuple] = None
        self._fmt_since: Optional[float] = None
        self._fmt_detail = ""
        self.frame_meas = {}
        self.audio_meas = {}
        self._refresh_issues()

    def apply_settings(self) -> None:
        """설정 화면에서 저장한 장애 기준·제외 규칙을 실행 중인 워커에 바로 반영한다.

        소스를 다시 열지 않고 임계값·지속 시간·등급만 갈아 끼운다(감시가 끊기지 않는다).
        """
        self.rules = Rules.from_dict(self.config.rules())
        self.analyzer.rules = self.rules
        self.audio_analyzer.rules = self.rules
        self.issue_cfg = self.config.issue_items()
        self.ch_exclude = list(self.config.channel_rules(self.ch).get("exclude") or [])
        self._profile = self._read_profile()
        self.apply_logo_settings()
        self._refresh_issues()

    def apply_logo_settings(self) -> dict:
        """로고 설정 저장 직후 — 실행 중인 워커에 바로 반영한다(소스 재연결 없음)."""
        try:
            self.logo_cfg = dict(self.config.logo_config(self.ch))
        except Exception:                                  # 시험용 단순 설정 객체
            pass
        try:
            self.logo_detector.set_config(self.logo_cfg)
        except Exception:                                  # noqa: BLE001 — 검출기만 조용히
            pass
        self._refresh_issues()
        return dict(self.logo_cfg)

    def _reset_after_switch(self) -> None:
        """영상 스레드가 전환을 받았을 때 — 분석기·링버퍼·화면을 버리고 새 입력으로 시작."""
        self.analyzer.reset()
        self.logo_detector.reset()
        self.ring = FrameRing(self.ring.seconds, max_bytes=self.ring.max_bytes)
        self._hold = None
        self._sub_patch = None
        self.frame = None
        self.jpeg = None
        self.jpeg_ts = 0.0
        self.fps = 15.0
        self.position = 0.0
        self.stream_start = time.time()
        self._reset_signal_clock()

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
            if kind not in self.faults:
                self._fault_started[kind] = time.time()
            self.faults.add(kind)
        else:
            self.faults.discard(kind)
            self._fault_started.pop(kind, None)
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
        # v1.1.6 — 로고 강제 주입(시험): 켜면 로고가 없는 것으로 본다.
        self.logo_detector.set_forced_missing("logo" in self.faults)
        self._refresh_issues()

    def clear_faults(self) -> None:
        for k in list(self.faults):
            self.set_fault(k, False)
        if self.demo_cut:
            self.set_demo_cut(False)

    # ---------- 데모: 신호 강제 끊김 ----------
    def set_demo_cut(self, on: bool) -> None:
        """신호를 실제로 끊긴 것처럼 만든다(테스트용).

        켜면: 프레임 처리·JPEG·소리 게시를 모두 멈춘다 → last_frame_at이 멈춰
        `nosignal_sec`(기본 1초) 뒤 1등급 무신호로 확정되고, 엔진이 장애를 열어
        판정→계통도→텔레그램([시험])까지 같은 흐름을 탄다.
        끄면: 신호 시계를 새로 시작해 즉시 복구로 돌아온다.
        """
        on = bool(on)
        if on == self.demo_cut and (("nosignal" in self.faults) == on):
            return
        self.demo_cut = on
        if on:
            self.set_fault("nosignal", True)
        else:
            self.set_fault("nosignal", False)
            self._reset_signal_clock()
        self._refresh_issues()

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
        """종료 시 디코더를 정리한 뒤 스레드를 기다린다(맥·윈도우 종료 크래시 방지).

        남은 시간이 없으면 기다리지 않는다 — 여러 채널을 하나의 예산으로 내릴 때
        채널마다 최소 대기(0.1초)가 더해져 종료가 늘어지지 않게 한다.
        """
        end = time.time() + timeout
        # self.join()을 부르면 오버라이드된 이 함수로 다시 들어와 무한 재귀가 된다.
        remain = end - time.time()
        if remain > 0 and self.is_alive() and self is not threading.current_thread():
            threading.Thread.join(self, remain)
        th = self._audio_thread
        remain = end - time.time()
        if remain > 0 and th and th.is_alive() and th is not threading.current_thread():
            th.join(remain)

    def _sleep_or_stop(self, seconds: float) -> None:
        """종료·소스 전환에 바로 반응하는 짧은 대기."""
        end = time.time() + seconds
        while (not self._stop_evt.is_set() and not self._reload_video.is_set()
               and time.time() < end):
            time.sleep(0.05)

    def _retry_remote_source(self) -> bool:
        """스트림이 끊기거나 주소가 만료되면 저장해 둔 origin(페이지 주소)으로 다시 해석한다."""
        origin = (self.origin or "").strip()
        if not origin or not sources.is_page_url(origin):
            return False
        now = time.time()
        if now - self._last_reresolve < self._reresolve_cooldown:
            return False
        self._last_reresolve = now
        try:
            direct, _title = sources.resolve_page_url(origin)
        except Exception as exc:      # yt-dlp 없음·접속 실패 등
            self.error = f"주소 재해석 실패: {exc}"[:160]
            return False
        if not direct:
            return False
        self.path = direct
        self.cfg["source"] = direct
        self._reset_signal_clock()
        return True

    def _video_loop(self) -> None:
        while not self._stop_evt.is_set():
            if self._reload_video.is_set():
                self._reload_video.clear()
                self._video_gen = self._gen
                self._reset_after_switch()
            if self.mode == "decklink":
                self._decklink_loop()
                continue
            # v1.1.4 — 로컬 파일은 PyAV 하나로 영상+오디오를 함께 디코딩한다(P1).
            # 안 되면(라이브러리 없음·열기 실패) 기존 cv2+PyAV 이중 디코딩으로 폴백한다.
            if self._use_unified_source() and not self._unified_failed:
                if self._av_loop():
                    continue
                self._unified_failed = True
            self._file_loop()

    def _use_unified_source(self) -> bool:
        """통합 디코딩 대상인지 — 로컬 파일만. 원격 스트림은 기존 경로 그대로."""
        return bool(self.mode == "file" and self.path
                    and not sources.is_remote(self.path)
                    and os.path.isfile(self.path))

    def _av_loop(self) -> bool:
        """로컬 파일의 영상+오디오를 PyAV 컨테이너 하나로 함께 디코딩한다(P1).

        지금까지는 영상(cv2.VideoCapture)과 오디오(PyAV av.open)가 같은 파일을
        각각 처음부터 끝까지 디코딩했다(8채널이면 디코더 16개). 하나로 합치면
        파일 모드 디코딩이 절반으로 줄고, 영상·오디오 위치도 항상 함께 간다.
        끝까지 돌면 처음으로 되돌리고, 멈춤·전환 신호를 받으면 True로 돌아간다.
        쓸 수 없으면 False — 부르는 쪽이 기존 cv2 경로로 간다.
        """
        try:
            import av
        except Exception:
            return False
        path = self.path
        if not path or sources.is_remote(path) or not os.path.isfile(path):
            return False
        try:
            container = av.open(path)
        except Exception:
            return False
        try:
            vstream = next((s for s in container.streams.video), None)
            if vstream is None:
                return False
            astream = next((s for s in container.streams.audio), None)
            try:
                fps = float(vstream.average_rate) if vstream.average_rate else 15.0
            except Exception:
                fps = 15.0
            if not (1 < fps <= 120):
                fps = 15.0
            self.fps = float(fps)
            self.error = ""
            resampler = None
            if astream is not None:
                try:
                    resampler = av.AudioResampler(format="fltp", layout="stereo", rate=48000)
                except Exception:
                    resampler = None
                self.audio_available = True
            else:
                self.audio_available = False
            self._audio_path = path
            skip = self._skip_frames()
            step = (skip + 1) / self.fps
            keep_every = skip + 1
            self.stats["skipped_frames"] = skip
            self.stats["target_fps"] = round(1.0 / step, 2)
            self.stats["unified_av"] = True
            self.stream_start = time.time()
            self.position = 0.0
            self.lip_note = "한 파일에서 영상·소리를 함께 읽음(동기)"
            next_t = time.monotonic()
            vcount = 0
            gen = self._profile_gen
            while not self._stop_evt.is_set() and not self._reload_video.is_set():
                if self._profile_gen != gen:
                    gen = self._profile_gen
                    skip = self._skip_frames()
                    step = (skip + 1) / self.fps
                    keep_every = skip + 1
                    self.stats["skipped_frames"] = skip
                    self.stats["target_fps"] = round(1.0 / step, 2)
                try:
                    streams = [vstream] + ([astream] if astream is not None else [])
                    for packet in container.demux(*streams):
                        if self._stop_evt.is_set() or self._reload_video.is_set():
                            break
                        for frame in packet.decode():
                            if self._stop_evt.is_set() or self._reload_video.is_set():
                                break
                            if isinstance(frame, av.VideoFrame):
                                vcount += 1
                                if vcount % keep_every != 0:
                                    self.stats["skipped"] = int(self.stats.get("skipped", 0)) + 1
                                    continue
                                img = frame.to_ndarray(format="bgr24")
                                now = time.monotonic()
                                if next_t > now:
                                    time.sleep(min(next_t - now, 0.25))
                                next_t += step
                                if next_t < now - 0.5:
                                    next_t = now + step
                                self.position += step
                                self._frames_ok = True
                                self.error = ""
                                self._process(img, time.time())
                            elif isinstance(frame, av.AudioFrame):
                                if self.demo_cut:
                                    self.audio_available = False
                                    continue
                                if resampler is None:
                                    continue
                                for rf in resampler.resample(frame):
                                    arr = rf.to_ndarray()
                                    if arr.ndim == 1:
                                        arr = np.stack([arr, arr], axis=0)
                                    block = np.ascontiguousarray(arr.T, dtype=np.float32)
                                    gain = self._audio_gain
                                    if gain != 1.0:
                                        block = np.clip(block * gain, -1.0, 1.0)
                                    self.audio_hub.publish_block(block)
                                    self.audio_meas = self.audio_analyzer.push(block, time.time())
                except av.AVError:
                    # 손상된 패킷 등은 건너뛰고 계속 간다.
                    continue
                except Exception:
                    return False
                # 파일 끝 — 처음으로 되돌린다(무한 반복).
                try:
                    container.seek(0)
                except Exception:
                    return False
                self.stream_start = time.time()
                self.position = 0.0
                vcount = 0
                next_t = time.monotonic()
            return True
        finally:
            try:
                container.close()
            except Exception:
                pass

    def _file_loop(self) -> None:
        """한 번의 연결 수명 — 파일은 끝까지 돌면 처음으로, 스트림은 끊기면 새로 연결."""
        path = self.path
        if not path:
            self.error = "소스 없음"
            self._frames_ok = False
            self._sleep_or_stop(0.5)
            return
        remote = sources.is_remote(path)
        if remote and self._prefer_pipe:
            # 지난번에 cv2가 이 주소를 못 열어 FFmpeg 파이프로 성공했다 — 바로 그 길로 간다.
            self._remote_pipe_loop(path)
            return
        cap = self._open_capture_bounded(path) if remote else self._open_capture(path)
        if cap is None or not cap.isOpened():
            self._frames_ok = False
            if remote:
                # v1.1.16 — 맥(.app)에서 https·HLS를 OpenCV가 못 여는 경우가 있어
                # 앱 내장 FFmpeg로 한 번 더 받아 본다(인증서·프로토콜을 그대로 씀).
                self.error = "스트림에 연결할 수 없습니다 — FFmpeg로 다시 시도합니다"
                self._prefer_pipe = True
                self._remote_pipe_loop(path)
                return
            self.error = "영상 파일을 열 수 없습니다"
            self._sleep_or_stop(2.0)
            return
        self.error = ""
        fps = cap.get(cv2.CAP_PROP_FPS) or 15.0
        if not (1 < fps <= 120):
            fps = 15.0
        self.fps = float(fps)
        # v1.1.3 — 원본 fps가 모드 목표보다 높으면 매 프레임을 풀 디코딩/전송하지 않는다.
        # 남는 프레임은 grab()으로 건너뛰고 필요한 시점만 read()하므로 1배속 재생은 그대로다.
        skip = self._skip_frames()
        step = (skip + 1) / self.fps
        self.stats["skipped_frames"] = skip
        self.stats["target_fps"] = round(1.0 / step, 2)
        self.stream_start = time.time()
        self.position = 0.0
        next_t = time.monotonic()
        fails = 0
        gen = self._profile_gen
        try:
            while not self._stop_evt.is_set() and not self._reload_video.is_set():
                if self._profile_gen != gen:
                    # 실행 중 모드가 바뀌면 건너뛰기 수를 다시 계산한다(1배속은 그대로).
                    gen = self._profile_gen
                    skip = self._skip_frames()
                    step = (skip + 1) / self.fps
                    self.stats["skipped_frames"] = skip
                    self.stats["target_fps"] = round(1.0 / step, 2)
                ok, frame = self._read_frame(cap, skip)
                if not ok:
                    fails += 1
                    if remote:
                        # 끊긴 연결을 그대로 다시 읽지 않는다 — 닫고 새로 연다.
                        self._frames_ok = False
                        if fails >= 3:
                            # 열렸는데 첫 프레임도 못 받았다면 OpenCV의 네트워크 디코딩이
                            # 이 주소를 감당하지 못하는 경우다. 한 번은 다시 연결해 보고
                            # (기존 동작), 그래도 안 되면 FFmpeg 파이프로 넘긴다(v1.1.16).
                            if not self.last_frame_at:
                                reopens = int(self.stats.get("cv2_reopens", 0))
                                if reopens >= 1:
                                    self._prefer_pipe = True
                                    self.error = "스트림에서 첫 프레임을 받지 못했습니다 — FFmpeg로 다시 시도합니다"
                                else:
                                    self.stats["cv2_reopens"] = reopens + 1
                                    self.error = "스트림 끊김 — 다시 연결합니다"
                            else:
                                self.error = "스트림 끊김 — 다시 연결합니다"
                            break
                        self._sleep_or_stop(0.2)
                        continue
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    self.stream_start = time.time()
                    self.position = 0.0
                    ok, frame = cap.read()
                    if not ok:
                        self._frames_ok = False
                        self.error = "프레임 읽기 실패"
                        self._sleep_or_stop(0.5)
                        continue
                fails = 0
                self._frames_ok = True
                self.error = ""
                now = time.monotonic()
                if next_t > now:
                    time.sleep(min(next_t - now, 0.25))
                next_t += step
                if next_t < now - 0.5:
                    next_t = now + step
                self.position += step
                self._process(frame, time.time())
        except Exception as exc:  # 수신 스레드는 어떤 경우에도 죽지 않는다
            self.error = f"수신 오류: {exc}"[:120]
            self._sleep_or_stop(1.0)
        finally:
            cap.release()
        if remote and not self._stop_evt.is_set() and not self._reload_video.is_set():
            self._retry_remote_source()
            self._sleep_or_stop(self._reconnect_delay)

    # ---------- 원격 스트림을 FFmpeg 파이프로 받기 (v1.1.16) ----------
    def hwaccel(self) -> str:
        """이 컴퓨터에서 검증된 GPU 가속 이름(없으면 "") — v1.1.17.

        `gpu.detect()`는 한 번만 프로브하고 디스크에 기억하므로 호출은 싸다.
        실제 디코딩이 실패해 CPU로 내려갔으면(_hw_off) 더 쓰지 않는다.
        """
        if getattr(self, "_hw_off", False):
            return ""
        try:
            ffmpeg = (self.config.settings.get("decklink") or {}).get("ffmpeg_path", "")
        except Exception:                                    # noqa: BLE001 — 시험용 설정 객체
            ffmpeg = ""
        try:
            got = gpu.detect(ffmpeg)
        except Exception:                                    # noqa: BLE001
            return ""
        return str(got.get("backend") or "")

    def gpu_label(self) -> str:
        """화면·상태에 보여 줄 한 줄 — `GPU 자동 (VideoToolbox)` / `CPU`."""
        backend = self.hwaccel()
        if not backend and getattr(self, "_hw_off", False):
            return "CPU (GPU 디코딩 실패로 내려감)"
        return gpu.label_for(backend)

    def build_pipe_cmd(self, path: str, ffmpeg: str, width: int, height: int,
                       fps: float) -> list[str]:
        """원격 스트림 → rawvideo(bgr24) 파이프 명령.

        화면비는 살리고 남는 부분은 검은 여백으로 채운다(pad) — 늘리지 않는다.
        `-rw_timeout`은 연결이 멈춰도 영원히 매달리지 않게 한다(마이크로초).
        v1.1.17 — 검증된 GPU 가속이 있으면 디코딩을 그래픽카드로 넘긴다.
        """
        vf = (f"fps={fps:g},scale={width}:{height}:force_original_aspect_ratio=decrease,"
              f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2")
        return [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                "-rw_timeout", "15000000",
                *gpu.input_args(self.hwaccel()),
                "-i", path, "-map", "0:v:0", "-an", "-vf", vf,
                "-pix_fmt", "bgr24", "-c:v", "rawvideo", "-f", "rawvideo", "pipe:1"]

    def _remote_pipe_loop(self, path: str) -> None:
        """OpenCV가 열지 못한 원격 주소를 앱 내장 FFmpeg 파이프로 받는다(v1.1.16).

        맥(macOS) `.app`에서는 OpenCV가 들고 있는 FFmpeg의 HTTPS 인증서 경로가 없어
        https·HLS 주소가 그대로 실패했다(윈도우는 윈도우 인증서 저장소를 써서 됐다).
        앱에 묶인 FFmpeg는 `SSL_CERT_FILE`(certifi)을 그대로 읽으므로, 여기서 한 번
        더 받으면 같은 주소가 그대로 나온다. 실패하면 이유를 `self.error`에 남긴다 —
        화면에서 "왜 무신호인지"를 볼 수 있게.
        """
        from .sysenv import find_ffmpeg, spawn_kwargs

        try:
            from .certs import configure as _configure_certs

            _configure_certs()
        except Exception:                                    # noqa: BLE001 — 인증서 없이도 시도는 한다
            pass
        try:
            ffmpeg = find_ffmpeg((self.config.settings.get("decklink") or {}).get("ffmpeg_path", ""))
        except Exception:                                    # noqa: BLE001
            ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self.error = "FFmpeg를 찾지 못해 스트림을 열 수 없습니다"
            self._frames_ok = False
            self._sleep_or_stop(self._reconnect_delay)
            return
        prof = self._profile or PREVIEW_PROFILES[PREVIEW_PROFILE_DEFAULT]
        try:
            height = int(prof.get("height") or 480)
            fps = float(prof.get("fps") or 15.0)
        except (TypeError, ValueError):
            height, fps = 480, 15.0
        height = max(2, height - height % 2)
        width = max(2, int(round(height * 16 / 9 / 2.0)) * 2)
        cmd = self.build_pipe_cmd(path, ffmpeg, width, height, fps)
        self._pipe_err = ""
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    bufsize=0, **spawn_kwargs())
        except Exception as exc:                             # noqa: BLE001
            self.error = f"FFmpeg를 실행하지 못했습니다: {exc}"[:160]
            self._frames_ok = False
            self._sleep_or_stop(self._reconnect_delay)
            return
        self._pipe_proc = proc
        frame_bytes = width * height * 3
        box: "queue.Queue" = queue.Queue(maxsize=2)

        def _drain_err() -> None:
            if not proc.stderr:
                return
            try:
                for raw in iter(proc.stderr.readline, b""):
                    line = raw.decode("utf-8", "ignore").strip()
                    if line:
                        self._pipe_err = line[:300]
            except Exception:                                # noqa: BLE001
                pass

        def _read_frames() -> None:
            """파이프에서 정확히 한 프레임씩(고정 크기) 읽어 최신 것만 남긴다."""
            if not proc.stdout:
                return
            try:
                while not self._stop_evt.is_set() and not self._reload_video.is_set():
                    buf = bytearray()
                    while len(buf) < frame_bytes:
                        chunk = proc.stdout.read(frame_bytes - len(buf))
                        if not chunk:
                            return
                        buf += chunk
                    img = np.frombuffer(bytes(buf), np.uint8).reshape(height, width, 3)
                    try:
                        box.put_nowait(img)
                    except queue.Full:
                        try:
                            box.get_nowait()          # 느린 화면이면 오래된 것 버리고 최신만
                        except queue.Empty:
                            pass
                        try:
                            box.put_nowait(img)
                        except queue.Full:
                            pass
            except Exception:                                # noqa: BLE001
                return

        err_thread = threading.Thread(target=_drain_err, name=f"CH{self.ch}-pipe-stderr", daemon=True)
        err_thread.start()
        reader = threading.Thread(target=_read_frames, name=f"CH{self.ch}-pipe-video", daemon=True)
        reader.start()
        self.fps = float(fps)
        self.stats["ffmpeg_pipe"] = 1
        self.stats["pipe_size"] = f"{width}x{height}"
        got = 0
        try:
            while not self._stop_evt.is_set() and not self._reload_video.is_set():
                try:
                    frame = box.get(timeout=0.25)
                except queue.Empty:
                    if proc.poll() is not None and not reader.is_alive():
                        break
                    continue
                got += 1
                if got == 1:
                    # 첫 프레임이 왔다 — 연결 단계에서 남은 안내문(‘다시 시도합니다’)을 지운다.
                    self.error = ""
                    self._watchdog_dead = False
                self.stats["pipe_frames"] = got
                self._process(frame, time.time())
        finally:
            rc = proc.poll()                     # 0이면 파일 끝(깨끗한 종료)
            try:
                proc.kill()
            except Exception:                                # noqa: BLE001
                pass
            try:
                proc.wait(timeout=1.0)
            except Exception:                                # noqa: BLE001
                pass
            self._pipe_proc = None
            if not self._stop_evt.is_set() and not self._reload_video.is_set():
                # 끊겼거나 열지 못했다 — 이유를 남기고 조금 뒤 다시 시도한다.
                # (FFmpeg가 남긴 마지막 줄이 도착할 시간을 잠깐 준다 — 원인 표시용)
                for th in (reader, err_thread):
                    if th.is_alive():
                        th.join(0.3)
                reason = sources.explain_error(self._pipe_err) if self._pipe_err else ""
                if got:
                    # 파일 끝처럼 깨끗하게 끝났으면 이유를 붙이지 않는다(되돌려 재생만).
                    if rc == 0 and not self._pipe_err:
                        self.error = ""
                    else:
                        self.error = "스트림 끊김 — 다시 연결합니다" + (f" ({reason})" if reason else "")
                else:
                    self._prefer_pipe = False          # 다음에는 cv2부터 다시 시도
                    self.error = ("스트림을 열지 못했습니다" + (f" — {reason}" if reason else ""))[:300]
                    if self.hwaccel():
                        # GPU 디코딩으로 첫 프레임도 못 받았다 — 이유는 그대로 두고 CPU로 한 번 더.
                        self._hw_off = True
                        self.stats["hw_fallback"] = int(self.stats.get("hw_fallback", 0)) + 1
                        self.error = (self.error + " (GPU 디코딩 실패 → CPU로 다시 시도)")[:320]
                    self._retry_remote_source()
                self._sleep_or_stop(self._reconnect_delay)

    # ---------- 프레임 건너뛰기· 프리뷰 축소 (v1.1.3) ----------
    def _skip_frames(self) -> int:
        """원본 fps 대비 모드 목표 fps만큼 건너뛸 프레임 수.

        60fps 원본 · 15fps 모드 → 매 표본마다 3개 grab 후 1개 read(1/4 디코딩·전송).
        목표가 원본보다 높거나 같으면 0 — 지금까지와 똑같이 모든 프레임을 처리한다.
        """
        prof = self._profile or PREVIEW_PROFILES[PREVIEW_PROFILE_DEFAULT]
        try:
            target = float(prof.get("fps") or 0)
            src = float(self.fps or 0)
        except (TypeError, ValueError):
            return 0
        if target <= 0 or src <= target * 1.1:
            return 0
        return max(0, int(round(src / target)) - 1)

    def _open_capture(self, path: str):
        """v1.1.4 — 하드웨어 가속을 먼저 시도하고 안 되면 일반 열기로 폴백한다(P6).

        플랫폼·OpenCV 빌드에 따라 가속이 안 될 수 있어, 실패해도 감시는
        그대로 돈다. v1.1.17 — 어느 가속으로 열렸는지 `stats["hw_accel"]`에 남긴다.
        """
        try:
            cap = cv2.VideoCapture(path, cv2.CAP_FFMPEG,
                                   [cv2.CAP_PROP_HW_ACCELERATION,
                                    cv2.VIDEO_ACCELERATION_ANY])
            if cap.isOpened():
                label = "any"
                try:
                    label = int(cap.get(cv2.CAP_PROP_HW_ACCELERATION)) or "any"
                except Exception:                            # noqa: BLE001
                    pass
                self.stats["hw_accel"] = label
                return cap
            cap.release()
        except Exception:
            pass
        self.stats["hw_accel"] = False
        return cv2.VideoCapture(path)

    def _open_capture_bounded(self, path: str):
        """원격 주소 열기에 시간 제한을 둔다(v1.1.16).

        맥에서 OpenCV가 네트워크 주소에서 응답 없이 오래 매달리는 경우가 있다.
        그대로 기다리면 화면에는 이유 없이 ‘무신호’만 남는다. 정해진 시간 안에
        열리지 않으면 포기하고 FFmpeg 파이프로 넘긴다.
        """
        box: dict = {}
        abandoned = threading.Event()

        def run() -> None:
            try:
                cap = self._open_capture(path)
            except Exception as exc:                             # noqa: BLE001
                box["err"] = exc
                return
            if abandoned.is_set():
                try:
                    cap.release()
                except Exception:                                # noqa: BLE001
                    pass
                return
            box["cap"] = cap

        th = threading.Thread(target=run, name=f"CH{self.ch}-open", daemon=True)
        th.start()
        th.join(max(0.5, float(self._open_timeout)))
        if th.is_alive():
            abandoned.set()
            self.stats["open_timeout"] = 1
            self.error = "주소 연결이 지연되어 FFmpeg로 다시 시도합니다"
            return None
        return box.get("cap")

    def _read_frame(self, cap, skip: int) -> tuple[bool, Optional[np.ndarray]]:
        """필요한 프레임만 꺼낸다 — 사이 프레임은 grab()으로 버린다(디코딩만, 색변환·복사 없음)."""
        for _ in range(max(0, int(skip))):
            if not cap.grab():
                return False, None
            self.stats["skipped"] = int(self.stats.get("skipped", 0)) + 1
        ok, frame = cap.read()
        return bool(ok), frame

    def _preview_frame(self, frame: np.ndarray) -> np.ndarray:
        """프리뷰(감시 화면)용 축소 — 모드 최대 높이보다 큰 프레임만 비율 유지로 줄인다.

        원본 프레임(self.frame·분석의 블록 측정)은 그대로 두므로, 480p로 보여도
        입력 포맷(해상도·fps)이 바뀐 것으로 오탐하지 않는다.
        """
        prof = self._profile or PREVIEW_PROFILES[PREVIEW_PROFILE_DEFAULT]
        try:
            max_h = int(prof.get("height") or 0)
        except (TypeError, ValueError):
            max_h = 0
        h, w = frame.shape[:2]
        if max_h <= 0 or h <= max_h:
            return frame
        nw = max(2, int(round(w * max_h / float(h) / 2.0)) * 2)
        self.stats["resized"] = int(self.stats.get("resized", 0)) + 1
        # INTER_AREA는 품질이 좋지만 1080p→480p에서 LINEAR의 9배쯤 든다. 감시 화면은
        # 8채널을 초당 15~30장 보내는 쪽이 목적이므로 빠른 보간을 쓴다(v1.1.3).
        return cv2.resize(frame, (nw, max_h), interpolation=cv2.INTER_LINEAR)

    def _logo_frame(self, frame: np.ndarray) -> np.ndarray:
        """로고 검사 전용 360p 프레임 (v1.2.0).

        판정 해상도를 320×180으로 낮춰도 참조 로고(최대 320px)가 화면보다 커져
        "로고 없음"을 오판하지 않도록, 로고 검사에만 360p 프레임을 따로 만든다.
        로고 검사는 1초에 한 번만 실제로 돌므로 이 축소는 부담이 되지 않는다.
        """
        h, w = frame.shape[:2]
        if h <= LOGO_CHECK_HEIGHT:
            return frame
        nw = max(2, int(round(w * LOGO_CHECK_HEIGHT / float(h) / 2.0)) * 2)
        return cv2.resize(frame, (nw, LOGO_CHECK_HEIGHT), interpolation=cv2.INTER_LINEAR)

    def _placeholder(self, line1: str, line2: str = "") -> None:
        """입력이 없을 때 화면에 띄우는 안내 프레임(수신 영상이 아님)."""
        img = np.full((360, 640, 3), 14, np.uint8)
        cv2.putText(img, line1, (28, 160), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (90, 160, 220), 2)
        if line2:
            cv2.putText(img, line2, (28, 205), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (140, 160, 180), 1)
        cv2.putText(img, "INPUT: decklink", (28, 250), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                    (110, 120, 135), 1)
        self.frame = img
        self.jpeg = cv2.imencode(".jpg", img)[1].tobytes()
        self.jpeg_ts = time.time()
        self._frames_ok = False
        self.audio_available = False
        self._refresh_issues()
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
        # v1.1.3 — 화질 모드가 설정된 출력(640×360)보다 낮으면 그 높이로 미리 줄여 받는다
        # (ffmpeg 단에서 줄이면 디코딩·전송 부하가 그만큼 줄어든다).
        dl_w = int(dls.get("width", 640) or 640)
        dl_h = int(dls.get("height", 360) or 360)
        dl_fps = float(dls.get("fps", 15) or 15)
        prof = self._profile or PREVIEW_PROFILES[PREVIEW_PROFILE_DEFAULT]
        if dl_h > int(prof.get("height") or dl_h):
            dl_h = int(prof["height"])
            dl_w = max(2, int(round(dl_h * 16 / 9 / 2.0)) * 2)
        dl_fps = min(dl_fps, float(prof.get("fps") or dl_fps)) if dl_fps > 0 else 15.0
        live = DeckLinkLive(
            self.device, self.format_code, on_video=self._on_dl_video,
            on_audio=self._on_dl_audio,
            width=dl_w, height=dl_h,
            fps=dl_fps, ffmpeg_path=ffmpeg,
        )
        if not live.start():
            self.error = live.error or "DeckLink 시작 실패"
            self._placeholder("DECKLINK START FAILED", self.error[:48])
            time.sleep(2)
            return
        self.error = ""
        while not self._stop_evt.is_set() and not self._reload_video.is_set():
            if not live.alive():
                self.error = live.error or "DeckLink 수신 끊김"
                self._frames_ok = False
                break
            time.sleep(0.25)
        live.stop()
        self.audio_available = False
        if not self._stop_evt.is_set():
            time.sleep(0.5)

    def _on_dl_video(self, img: np.ndarray) -> None:
        self._frames_ok = True
        self.error = ""
        self._process(img, time.time())

    def _on_dl_audio(self, block: np.ndarray) -> None:
        self.audio_available = True
        self.audio_hub.publish_block(block)
        self.audio_meas = self.audio_analyzer.push(block, time.time())

    def _process(self, frame: np.ndarray, ts: float) -> None:
        # --- 데모: 신호 강제 끊김 — 새 프레임을 받아도 처리하지 않는다(케이블 분리와 같은 상태) ---
        if self.demo_cut:
            self._frames_ok = False
            self.error = "데모 — 신호 강제 끊김(시험)"
            return

        # --- 수신 확인(무신호 판정의 기준) ---
        self.last_frame_at = ts
        self._frames_ok = True
        if self._watchdog_dead:
            self._watchdog_dead = False
            self.error = ""

        # --- 포맷(해상도·프레임레이트) 변경 ---
        fmt = (int(frame.shape[0]), int(frame.shape[1]), round(float(self.fps), 1))
        if self._fmt_ref is None:
            self._fmt_ref = fmt
        elif fmt != self._fmt_ref:
            if self._fmt_since is None:
                self._fmt_since = ts
                self._fmt_detail = (f"{self._fmt_ref[1]}×{self._fmt_ref[0]} "
                                    f"{self._fmt_ref[2]:g}fps → {fmt[1]}×{fmt[0]} {fmt[2]:g}fps")
        else:
            self._fmt_since = None
            self._fmt_detail = ""

        # --- 강제 장애 주입 ---
        forced_nosignal = "nosignal" in self.faults
        if "black" in self.faults:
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
        self.stats["frames"] = int(self.stats.get("frames", 0)) + 1
        # 프리뷰(감시 화면) 프레임 — 모드 최대 높이로만 줄이고, 포맷 기준·분석은 원본대로 둔다.
        prof = self._profile or PREVIEW_PROFILES[PREVIEW_PROFILE_DEFAULT]
        try:
            preview_fps = float(prof.get("fps") or 15)
        except (TypeError, ValueError):
            preview_fps = 15.0
        # v1.1.18 — 화면이 <video>로 이 채널을 보고 있으면 서버가 만드는 JPEG는
        #   초당 몇 장이면 충분하다(화면은 브라우저가 원본으로 그리고, 이 JPEG는
        #   폴백·클립·상태 확인용이다). v1.2.0 — 2fps까지 낮췄다.
        light = self.html5_active(ts)
        if light:
            preview_fps = min(preview_fps, HSV_LIGHT_JPEG_FPS)
            self.stats["html5_light"] = 1
        else:
            self.stats.pop("html5_light", None)
        # v1.2.0 — 화면(웹) 접속자도 MJPEG 폴백도 없는 채널은 받아 갈 사람이 없다.
        #   인코딩은 1초 2장으로 줄이고(클립·스냅샷용), 1명이라도 붙는 즉시 정상 속도로 돌아간다.
        if (not light) and not self.preview_needed():
            preview_fps = min(preview_fps, IDLE_JPEG_FPS)
            self.stats["idle_preview"] = 1
        else:
            self.stats.pop("idle_preview", None)
        # 간격을 딱 맞춰 비교하면 도착 시각이 몇 ms만 일러도 한 장을 통째로 거른다
        # (15fps 입력이 9~10fps가 됐다). 예정 시각 기준 + 1/4 간격 여유로 잰다.
        interval = 1.0 / max(preview_fps, 1.0)
        due_jpeg = ts >= self._jpeg_due - interval * 0.25

        # v1.1.18 — 화면이 <video>로 보고 있는 동안에는 판정 주기도 조금 낮춘다(색변환·분석 부하 감소).
        try:
            analyze_fps = float(getattr(self.rules, "analyze_fps", 5.0) or 5.0)
        except (TypeError, ValueError):
            analyze_fps = 5.0
        if light:
            analyze_fps = min(analyze_fps, HSV_LIGHT_ANALYZE_FPS)
        due_analysis = (ts - self._last_analysis) >= 1.0 / analyze_fps

        # v1.2.0 — 축소는 "정말 필요할 때만" 한다. 전에는 매 프레임(초당 15~30번)
        #   1080p→480p 축소를 하고 JPEG를 안 만드는 프레임에서도 그 비용을 냈다.
        preview = None
        if due_jpeg or (due_analysis and not forced_nosignal):
            preview = self._preview_frame(frame)

        if due_jpeg and preview is not None:
            self._jpeg_due = max(self._jpeg_due + interval, ts + interval * 0.5)
            try:
                q = int(prof.get("quality") or self.config.settings["alerts"].get("jpeg_quality", 70))
            except (TypeError, ValueError):
                q = 70
            ok, buf = cv2.imencode(".jpg", preview, [int(cv2.IMWRITE_JPEG_QUALITY), q])
            if ok:
                self.jpeg = buf.tobytes()
                self.jpeg_ts = ts
                # v1.1.4 — 링에는 클립용 7fps까지만 쌓는다. 고화질 모드(30fps)에서는
                # 26초 링이 780장에서 182장으로 줄고, 바이트 상한과 함께 메모리가 고정된다.
                if ts - self._last_ring >= 1.0 / 7.0:
                    self.ring.add(ts, self.jpeg)
                    self._last_ring = ts
                self.stats["jpeg"] = int(self.stats.get("jpeg", 0)) + 1

        if due_analysis:
            # v1.1.17 — 화면이 <video>로 보고 있다는 신호가 끊기면(탭을 닫음·재생 실패)
            # 1초 안에 원래 화질 모드로 돌아간다. 감시는 그동안에도 계속된다.
            if ts - self._html5_checked >= 1.0:
                self._html5_checked = ts
                if self._html5_seen and not self.html5_active(ts):
                    self._html5_seen = 0.0
                    self.apply_html5_profile()
            # 강제 무신호 중에는 화면만 유지하고 화면 분석은 하지 않는다.
            if not forced_nosignal:
                pframe = preview if preview is not None else frame
                # 축소된 프리뷰로 판정하되, 블록 깨짐(8×8 경계)은 원본 해상도에서 잰다.
                self.frame_meas = self.analyzer.update(pframe, ts, native=frame)
                # v1.1.6 — 로고 검출(1초에 한 번만 실제 검사, 그 사이에는 직전 값).
                # v1.2.0 — 판정 해상도가 180p면 참조 로고보다 화면이 작아질 수 있어,
                #   로고 검사만 360p로 따로 줄여서 본다.
                logo_frame = pframe
                if light and int(prof.get("height") or 0) < LOGO_CHECK_HEIGHT:
                    try:
                        if self.logo_detector.configured:
                            logo_frame = self._logo_frame(frame)
                    except Exception:                              # noqa: BLE001 — 로고 없이 계속
                        logo_frame = pframe
                self.frame_meas.update(self.logo_detector.update(logo_frame, ts))
                self.stats["analysis"] = int(self.stats.get("analysis", 0)) + 1
            self._last_analysis = ts
            if ts - self._last_history >= 0.5 and self.audio_meas.get("l_db", -120) > -119:
                self.history.append((ts, self.audio_meas.get("l_db", -120),
                                     self.audio_meas.get("r_db", -120)))
                self._last_history = ts
            self._refresh_issues()

    # ---------- 무신호·감시 공백 ----------
    def input_status(self, now: Optional[float] = None) -> dict:
        """입력 상태 — 연결 중 / 수신 중 / 끊김 / 오류(사유).

        화면의 입력 탭과 멀티뷰어가 채널별로 같은 값을 보여 준다.
        """
        now = time.time() if now is None else now
        if self.mode == "decklink" and not (self.device or "").strip():
            return {"state": "error", "text": "오류", "detail": "DeckLink 장치 미지정"}
        if self.mode != "decklink" and not (self.path or "").strip():
            return {"state": "error", "text": "오류", "detail": "소스 없음"}
        if self.demo_cut:
            return {"state": "stalled", "text": "끊김", "detail": "데모 — 신호 강제 끊김(시험)"}
        if self._watchdog_dead:
            return {"state": "stalled", "text": "끊김", "detail": "수신 스레드 정지"}
        if self.error:
            recent = bool(self.last_frame_at and now - self.last_frame_at < 2.0)
            return {"state": "stalled" if recent else "error",
                    "text": "끊김" if recent else "오류", "detail": self.error}
        if self.last_frame_at:
            age = max(0.0, now - self.last_frame_at)
            if age < 2.0:
                return {"state": "receiving", "text": "수신 중",
                        "detail": f"{self.fps:.0f}fps"}
            return {"state": "stalled", "text": "끊김",
                    "detail": f"{age:.0f}초째 프레임 없음"}
        grace = float(getattr(self.rules, "startup_grace_sec", 5.0))
        if now - self._rx_started_at < grace:
            return {"state": "connecting", "text": "연결 중", "detail": "입력 여는 중"}
        return {"state": "stalled", "text": "끊김", "detail": "프레임 없음"}

    def audio_status(self) -> dict:
        """확대 화면·API가 보는 오디오 상태 — 형식과 구독자 수까지."""
        return {"available": bool(self.audio_available),
                "sample_rate": self.audio_hub.sample_rate,
                "channels": self.audio_hub.channels,
                "subscribers": self.audio_hub.subscriber_count(),
                "blocks": self.audio_hub.blocks}

    def nosignal_seconds(self, now: Optional[float] = None) -> float:
        """프레임 미수신 경과 시간. 강제 무신호·감시 공백은 그 시점부터 잰다.

        한 번도 프레임을 받지 못한 상태(입력 시작 직후)는 최대 startup_grace_sec까지
        기다린다 — 파일 열기·DeckLink 락에 몇 초 걸리는 것을 출발 직후 오경보로
        만들지 않기 위해서다(그 뒤에도 프레임이 없으면 무신호).
        """
        now = time.time() if now is None else now
        if "nosignal" in self.faults:
            base = self._fault_started.get("nosignal", self._started_at)
        elif self._watchdog_dead:
            base = self._watchdog_since or self._started_at
        elif self.last_frame_at:
            base = self.last_frame_at
        else:
            base = self._rx_started_at
            grace = float(getattr(self.rules, "startup_grace_sec", 5.0))
            if now - base < grace:
                return 0.0
        return max(0.0, now - base)

    def watchdog(self, now: Optional[float] = None) -> bool:
        """수신 스레드·프레임을 감시한다. 엔진이 0.2초마다 부른다.

        스레드가 죽었거나 프레임이 1초 이상 끊기면 즉시 무신호/감시 공백으로 표시한다.
        반환값은 '감시 공백' 여부(엔진이 로그·알림을 한 번만 남기도록).
        """
        now = time.time() if now is None else now
        if self._stop_evt.is_set():
            return False
        if not self.is_alive() and not self._watchdog_dead:
            self._watchdog_dead = True
            self._watchdog_since = now
            self.error = "수신 스레드 정지 — 감시 공백"
        if (self._audio_thread is not None and not self._audio_thread.is_alive()
                and self.mode == "file"):
            self.audio_available = False
        self._refresh_issues(now)
        return self._watchdog_dead

    def _logo_mode(self) -> tuple[str, dict]:
        """지금 이 채널의 로고 검사 방식 — EPG·프로그램 모드·시간대를 함께 본다.

        EPG(편성표) 방식이면 편성표상 지금 프로그램 중인지 물어보고,
        편성표가 없으면(EPG 소스 없음·채널 매칭 안 됨) 시간대 설정으로 폴백한다.
        EPG 조회가 실패해도 감시는 그대로 돈다(모드는 off·warn으로 물러난다).
        """
        cfg = self.logo_cfg or {}
        if not cfg.get("enabled"):
            return "off", {}
        epg_now, epg_source, epg_title = None, "none", ""
        if (cfg.get("schedule") or {}).get("mode") == "epg":
            epg = getattr(self.config, "epg", None)
            if epg is not None:
                try:
                    epg_now, epg_source, epg_title = epg.program_now(self.ch)
                except Exception:                          # noqa: BLE001 — 폴백으로
                    epg_now, epg_source, epg_title = None, "none", ""
        program_mode = False
        try:
            program_mode = bool(self.config.program_mode())
        except Exception:                                  # 시험용 단순 설정 객체
            program_mode = False
        mode = logo_mode_for(cfg, program_mode, datetime.now(), epg_now)
        info = {"program_now": epg_now, "source": epg_source, "title": epg_title}
        return mode, info

    def _effective_issue_cfg(self) -> Optional[dict]:
        """채널별 로고 판정 시간(sec)을 항목 기준에 덮어쓴다."""
        cfg = getattr(self, "issue_cfg", None)
        logo = self.logo_cfg or {}
        if not logo.get("enabled") or logo.get("sec") is None:
            return cfg
        try:
            sec = float(logo["sec"])
        except (TypeError, ValueError):
            return cfg
        out = dict(cfg or {})
        base = dict(out.get("logo") or {})
        base["sec"] = sec
        out["logo"] = base
        return out

    def _refresh_issues(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        with self._issue_lock:
            since = self.nosignal_seconds(now)
            limit = float(self.rules.nosignal_sec)
            # 수신 스레드가 죽었으면 앞으로 프레임이 올 수 없으므로 기다리지 않고 즉시 무신호다.
            no_signal = bool(self._watchdog_dead) or since >= limit
            # 신호가 있는지 = 최근 프레임이 임계 안에 들어왔고, 감시 공백·강제 무신호가 아닐 때
            signal_ok = bool(self._frames_ok and not self._watchdog_dead
                             and "nosignal" not in self.faults and not no_signal)
            fm = dict(self.frame_meas)
            fm["nosignal_sec"] = round(since, 2)
            if getattr(self, "_fmt_since", None) is not None:
                fm["format_change"] = True
                fm["format_sec"] = round(max(0.0, now - self._fmt_since), 2)
                fm["format_detail"] = self._fmt_detail
            region_kind = "subtitle" if self.cfg.get("subtitle_region") else None
            # 그레이 화면 + 지속 톤 = 정상 테스트 패턴(장애로 보지 않는다).
            self.gray_tone = gray_tone_state(fm, self.audio_meas, self.config.exclusions())
            fresh = bool(self.last_frame_at) and (now - self.last_frame_at) < 1.0
            self.test_pattern = bool(signal_ok and fresh and self.gray_tone.get("ok"))
            # v1.1.6 — 로고 검사 방식(EPG·프로그램 모드·시간대) — 0.2초마다 다시 본다.
            self.logo_mode, self.logo_epg = self._logo_mode()
            self.issues = evaluate(fm, self.audio_meas, self.rules,
                                   has_region=region_kind, signal_ok=signal_ok,
                                   audio_available=self.audio_available,
                                   item_cfg=self._effective_issue_cfg(),
                                   test_pattern=self.test_pattern,
                                   excluded=getattr(self, "ch_exclude", ()),
                                   logo_mode=self.logo_mode)
            if no_signal and not any(i["type"] == "nosignal" for i in self.issues):
                # 임계값 설정과 무관하게 1초 이상 미수신은 1등급 무신호로 확정한다.
                issue = {"type": "nosignal", "label": "무신호", "grade": 1,
                         "sec": round(since, 1)}
                if self._watchdog_dead:
                    issue["detail"] = "수신 스레드 정지 — 감시 공백"
                self.issues.insert(0, issue)
            self.signal_ok = signal_ok
            self.status = status_of(self.issues)

    # ---------- 오디오 ----------
    def _sleep_audio(self, seconds: float) -> None:
        end = time.time() + seconds
        while (not self._stop_evt.is_set() and not self._reload_audio.is_set()
               and time.time() < end):
            time.sleep(0.05)

    def _audio_loop(self) -> None:
        try:
            import av
        except Exception as exc:
            self.audio_available = False
            self.error = f"오디오 디코더 없음: {exc}"[:100]
            return
        while not self._stop_evt.is_set():
            if self._reload_audio.is_set():
                # 영상 스레드와 별개 신호 — 새 소스로 내 오디오도 다시 연다.
                self._reload_audio.clear()
                self._audio_gen = self._gen
                self.audio_analyzer.reset()
                self.history.clear()
                self.audio_meas = {}
            path = self.path
            if self.mode == "decklink" or not path:
                self.audio_available = False
                self._sleep_audio(0.5)
                continue
            # v1.1.4 — 통합 디코딩 중이면 영상 스레드가 PyAV 하나로 영상+오디오를
            # 함께 디코딩한다(P1). 오디오 스레드는 같은 파일을 두 번 열지 않고 쉰다.
            # 통합이 실패하면(_unified_failed) 아래 기존 오디오 루프가 다시 돈다.
            if self._use_unified_source() and not self._unified_failed:
                self._sleep_audio(0.5)
                continue
            self._audio_path = path
            try:
                container = av.open(path)
            except Exception:
                self.audio_available = False
                self._audio_path = ""
                if sources.is_remote(path):
                    self._retry_remote_source()
                self._sleep_audio(2.0)
                continue
            if not container.streams.audio:
                self.audio_available = False
                container.close()
                self._sleep_audio(2.0)
                continue
            stream = container.streams.audio[0]
            resampler = av.AudioResampler(format="fltp", layout="stereo", rate=48000)
            self.audio_available = True
            if sources.is_remote(path):
                # v1.1.17 — 영상·소리가 서로 다른 연결로 오는 무넘은 시작 시각부터 어긏난다.
                # 영상이 실제로 흐르기 시작한 뒤에 소리를 내보내면 그 차이만큼 줄어든다.
                waited = 0.0
                while (not self._stop_evt.is_set() and not self._reload_audio.is_set()
                       and not self.last_frame_at and waited < 4.0):
                    time.sleep(0.05)
                    waited += 0.05
                self.lip_note = "영상 시작에 맞춰 소리 시작(근사 동기)"
            t0 = time.monotonic()
            consumed = 0
            try:
                while not self._stop_evt.is_set() and not self._reload_audio.is_set():
                    for decoded in container.decode(stream):
                        if self._stop_evt.is_set() or self._reload_audio.is_set():
                            break
                        if self.demo_cut:
                            # 데모 끊김 중에는 소리도 나가지 않는다(계측·게시 안 함).
                            self.audio_available = False
                            continue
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
                            # 소리는 ‘무음 주입’ 같은 강제 상태까지 반영한 값을 들려준다.
                            self.audio_hub.publish_block(block)
                            self.audio_meas = self.audio_analyzer.push(block, time.time())
                    if self._stop_evt.is_set() or self._reload_audio.is_set():
                        break
                    container.seek(0)
                    t0 = time.monotonic()
                    consumed = 0
            except Exception:
                self.audio_available = False
                self._sleep_audio(0.5)
                if sources.is_remote(path):
                    self._retry_remote_source()
            finally:
                try:
                    container.close()
                except Exception:
                    pass
