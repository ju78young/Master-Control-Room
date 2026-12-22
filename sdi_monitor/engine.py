"""감시 엔진 — 8채널 상태 대조, 장애 확정·이력·증거·알림.

계획서 VIII·IX·X장의 흐름(수신→분석→판정·대조→증거→표시·알림)을 한 곳에서 돌린다.
0.2초 주기로 8채널 상태를 모아 장애 발생·지속·복구를 판정하고, 확정 순간 스냅샷과
텔레그램 문자를, 10초 뒤에는 20초 클립·라우드니스 그래프를 남긴다.
"""
from __future__ import annotations

import itertools
import json
import math
import os
import queue
import re
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from .analysis import ISSUE_META
from .channel import ChannelWorker
from .config import STORAGE, VERSION
from .diagram import edges_for_judge
from .netutil import lan_ip
from .notifier import TelegramNotifier, format_incident
from .recorder import loudness_graph, save_snapshot, warm_up, write_clip
from .verdict import judge, priority

GRADE_TEXT = {1: "1등급", 2: "2등급", 0: "경고"}

# 판정이 잠깐 풀렸다고 장애를 즉시 닫으면, 연속 입력에서 같은 장애가 여러 건으로
# 쪼개진다. 이상이 이 시간 이상 완전히 사라져야 종료로 본다.
CLOSE_HOLD_SEC = 1.0

# 종료 때 수신 스레드를 기다리는 전체 예산(초). 채널마다 3초씩 쌓지 않고,
# 8채널이든 16채널이든 이 하나의 예산 안에서만 기다린다.
STOP_JOIN_BUDGET = 2.5


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S%z")


def _incident_day(inc: dict) -> str:
    """장애가 시작한 날짜(YYYY-MM-DD). 자정을 넘겨도 날짜별로 정확히 나눈다."""
    s = str(inc.get("started_at") or "")
    try:
        return datetime.fromisoformat(s).strftime("%Y-%m-%d")
    except Exception:
        return s[:10]


def _signature(issues: list[dict]) -> tuple:
    """장애 건을 가르는 기준 — 1·2등급 증상만 본다(경고만 바뀌어도 같은 건)."""
    sig = tuple(sorted(i["type"] for i in issues if i.get("grade") in (1, 2)))
    return sig or ("warning",)


def _primary(issues: list[dict]) -> dict:
    """가장 높은 등급의 증상을 고른다(1등급 > 2등급 > 경고)."""
    return sorted(issues, key=lambda i: priority(i.get("grade", 2)))[0]


def _input_state(w) -> dict:
    """워커의 입력 상태(연결 중/수신 중/끊김/오류) — 워커가 없거나 옛 워커면 빈 값."""
    fn = getattr(w, "input_status", None)
    if callable(fn):
        try:
            return fn()
        except Exception:
            pass
    return {"state": "", "text": "", "detail": ""}


def is_normal_verdict(v: dict | None) -> bool:
    """판정이 ‘이상 없음’(정상)인지 — 장애 이력에 저장하면 안 되는 판정."""
    if not isinstance(v, dict):
        return False
    return str(v.get("cause", "")) == "이상 없음" or str(v.get("rule", "")) == "정상"


def _incident_text(value, fallback: str = "", max_length: int = 1000) -> str:
    """이력 칸을 화면·파일에 안전한 짧은 글자로 바꾼다."""
    if isinstance(value, str):
        text = value.strip()
    elif isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        text = str(value)
    else:
        text = ""
    if not text:
        text = fallback
    return text[:max_length]


def _incident_number(value, fallback: float = 0.0) -> float:
    if isinstance(value, bool):
        return fallback
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return number if math.isfinite(number) else fallback


def _normalize_verdict(value) -> dict:
    verdict = value if isinstance(value, dict) else {}
    return {
        "cause": _incident_text(verdict.get("cause")),
        "note": _incident_text(verdict.get("note")),
        "action": _incident_text(verdict.get("action")),
        "chain": _incident_text(verdict.get("chain")),
        "rule": _incident_text(verdict.get("rule"), max_length=100),
    }


def _normalize_incident(inc, index: int = 0) -> dict:
    """옛 형식·깨진 이력 기록도 화면이 멈추지 않는 모양으로 채운다.

    verdict/media/started_at/channel이 빠진 기록이 파일에 남아 있어도
    상태 응답과 이력 화면은 기본값으로 계속 동작해야 한다.
    """
    valid = isinstance(inc, dict)
    out = dict(inc) if valid else {}

    ch_number = _incident_number(out.get("ch"), 0)
    ch = int(ch_number) if ch_number > 0 else 0
    grade_number = _incident_number(out.get("grade"), 0)
    grade = int(grade_number) if grade_number in (0, 1, 2) else 0

    started_at = _incident_text(out.get("started_at"), max_length=80)
    started_ts = _incident_number(out.get("started_ts"), 0)
    if started_ts <= 0 and started_at:
        try:
            started_ts = datetime.fromisoformat(started_at.replace("Z", "+00:00")).timestamp()
        except Exception:
            started_ts = 0
    if not started_at and started_ts > 0:
        try:
            started_at = _iso(datetime.fromtimestamp(started_ts).astimezone())
        except Exception:
            started_at = ""

    verdict_open = _normalize_verdict(out.get("verdict_open"))
    if not any(verdict_open.values()):
        verdict_open = {}
    verdict = _normalize_verdict(out.get("verdict"))
    # 예전 파일에 ‘이상 없음’으로 저장됐거나 판정이 빠진 건은 발생 당시 판정을 쓴다.
    if (not verdict["cause"] or is_normal_verdict(verdict)) and verdict_open.get("cause"):
        verdict = dict(verdict_open)
    if not verdict["cause"]:
        verdict["cause"] = "판정 정보 없음"

    raw_issues = out.get("issues") if isinstance(out.get("issues"), list) else []
    issues = []
    for raw_issue in raw_issues:
        if not isinstance(raw_issue, dict):
            continue
        issue_type = _incident_text(raw_issue.get("type"), "unknown", 100)
        issue_grade_number = _incident_number(raw_issue.get("grade"), 0)
        issues.append({
            **raw_issue,
            "type": issue_type,
            "label": _incident_text(raw_issue.get("label"), issue_type, 200),
            "grade": int(issue_grade_number) if issue_grade_number in (0, 1, 2) else 0,
            "sec": max(0.0, _incident_number(raw_issue.get("sec"), 0)),
        })

    media = out.get("media") if isinstance(out.get("media"), dict) else {}

    def media_path(name: str):
        path = _incident_text(out.get(name), max_length=1000)
        if not path:
            path = _incident_text(media.get(name), max_length=1000)
            if path.startswith("/media/"):
                path = path[len("/media/"):]
        return path or None

    forced_raw = out.get("forced") if isinstance(out.get("forced"), list) else []
    out.update({
        "id": _incident_text(out.get("id"), f"INC-UNKNOWN-{index + 1}", 200),
        "ch": ch,
        "badge": _incident_text(out.get("badge"), f"CH{ch}" if ch else "기록", 50),
        "title": _incident_text(out.get("title"), "제목 없음" if valid else "형식 오류", 200),
        "type": _incident_text(out.get("type"), "unknown", 100),
        "label": _incident_text(out.get("label"), "증상 정보 없음", 200),
        "grade": grade,
        "started_at": started_at,
        "started_ts": started_ts,
        "ended_at": _incident_text(out.get("ended_at"), max_length=80) or None,
        "duration_sec": max(0.0, _incident_number(out.get("duration_sec"), 0)),
        "status": _incident_text(out.get("status"), "종료", 50),
        "issues": issues,
        "verdict": verdict,
        "verdict_open": verdict_open,
        "evidence": dict(out["evidence"]) if isinstance(out.get("evidence"), dict) else {},
        "snapshot": media_path("snapshot"),
        "clip": media_path("clip"),
        "graph": media_path("graph"),
        "test": bool(out.get("test")),
        "forced": [_incident_text(v, max_length=100) for v in forced_raw
                   if _incident_text(v, max_length=100)],
    })
    return out


class MonitorEngine:
    def __init__(self, config) -> None:
        self.config = config
        self.started_at = time.time()
        self.workers: dict[int, ChannelWorker] = {}
        self.notifier = TelegramNotifier(config)
        self.clients = 0
        # v1.2.0 — 영상(/ws/video) 접속자 수. 화면이 하나도 없으면 워커가 프리뷰 JPEG를
        #   쉬게 하고, 1명이라도 붙으면 곧바로 정상 속도로 돌린다.
        self.video_viewers = 0
        self.last_client_at = 0.0      # 마지막 화면 접속·해제 시각(브라우저 모드 자동 종료 판단)
        self.incidents: list[dict] = []
        self.open_incidents: dict[int, dict] = {}
        self._last_notified: dict[tuple[int, str], float] = {}
        self._lock = threading.RLock()
        # v1.2.3 — 이력 저장 전용 락과 스냅샷 번호. JSON 변환·파일 쓰기는 짧게,
        #   늦게 도착한 옛 스냅샷이 새 스냅샷을 덮어쓰지 못하게 번호로 막는다.
        self._save_lock = threading.Lock()
        self._save_seq = 0
        self._save_written: dict[Path, int] = {}
        # v1.2.3 — 서버의 클립 개수 캐시를 비우는 콜백(create_app이 연결한다).
        self.on_clips_changed = None
        self._stop = threading.Event()
        self._loop_thread: threading.Thread | None = None
        self._timers: list[threading.Timer] = []
        self._watchdog_logged: dict[int, bool] = {}
        # v1.1.4 — 클립·그래프 작업 큐(P7): 장애마다 Timer 스레드가 따로 인코딩하던
        # 것을 워커 1개가 1등급 먼저 차례로 처리한다. 동시 장애 때 CPU·디스크 경합이 없다.
        self._clip_queue: queue.PriorityQueue = queue.PriorityQueue()
        self._clip_seq = itertools.count()
        self._clip_thread: threading.Thread | None = None
        # v1.1.4 — 이력·리포트 저장 디바운스(P7): 장애 열림·닫힘·알림마다 전체를
        # 다시 쓰던 것을 0.75초(리포트 1초)로 합쳐 쓴다. 종료 시에는 즉시 저장한다.
        self._save_due: float | None = None
        self._report_due: float | None = None
        self._today = datetime.now().strftime("%Y-%m-%d")
        self._event_log = STORAGE.logs / "events.jsonl"

    # ---------------- 수명 ----------------
    def start(self) -> None:
        self._load_today()
        # v1.1.6 — EPG(편성표) 주기 갱신 스레드. 실패해도 감시는 그대로 돈다.
        try:
            self.config.epg.start()
        except Exception:                                  # noqa: BLE001 — EPG 없이도 동작
            pass
        for ch in self.config.all_channel_nos():
            self._start_worker(ch)
        # 오래된 클립·이력 정리는 화면·수신을 막지 않도록 백그라운드에서 한다(시작 지연 제거).
        threading.Thread(target=self._cleanup, name="cleanup", daemon=True).start()
        threading.Thread(target=warm_up, name="mpl-warmup", daemon=True).start()
        # v1.1.4 — 클립·그래프 작업 큐 워커(P7).
        self._clip_thread = threading.Thread(target=self._clip_worker, name="clip-queue",
                                             daemon=True)
        self._clip_thread.start()
        self._loop_thread = threading.Thread(target=self._loop, name="engine", daemon=True)
        self._loop_thread.start()

    def _start_worker(self, ch: int) -> ChannelWorker:
        w = ChannelWorker(self.config.channel(ch), self.config)
        self.workers[ch] = w
        try:
            w.set_video_viewers(self.video_viewers)   # v1.2.0 — 이미 보는 사람이 있으면 바로 알린다
        except Exception:                                  # noqa: BLE001
            pass
        w.start()
        return w

    def add_channel(self, cfg: dict) -> dict:
        """보조 소스(CH9~) 하나를 감시에 붙인다 — 수신 스레드까지 새로 시작."""
        ch = int(cfg["ch"])
        with self._lock:
            old = self.workers.pop(ch, None)
        if old is not None:
            try:
                old.stop()
                old.join(2.0)
            except Exception:
                pass
        self._start_worker(ch)
        self._log({"event": "channel_add", "ch": ch, "title": cfg.get("title", "")})
        return {"ch": ch, "title": cfg.get("title", "")}

    def remove_channel(self, ch: int) -> bool:
        """보조 소스를 감시에서 뗀다 — 수신 스레드 종료, 진행 중 장애는 닫는다."""
        with self._lock:
            w = self.workers.pop(int(ch), None)
            inc = self.open_incidents.pop(int(ch), None)
        if w is not None:
            try:
                w.stop()
                w.join(3.0)
            except Exception:
                pass
        if inc is not None:
            self._close_incident(inc, datetime.now().astimezone())
        self._log({"event": "channel_remove", "ch": int(ch)})
        return w is not None

    def stop(self, timeout: float = STOP_JOIN_BUDGET) -> None:
        """종료 — 모든 수신 스레드에 신호를 **먼저 한꺼번에** 보내고,

        join은 전체 합계 예산(timeout) 안에서만 기다린다(채널 수와 무관).
        열린 장애는 상태만 바꾸고 이력 저장·리포트는 마지막에 한 번만 한다.
        한 채널이 응답하지 않아도 종료가 늘어지지 않는다.
        """
        again = self._stop.is_set()
        self._stop.set()
        try:
            self.config.epg.stop()
        except Exception:                                  # noqa: BLE001 — 종료는 끝까지
            pass
        for t in list(self._timers):
            try:
                t.cancel()
            except Exception:                                # noqa: BLE001 — 종료는 끝까지
                pass
        workers = list(self.workers.values())
        for w in workers:                                    # ① 신호는 먼저 전부
            try:
                w.stop()
            except Exception:                                # noqa: BLE001
                pass
        deadline = time.time() + max(0.0, float(timeout))
        for w in workers:                                    # ② join은 남은 예산 안에서만
            remain = deadline - time.time()
            if remain <= 0:
                break
            try:
                w.join(remain)
            except Exception:                                # noqa: BLE001
                pass
        with self._lock:                                     # ③ 장애는 상태만 바꾼다
            for inc in list(self.open_incidents.values()):
                self._close_incident(inc, datetime.now().astimezone(), persist=False)
        # v1.1.4 — 클립 큐 워커도 멈춘다(대기 중인 클립은 버린다 — 종료를 안 늦춘다).
        try:
            if self._clip_thread is not None and self._clip_thread.is_alive():
                self._clip_thread.join(1.0)
        except Exception:
            pass
        self._save_incidents()                               # 저장은 한 번
        if not again:
            self._write_report()                             # 리포트도 한 번

    # ---------------- 화면(웹소켓) 수명 — 브라우저 모드 자동 종료 판단 ----------------
    def client_connected(self) -> None:
        self.clients += 1
        self.last_client_at = time.time()

    def client_disconnected(self) -> None:
        self.clients = max(0, self.clients - 1)
        self.last_client_at = time.time()

    # ---------------- 영상 접속자(v1.2.0) — 프리뷰 인코딩 수요 ----------------
    def video_viewer_connected(self) -> int:
        """영상(/ws/video) 화면이 붙었다 — 아무도 없었다면 워커들을 깨운다."""
        self.video_viewers += 1
        self._apply_video_viewers()
        return self.video_viewers

    def video_viewer_disconnected(self) -> int:
        self.video_viewers = max(0, self.video_viewers - 1)
        self._apply_video_viewers()
        return self.video_viewers

    def _apply_video_viewers(self) -> None:
        n = self.video_viewers
        for w in list(self.workers.values()):
            try:
                w.set_video_viewers(n)
            except Exception:                              # noqa: BLE001 — 한 채널 때문에 전체가 멈추지 않게
                pass

    def idle_seconds(self) -> float:
        """화면이 하나도 붙어 있지 않은 시간(초). 붙은 적이 없으면 0."""
        if self.clients > 0 or not self.last_client_at:
            return 0.0
        return max(0.0, time.time() - self.last_client_at)

    # ---------------- 본체 ----------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as exc:  # 엔진은 어떤 경우에도 멈추지 않는다
                self._log({"event": "engine_error", "error": str(exc)[:300]})
            time.sleep(0.2)

    def _tick(self) -> None:
        # v1.1.4 — 디바운스된 이력·리포트 저장을 마감이 지난 것만 한 번에 쓴다(P7).
        self._flush_pending()
        today = datetime.now().strftime("%Y-%m-%d")
        if today != self._today:
            self._roll_day(today)

        # 수신 스레드·프레임 감시(Watchdog) — 죽거나 멈추면 즉시 무신호로 표시한다.
        for ch, w in list(self.workers.items()):
            try:
                dead = bool(w.watchdog())
            except Exception as exc:
                self._log({"event": "watchdog_error", "ch": ch, "error": str(exc)[:200]})
                continue
            if dead and not self._watchdog_logged.get(ch):
                self._watchdog_logged[ch] = True
                self._log({"event": "watchdog", "ch": ch, "detail": "수신 스레드 정지 — 감시 공백"})
            elif not dead:
                self._watchdog_logged[ch] = False

        states = {ch: w.status for ch, w in list(self.workers.items())}
        # 다른 채널이 추가로 죽거나 상태가 바뀌면 진행 중 장애의 구간 판정을 다시 계산한다.
        self._refresh_verdicts(states)

        for ch, w in list(self.workers.items()):
            issues = list(w.issues)
            sig = _signature(issues)
            key = tuple(sorted(i["type"] for i in issues))
            with self._lock:
                inc = self.open_incidents.get(ch)
                if issues and inc is None:
                    self._open_incident(ch, issues, states)
                elif not issues and inc is not None:
                    if inc.get("_clear_since") is None:
                        inc["_clear_since"] = time.time()
                    elif time.time() - inc["_clear_since"] >= CLOSE_HOLD_SEC:
                        self._close_incident(inc, datetime.now().astimezone())
                elif issues and inc is not None:
                    inc["_clear_since"] = None
                    if sig != inc.get("_sig"):
                        # 등급·증상 구성이 바뀌었을 때만 새 장애로 본다(경고 추가는 유지).
                        self._close_incident(inc, datetime.now().astimezone())
                        self._open_incident(ch, issues, states)
                    else:
                        primary = _primary(issues)
                        inc["issues"] = issues
                        inc["_key"] = key
                        inc["duration_sec"] = round(max(time.time() - inc["started_ts"],
                                                       float(primary.get("sec", 0))), 1)
                        inc["evidence"] = {"frame": w.frame_meas, "audio": w.audio_meas}
                        if w.faults:
                            inc["test"] = True
                            inc["forced"] = sorted(w.faults)

    def _roll_day(self, today: str) -> None:
        """자정 넘김 — 전날 이력을 전날 파일에 저장하고 오늘 이력을 새로 연다."""
        old = self._today
        now = datetime.now().astimezone()
        with self._lock:
            for inc in list(self.open_incidents.values()):
                self._close_incident(inc, now)
            self.open_incidents = {}
            # _today를 바꾸기 전에 저장해야 전날 장애가 오늘 파일에 섞이지 않는다.
            self._save_incidents(old)
            self._today = today
            self.incidents = []
        self._load_today()
        self._cleanup()
        self._log({"event": "day_roll", "from": old, "to": today})

    def _judge(self, ch: int, label: str, states: dict[int, str]):
        """계통도 화살표가 편집되어 있으면 그 연결로 상류를 따진다(v1.0.6)."""
        chans = [c["ch"] for c in self.config.channels()]
        return judge(ch, label, states, edges=edges_for_judge(chans))

    def _refresh_verdicts(self, states: dict[int, str]) -> None:
        changed = False
        with self._lock:
            for inc in self.open_incidents.values():
                if not isinstance(inc, dict):
                    continue
                ch = int(_incident_number(inc.get("ch"), 0))
                if not ch:
                    continue
                # 이 채널의 장애가 풀렸으면(복구) 발생 당시 판정을 그대로 둔다.
                # 복구 시점의 8채널 상태로 다시 판정하면 "이상 없음"이 되어
                # 이력의 장애 원인이 지워진다.
                if states.get(ch, "ok") == "ok":
                    continue
                v = self._judge(ch, _incident_text(inc.get("label")), states)
                d = v.as_dict()
                if is_normal_verdict(d):
                    continue
                if d != inc.get("verdict"):
                    inc["verdict"] = d
                    changed = True
                    self._log({"event": "verdict_update",
                               "id": _incident_text(inc.get("id"), "INC-UNKNOWN"),
                               "verdict": d})
        if changed:
            self._request_save()
            self._request_report()

    # ---------------- 장애 이력 ----------------
    def _open_incident(self, ch: int, issues: list[dict], states: dict[int, str]) -> dict:
        now = datetime.now().astimezone()
        w = self.workers[ch]
        cfg = self.config.channel(ch)
        primary = _primary(issues)
        verdict = self._judge(ch, primary.get("label", ""), states)
        inc_id = f"INC-{now:%Y%m%d-%H%M%S}-CH{ch}"
        inc = {
            "id": inc_id,
            "ch": ch,
            "badge": cfg["badge"],
            "title": cfg["title"],
            "type": primary["type"],
            "label": primary.get("label", primary["type"]),
            "grade": primary["grade"],
            "started_at": _iso(now),
            "started_ts": time.time(),
            "ended_at": None,
            "duration_sec": round(float(primary.get("sec", 0)), 1),
            "status": "진행",
            "issues": issues,
            "verdict": verdict.as_dict(),
            # 발생 당시 판정 — 복구되어도 이 값을 잃지 않는다.
            "verdict_open": dict(verdict.as_dict()),
            "evidence": {"frame": w.frame_meas, "audio": w.audio_meas},
            "snapshot": None,
            "clip": None,
            "graph": None,
            "notified": None,
            "notify_result": None,
            "clip_state": "예약",
            # 강제 주입으로 생긴 장애는 알림·배너·리포트에서 [시험]으로 구분한다.
            "test": bool(w.faults),
            "forced": sorted(w.faults),
            "_key": tuple(sorted(i["type"] for i in issues)),
            "_sig": _signature(issues),
            "_clear_since": None,
        }
        snap = f"snapshots/{inc_id}.jpg"
        if save_snapshot(w.ring.latest() or w.jpeg or b"", STORAGE.runtime / snap):
            inc["snapshot"] = snap
        self.incidents.append(inc)
        self.open_incidents[ch] = inc
        self._log({"event": "incident_open", "id": inc_id, "ch": ch, "type": primary["type"],
                   "grade": primary["grade"], "verdict": verdict.as_dict()})
        # 장애 열림은 한 번뿐이라 즉시 저장한다 — 디바운스는 빈번한 판정 변경·알림에만 쓴다.
        self._save_incidents()

        post = float(self.config.settings["alerts"].get("clip_post", 10))
        timer = threading.Timer(post, self._enqueue_clip, args=(inc_id,))
        timer.daemon = True
        self._timers = [t for t in self._timers if t.is_alive()]
        self._timers.append(timer)
        timer.start()
        if primary["grade"] <= 2:
            threading.Thread(target=self._notify_start, args=(inc,), daemon=True).start()
        else:
            inc["notified"] = "filtered"
        return inc

    def _close_incident(self, inc: dict, now: datetime, persist: bool = True) -> None:
        """장애를 닫는다. persist=False면 상태만 바꾸고 저장·리포트는 부르는 쪽이 한 번만 한다."""
        if not isinstance(inc, dict):
            return
        inc["status"] = "종료"
        inc["ended_at"] = _iso(now)
        started_ts = _incident_number(inc.get("started_ts"), 0)
        inc["duration_sec"] = round(max(time.time() - started_ts, 0.0), 1) if started_ts else \
            max(0.0, _incident_number(inc.get("duration_sec"), 0))
        # 종료 시점에 ‘이상 없음’으로 남아 있으면 발생 당시 판정으로 되돌린다.
        verdict_open = _normalize_verdict(inc.get("verdict_open"))
        if (is_normal_verdict(inc.get("verdict")) or not _normalize_verdict(inc.get("verdict"))["cause"]) \
                and verdict_open.get("cause"):
            inc["verdict"] = verdict_open
        self.open_incidents.pop(int(_incident_number(inc.get("ch"), 0)), None)
        self._log({"event": "incident_close",
                   "id": _incident_text(inc.get("id"), "INC-UNKNOWN"),
                   "duration": inc["duration_sec"]})
        if persist:
            # 장애 닫힘도 한 번뿐이라 즉시 저장한다(닫자마자 파일을 읽는 쪽이 바로 봐야 한다).
            self._save_incidents()
            self._write_report()

    # ---------------- 저장 디바운스·클립 큐 (v1.1.4, P7) ----------------
    def _request_save(self) -> None:
        """이력 저장을 0.75초 뒤로 미룬다 — 그 사이 또 오면 한 번으로 합친다.

        장애 열림·닫힘·판정 변경·알림마다 날짜 파일 전체를 다시 쓰던 것을,
        틱(0.2초)에서 마감이 지난 것만 한 번에 쓴다. 종료 시에는 stop()이
        _save_incidents()를 직접 불러 즉시 저장한다.
        """
        if self._stop.is_set():
            self._save_incidents()
            return
        if self._save_due is None:
            self._save_due = time.time() + 0.75

    def _request_report(self) -> None:
        """리포트 다시 쓰기를 1초 뒤로 미룬다(저장과 같은 방식)."""
        if self._stop.is_set():
            self._write_report()
            return
        if self._report_due is None:
            self._report_due = time.time() + 1.0

    def _flush_pending(self) -> None:
        now = time.time()
        if self._save_due is not None and now >= self._save_due:
            self._save_due = None
            self._save_incidents()
        if self._report_due is not None and now >= self._report_due:
            self._report_due = None
            self._write_report()

    def _enqueue_clip(self, inc_id: str) -> None:
        """클립 작업을 큐에 넣는다 — 1등급 먼저, 같은 등급은 먼저 온 순서대로."""
        with self._lock:
            inc = next((i for i in self.incidents if i["id"] == inc_id), None)
            grade = int(inc.get("grade", 2)) if inc else 2
        self._clip_queue.put((grade, next(self._clip_seq), inc_id))

    def _clip_worker(self) -> None:
        """클립·그래프 워커 — 한 번에 하나씩, 1등급 먼저 처리한다.

        지금까지는 장애마다 Timer 스레드가 JPEG 140장 디코딩 + MP4 인코딩 +
        matplotlib 그래프를 동시에 돌려, 8채널이 동시에 터지면 8개가 겹쳤다.
        이제는 큐 하나로 직렬화해 CPU·디스크 경합이 없다.
        """
        while not self._stop.is_set():
            try:
                _grade, _seq, inc_id = self._clip_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self._finish_clip(inc_id)
            except Exception as exc:  # 클립 하나가 실패해도 큐는 계속 돈다
                self._log({"event": "clip_error", "id": inc_id, "error": str(exc)[:200]})
            finally:
                self._clip_queue.task_done()

    def _finish_clip(self, inc_id: str) -> None:
        with self._lock:
            inc = next((i for i in self.incidents if i["id"] == inc_id), None)
        if not inc:
            return
        w = self.workers.get(inc["ch"])
        if w is None:                 # 보조 소스가 먼저 지워진 경우 — 증거 수집만 건너뛴다
            return
        pre = float(self.config.settings["alerts"].get("clip_pre", 10))
        post = float(self.config.settings["alerts"].get("clip_post", 10))
        t0 = inc["started_ts"] - pre
        t1 = inc["started_ts"] + post
        frames = w.ring.between(t0, t1)
        clip_rel = f"clips/{inc_id}.mp4"
        clip_path = write_clip(frames, STORAGE.runtime / clip_rel,
                               fps=float(self.config.settings["alerts"].get("video_fps", 7)),
                               duration=pre + post)
        inc["clip_state"] = "저장" if clip_path else "실패"
        if clip_path:
            inc["clip"] = clip_rel
            inc["clip_seconds"] = round(pre + post, 1)
            self._clips_changed()
        graph_rel = f"graphs/{inc_id}.png"
        gp = loudness_graph(w.audio_history(t0 - 10), STORAGE.runtime / graph_rel,
                            f"{inc['badge']} {inc['title']} — {inc['label']}",
                            marks=[(inc["started_ts"], "장애")])
        if gp:
            inc["graph"] = graph_rel
        self._request_save()
        self._request_report()
        self._notify_evidence(inc)

    # ---------------- 알림 ----------------
    def web_url(self) -> str:
        """사내망 접속 주소 — 직접 입력한 주소가 있으면 그걸 쓰고,
        비어 있으면(설치 전이라 주소가 아직 없음) 실행 중인 PC의 사내 IP로 자동 생성한다.
        고정 주소를 하드코딩하지 않는다."""
        try:
            manual = str((self.config.settings.get("web") or {}).get("internal_url")
                         or "").strip()
        except Exception:
            manual = ""
        if manual:
            return manual.rstrip("/")
        s = self.config.settings["web"]
        port = int(s.get("port", 8080))
        return f"http://{lan_ip()}:{port}"

    def web_url_auto(self) -> bool:
        """지금 사내 접속 주소가 자동 생성인지(직접 입력이 아닌지)."""
        try:
            return not str((self.config.settings.get("web") or {}).get("internal_url")
                           or "").strip()
        except Exception:
            return True

    def _grade_allowed(self, grade: int) -> bool:
        mg = int(self.config.settings["telegram"].get("min_grade", 2))
        if grade == 0:
            return mg >= 3
        if grade == 2:
            return mg >= 2
        return True

    def _alarm_allowed(self, inc: dict) -> bool:
        """항목별 ‘알림 안 함’·채널별 알림 끄기를 먼저 본다(v1.1.2)."""
        try:
            item = (self.config.issue_items().get(inc.get("type")) or {})
            if not bool(item.get("alarm", True)):
                return False
            rules = self.config.channel_rules(inc.get("ch"))
            if rules.get("alarm_mute"):
                return False
            if inc.get("type") in (rules.get("exclude") or []):
                return False
        except Exception:
            return True
        return True

    def _notify_start(self, inc: dict) -> None:
        if not isinstance(inc, dict):
            return
        # 알람 꺼짐 — 텔레그램만 보내지 않는다. 판정·클립 저장은 그대로다.
        if hasattr(self.config, "alarm_on") and not self.config.alarm_on():
            inc["notified"] = "알람 꺼짐"
            return
        safe = _normalize_incident(inc)
        if not self._alarm_allowed(safe) or not self._grade_allowed(safe["grade"]):
            inc["notified"] = "filtered"
            return
        key = (safe["ch"], safe["type"])
        last = self._last_notified.get(key, 0.0)
        dedupe = float(self.config.settings["alerts"].get("dedupe_seconds", 300))
        if safe["grade"] != 1 and time.time() - last < dedupe:
            inc["notified"] = "묶음(중복 억제)"
            return
        self._last_notified[key] = time.time()
        text = format_incident(safe, self.web_url())
        res = self.notifier.send_text(text)
        inc["notified"] = "발송" if res.get("ok") else "실패"
        inc["notify_result"] = {k: v for k, v in res.items() if k != "text"}
        self._log({"event": "telegram_text", "id": safe["id"], "result": res})
        self._request_save()

    def _notify_evidence(self, inc: dict) -> None:
        if not isinstance(inc, dict) or inc.get("notified") in ("filtered", "묶음(중복 억제)", "알람 꺼짐"):
            return
        tg = self.config.settings["telegram"]
        if not tg.get("enabled"):
            return
        safe = _normalize_incident(inc)
        mark = "[시험] " if safe.get("test") else ""
        caption = (f"{mark}{safe['badge']} {safe['title']} — {safe['label']} "
                   f"{safe['duration_sec']}초 · {safe['verdict'].get('cause', '')}")
        results = {}
        if tg.get("send_photo") and safe.get("snapshot"):
            results["photo"] = self.notifier.send_photo(STORAGE.runtime / safe["snapshot"], caption)
        if tg.get("send_video") and safe.get("clip"):
            results["video"] = self.notifier.send_video(
                STORAGE.runtime / safe["clip"],
                caption + f" · 클립 {_incident_number(inc.get('clip_seconds'), 0)}초")
        if safe.get("graph"):
            results["graph"] = self.notifier.send_photo(STORAGE.runtime / safe["graph"], caption + " · 라우드니스")
        inc["evidence_result"] = results
        self._request_save()

    # ---------------- 조회 ----------------
    def _timecode(self, w: ChannelWorker) -> str:
        d = datetime.fromtimestamp(w.stream_start + w.position)
        frame_no = int((w.position % 1.0) * max(w.fps, 1))
        return f"{d:%H:%M:%S}:{frame_no:02d}"

    def public_incident(self, inc: dict, cfg: dict | None = None) -> dict:
        normalized = _normalize_incident(inc)
        out = {k: v for k, v in normalized.items() if not k.startswith("_")}
        # v1.1.4 — cfg를 주면 config.channel()의 deepcopy를 다시 하지 않는다(P5).
        # 스냅샷이 채널 정의를 한 번만 만들어 30건 이력에 나눠 쓴다.
        # 채널 번호가 깨진 옛 기록은 저장된 badge/title 기본값으로 보여 준다.
        if cfg is None and normalized["ch"]:
            try:
                cfg = self.config.channel(normalized["ch"])
            except Exception:
                cfg = {}
        cfg = cfg if isinstance(cfg, dict) else {}
        out["title"] = _incident_text(cfg.get("title"), out["title"], 200)
        out["badge"] = _incident_text(cfg.get("badge"), out["badge"], 50)
        out["grade_text"] = GRADE_TEXT.get(out["grade"], "경고")
        out["label_display"] = ("[시험] " if out["test"] else "") + out["label"]
        out["media"] = {
            "snapshot": f"/media/{out['snapshot']}" if out.get("snapshot") else None,
            "clip": f"/media/{out['clip']}" if out.get("clip") else None,
            "graph": f"/media/{out['graph']}" if out.get("graph") else None,
        }
        return out

    def _channels_state(self) -> tuple[list[dict], dict, dict]:
        """채널별 상태 목록 + 요약 수 + 채널 정의 맵 (v1.1.4, P5).

        snapshot()과 channels_light()가 함께 쓴다. 채널 정의(config.channel(),
        deepcopy 포함)는 여기서 한 번만 만들고, 이력 변환(public_incident)에도
        같은 맵을 나눠 써서 1초 스냅샷마다 30번씩 deepcopy하던 것을 없앤다.
        """
        chs = []
        now = time.time()
        cfg_by_ch: dict[int, dict] = {}
        for ch in sorted(self.workers):
            w = self.workers[ch]
            cfg = self.config.channel(ch)
            cfg_by_ch[ch] = cfg
            chs.append({
                "ch": ch,
                "badge": cfg["badge"],
                "title": cfg["title"],
                "node": cfg["node"],
                "sub": cfg["sub"],
                "role": cfg.get("role", "주"),
                "port": cfg.get("port", ""),
                "extra": bool(cfg.get("extra")),
                "watch": cfg.get("watch", []),
                "source": (cfg.get("device") or "DeckLink") if cfg.get("mode") == "decklink"
                          else (Path(w.path).name if w.path else ""),
                "source_full": (cfg.get("device") if cfg.get("mode") == "decklink" else w.path),
                "kind": cfg.get("kind", ""),
                "port_no": cfg.get("port_no", ch),
                "origin": cfg.get("origin", ""),
                "input_state": _input_state(w),
                "mode": cfg.get("mode", "file"),
                "device": cfg.get("device", ""),
                "format": cfg.get("format_code", ""),
                "status": w.status,
                "signal": w.signal_ok,
                "demo_cut": bool(getattr(w, "demo_cut", False)),
                "audio_available": w.audio_available,
                "issues": w.issues,
                # 그레이 화면 + 지속 톤 = 정상 테스트 패턴(장애 아님)
                "test_pattern": bool(getattr(w, "test_pattern", False)),
                "gray_tone": getattr(w, "gray_tone", {}) or {},
                "excluded": list(getattr(w, "ch_exclude", []) or []),
                # v1.1.17 — 멀티뷰어 타일의 알림 켜기/끄기 표시
                "alarm_mute": bool(self.config.channel_rules(ch).get("alarm_mute")),
                # v1.1.6 — 로고 검출: 지금 검사 방식(off·check·warn)과 EPG 판단 결과
                "logo_mode": getattr(w, "logo_mode", "off"),
                "logo_epg": getattr(w, "logo_epg", {}) or {},
                "logo": (self.config.logo_config(ch)
                         if hasattr(self.config, "logo_config") else {}),
                "forced": sorted(w.faults),
                "metrics": {
                    **(w.frame_meas or {}),
                    "audio": w.audio_meas or {},
                },
                "timecode": self._timecode(w) if w.frame is not None else "--:--:--:--",
                "fps": round(w.fps, 2),
                # v1.1.17 — 화면이 <video>로 직접 보고 있는지(그동안 서버는 저부하)
                "html5": bool(getattr(w, "html5_active", lambda: False)()),
                "lip_note": getattr(w, "lip_note", ""),
                "video_age_ms": int(max(0.0, now - w.jpeg_ts) * 1000) if w.jpeg_ts else -1,
                "error": w.error,
                "position": round(w.position, 2),
            })
        counts = {"ok": 0, "warn": 0, "fault": 0}
        for c in chs:
            counts[c["status"]] = counts.get(c["status"], 0) + 1
        return chs, counts, cfg_by_ch

    def channels_light(self) -> dict:
        """채널 상태만 담은 가벼운 스냅샷 (v1.1.4, P5).

        /api/channels 전용 — 전체 스냅샷(장애 이력 30건·텔레그램·웹 정보)을
        만들고 대부분 버리던 것을 없앤다. 돌려주는 모양은 기존과 같다.
        """
        chs, counts, _cfg = self._channels_state()
        return {"channels": chs, "summary": counts}

    def snapshot(self) -> dict:
        chs, counts, cfg_by_ch = self._channels_state()
        with self._lock:
            raw_incidents = list(self.incidents) if isinstance(self.incidents, list) else []
            ongoing = next(
                (i for i in reversed(raw_incidents)
                 if isinstance(i, dict) and _incident_text(i.get("status")) == "진행"),
                None,
            )
            latest = (self.public_incident(
                ongoing, cfg_by_ch.get(int(_incident_number(ongoing.get("ch"), 0))))
                if ongoing else None)
            # [시험] 주입 건은 실제 장애 건수에서 빼고 따로 센다.
            today_count = sum(
                1 for i in raw_incidents
                if isinstance(i, dict)
                and _incident_number(i.get("grade"), 0) in (1, 2)
                and not i.get("test"))
            today_test_count = sum(
                1 for i in raw_incidents if isinstance(i, dict) and i.get("test"))
            recent = [self.public_incident(
                i, cfg_by_ch.get(int(_incident_number(i.get("ch"), 0))
                                  if isinstance(i, dict) else 0))
                for i in raw_incidents[-30:]][::-1]
        web = self.config.settings["web"]
        return {
            "version": VERSION,
            "server_time": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %a"),
            "uptime_sec": int(time.time() - self.started_at),
            "channels": chs,
            "summary": counts,
            "today_count": today_count,
            "today_test_count": today_test_count,
            "latest_incident": latest,
            "incidents": recent,
            "clients": self.clients,
            "video_viewers": self.video_viewers,
            "web": {
                "url": self.web_url(),
                "qr": "/qr.png",
                "readonly": not bool(web.get("allow_remote_control")),
                "port": int(web.get("port", 8080)),
                "ip": lan_ip(),
            },
            "view": self.config.settings.get("view", "multiview"),
            "demo_cuts": self.demo_cuts(),
            # v1.1.6 — 로고 프로그램 모드 + EPG(편성표) 소스 상태
            "logo_program_mode": self.config.program_mode()
            if hasattr(self.config, "program_mode") else False,
            "alarm_on": self.config.alarm_on()
            if hasattr(self.config, "alarm_on") else True,
            "epg": self.epg_status(),
            "telegram": {"mode": self.notifier.mode(),
                         "min_grade": self.config.settings["telegram"].get("min_grade", 2),
                         "configured": self.notifier.configured,
                         "bot_username": self.notifier.bot_username},
        }

    def incidents_public(self, limit: int = 100) -> list[dict]:
        # v1.1.4 — 채널 정의는 채널마다 한 번만 만든다(P5).
        # 깨진 기록·과도한 limit가 상태 응답을 거대하게 만들지 않게 최대 100건으로 제한한다.
        safe_limit = max(0, min(100, int(_incident_number(limit, 100))))
        with self._lock:
            raw_incidents = list(self.incidents) if isinstance(self.incidents, list) else []
            items = list(reversed(raw_incidents[-safe_limit:])) if safe_limit else []
        cfg_cache: dict[int, dict] = {}
        out = []
        for i in items:
            ch = int(_incident_number(i.get("ch"), 0)) if isinstance(i, dict) else 0
            if ch not in cfg_cache:
                try:
                    cfg_cache[ch] = self.config.channel(ch) if ch else {}
                except Exception:
                    cfg_cache[ch] = {}
            out.append(self.public_incident(i, cfg_cache[ch]))
        return out

    def report_markdown(self, date: str | None = None) -> str:
        date = date or datetime.now().strftime("%Y-%m-%d")
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
            # 경로 탐색·잘못된 날짜는 오늘로 돌린다(파일 경로에 그대로 쓰이므로)
            date = datetime.now().strftime("%Y-%m-%d")
        path = STORAGE.reports / f"{date}.md"
        if date != self._today and path.exists():
            return path.read_text(encoding="utf-8")
        with self._lock:
            raw_incidents = list(self.incidents) if isinstance(self.incidents, list) else []
            incs = [_normalize_incident(i, index) for index, i in enumerate(raw_incidents)
                    if isinstance(i, dict) and (_incident_day(i) == date or not _incident_text(i.get("started_at")))]
        test_count = sum(1 for i in incs if i.get("test"))
        lines = [f"# {date} SDI 출력 감시 일일 리포트", "",
                 f"- 생성 시각: {datetime.now():%Y-%m-%d %H:%M:%S}",
                 f"- 감시 채널: {len(self.workers)}개 (SDI 8채널"
                 + (f" + 보조 {len(self.workers) - 8}채널" if len(self.workers) > 8 else "")
                 + ")",
                 f"- 장애 {sum(1 for i in incs if i['grade'] in (1, 2))}건 · 경고 {sum(1 for i in incs if i['grade'] == 0)}건"
                 + (f" (이 중 강제 주입 [시험] {test_count}건)" if test_count else ""), "",
                 "| 시각 | 채널 | 증상 | 등급 | 지속 | 판정 | 1차 조치 |",
                 "|---|---|---|---|---|---|---|"]
        for i in incs:
            v = i["verdict"]
            mark = "[시험] " if i.get("test") else ""
            started_time = i["started_at"][11:19] if len(i["started_at"]) >= 19 else "--:--:--"
            lines.append(f"| {started_time} | {i['badge']} {i['title'][:14]} | {mark}{i['label']} "
                         f"| {GRADE_TEXT.get(i['grade'], '경고')} | {i['duration_sec']}초 | {v.get('cause', '')} "
                         f"| {v.get('action', '')} |")
        if not incs:
            lines.append("| - | - | 이상 없음 | - | - | - | - |")
        lines += ["", "## 채널별 상태", ""]
        for ch in sorted(self.workers):
            cfg = self.config.channel(ch)
            w = self.workers.get(ch)
            lines.append(f"- {cfg['badge']} {cfg['title']}: {w.status if w else '-'} "
                         f"(소스 {Path(w.path).name if w and w.path else '-'})")
        return "\n".join(lines) + "\n"

    def _write_report(self) -> None:
        date = datetime.now().strftime("%Y-%m-%d")
        try:
            (STORAGE.reports / f"{date}.md").write_text(self.report_markdown(date), encoding="utf-8")
        except Exception:
            pass

    # ---------------- 제어 ----------------
    def apply_issue_settings(self) -> dict:
        """장애 기준 저장 직후 — 실행 중인 모든 채널 워커에 새 기준을 바로 반영한다."""
        applied: list[int] = []
        errors: list[dict] = []
        for ch, w in list(self.workers.items()):
            try:
                w.apply_settings()
                applied.append(ch)
            except Exception as exc:                 # noqa: BLE001 — 한 채널 실패가 나머지를 막지 않게
                errors.append({"ch": ch, "error": str(exc)[:200]})
        self._log({"event": "issue_settings_applied", "channels": applied,
                   "errors": errors})
        return {"ok": not errors, "applied": applied, "errors": errors}

    def apply_logo_settings(self, ch: int) -> dict:
        """로고 설정 저장 직후 — 그 채널 워커에 바로 반영한다(소스 재연결 없음)."""
        w = self.workers.get(ch)
        if w is None:
            raise ValueError("없는 채널입니다")
        return {"ch": ch, "logo": w.apply_logo_settings()}

    def set_logo_reference(self, ch: int, img) -> dict:
        """참조 로고 등록 — 검출기가 저장하고 설정에 등록 여부를 기록한다."""
        w = self.workers.get(ch)
        if w is None:
            raise ValueError("없는 채널입니다")
        res = w.logo_detector.save_reference(img)
        self.config.set_logo_reference(ch, True)
        return {"ch": ch, **res}

    def capture_logo_reference(self, ch: int, region=None) -> dict:
        """지금 화면에서 로고 자리(region)를 잘라 참조 로고로 등록한다."""
        w = self.workers.get(ch)
        if w is None:
            raise ValueError("없는 채널입니다")
        frame = w.snapshot_frame()
        if frame is None:
            raise ValueError("지금 화면이 없습니다 — 신호가 들어오는지 확인하세요")
        if region is None:
            region = w.logo_cfg.get("region")
        if region:
            try:
                x, y, rw, rh = (float(v) for v in region)
            except (TypeError, ValueError):
                raise ValueError("region은 [x, y, w, h] 숫자 4개입니다")
            h, wd = frame.shape[:2]
            crop = frame[int(y * h):int((y + rh) * h), int(x * wd):int((x + rw) * wd)]
        else:
            crop = frame
        if crop is None or crop.size == 0:
            raise ValueError("자를 자리가 화면 밖에 있습니다")
        res = w.logo_detector.save_reference(crop)
        self.config.set_logo_reference(ch, True)
        return {"ch": ch, **res}

    def remove_logo_reference(self, ch: int) -> dict:
        w = self.workers.get(ch)
        if w is None:
            raise ValueError("없는 채널입니다")
        removed = w.logo_detector.remove_reference()
        self.config.set_logo_reference(ch, False)
        return {"ch": ch, "removed": removed}

    def logo_model_status(self) -> dict:
        from .logo import logo_model_status

        return logo_model_status(STORAGE.models)

    def download_logo_model(self) -> dict:
        from .logo import ensure_logo_model_async

        started = ensure_logo_model_async(STORAGE.models)
        return {"started": started, **self.logo_model_status()}

    def logo_channel_view(self, ch: int) -> dict:
        """로고 탭이 그릴 채널별 로고 상태 — 설정·참조·EPG·지금 측정값."""
        w = self.workers.get(ch)
        if w is None:
            raise ValueError("없는 채널입니다")
        cfg = self.config.logo_config(ch)
        epg_now, epg_source, epg_title = None, "none", ""
        if (cfg.get("schedule") or {}).get("mode") == "epg":
            try:
                epg_now, epg_source, epg_title = self.config.epg.program_now(ch)
            except Exception:                              # noqa: BLE001 — 상태만
                pass
        return {"ch": ch, "badge": self.config.channel(ch)["badge"],
                "logo": cfg, "logo_mode": getattr(w, "logo_mode", "off"),
                "logo_epg": {"program_now": epg_now, "source": epg_source,
                             "title": epg_title},
                "logo_meas": {k: (w.frame_meas or {}).get(k)
                              for k in ("logo_seen", "logo_score", "logo_missing_sec",
                                        "logo_backend", "logo_configured")},
                "reference_url": (f"/media/logos/ch{ch}.png"
                                  if w.logo_detector.has_reference() else None),
                "model": w.logo_detector.model_status()}

    def set_alarm_on(self, on: bool) -> dict:
        """알람 켜기/끄기 — 끄면 텔레그램·팝업만 멈추고 판정·클립은 계속된다."""
        state = self.config.set_alarm_on(bool(on))
        self._log({"event": "alarm_on", "on": state})
        return {"alarm_on": state}

    def set_program_mode(self, on: bool) -> dict:
        """프로그램 모드 켜기/끄기 — "program" 방식 채널의 로고 검사가 함께 바뀐다."""
        mode = self.config.set_program_mode(bool(on))
        self._log({"event": "program_mode", "on": mode})
        return {"program_mode": mode}

    def epg_status(self) -> dict:
        """EPG(편성표) 소스 상태 — 어떤 소스를 쓰고 있는지 화면에 보여 준다."""
        try:
            return self.config.epg.status()
        except Exception:
            return {"sources": [], "log": []}

    def refresh_epg(self) -> dict:
        """EPG(편성표) 지금 새로 가져오기 — 홈페이지 구조가 바뀌었으면 실패 로그가 남는다."""
        try:
            return self.config.epg.refresh(force=True)
        except Exception as exc:                       # noqa: BLE001 — 화면에 사유만
            return {"ok": False, "error": str(exc)[:200]}

    def apply_preview_profile(self) -> dict:
        """화질·부하 모드 저장 직후 — 실행 중인 모든 채널에 바로 반영한다(소스 재연결 없음)."""
        applied: list[int] = []
        errors: list[dict] = []
        prof = self.config.preview_profile_spec()
        for ch, w in list(self.workers.items()):
            try:
                w.apply_preview_profile()
                applied.append(ch)
            except Exception as exc:                 # noqa: BLE001 — 한 채널 실패가 나머지를 막지 않게
                errors.append({"ch": ch, "error": str(exc)[:200]})
        self._log({"event": "preview_profile_applied", "profile": prof.get("key"),
                   "channels": applied, "errors": errors})
        return {"ok": not errors, "applied": applied, "errors": errors,
                "profile": prof}

    def set_fault(self, ch: int, kind: str, on: bool) -> dict:
        w = self.workers.get(ch)
        if not w:
            raise ValueError("없는 채널입니다")
        w.set_fault(kind, on)
        return {"ch": ch, "kind": kind, "on": on, "faults": sorted(w.faults)}

    def set_demo_cut(self, ch: int, on: bool = True) -> dict:
        """데모용 신호 강제 끊김 — 켜면 무신호 확정→판정→계통도→알람까지 실제 흐름을 탄다."""
        w = self.workers.get(ch)
        if not w:
            raise ValueError("없는 채널입니다")
        w.set_demo_cut(bool(on))
        self._log({"event": "demo_cut", "ch": ch, "on": bool(on)})
        return {"ch": ch, "on": bool(on), "demo_cut": bool(w.demo_cut),
                "faults": sorted(w.faults), "status": w.status}

    def demo_cuts(self) -> list[int]:
        """지금 신호를 끊어 둔 채널 번호."""
        return sorted(ch for ch, w in self.workers.items() if getattr(w, "demo_cut", False))

    def clear_faults(self) -> None:
        for w in self.workers.values():
            w.clear_faults()

    def set_source(self, ch: int, path: str, origin: str = "") -> dict:
        """소스(파일·URL) 지정 — 채널의 입력 종류·모드도 함께 파일로 맞춘다."""
        w = self.workers.get(ch)
        c = self.config.set_source(ch, path, origin=origin)
        if w is not None:
            for k in ("source", "kind", "mode", "origin", "device", "format_code", "port_no"):
                w.cfg[k] = c[k]
            w.reload(path=c["source"], mode="file", origin=c.get("origin", ""),
                     kind=c.get("kind", "file"))
        return c

    def set_input(self, ch: int, mode: str, device: str = "", format_code: str = "") -> dict:
        """v1.0.2 호출 방식(모드만) — 파일 모드 / DeckLink 모드 전환."""
        c = self.config.set_input(ch, mode, device, format_code)
        self._apply_input(ch, c)
        return c

    def apply_input(self, ch: int, kind: str = "", path: str = "", device: str = "",
                    format_code: str = "", port_no=None) -> dict:
        """입력 종류별 적용 — 파일·URL은 먼저 해석하고, 저장은 채널 단위로 원자적."""
        from .sources import resolve as resolve_source

        if kind == "decklink":
            c = self.config.set_input(ch, kind="decklink", device=device,
                                      format_code=format_code, port_no=port_no)
        elif kind == "sample":
            c = self.config.set_input(ch, kind="sample", port_no=port_no)
        elif kind in ("file", "url"):
            raw = str(path or "").strip()
            if not raw:
                raise ValueError("경로나 URL이 필요합니다")
            resolved, _note = resolve_source(raw)
            c = self.config.set_input(ch, kind=kind, source=resolved,
                                      origin=(raw if resolved != raw else ""),
                                      port_no=port_no)
        else:
            raise ValueError("입력 종류는 테스트 영상·로컬 파일·URL·SDI 보드 중 하나입니다")
        self._apply_input(ch, c)
        return {"ok": True, "ch": ch, "channel": c}

    def apply_inputs(self, specs: list[dict]) -> dict:
        """여러 채널 일괄 적용 — 실제 성공·실패를 채널별로 집계해 돌려준다."""
        applied: list[int] = []
        errors: list[dict] = []
        for spec in specs or []:
            if not isinstance(spec, dict):
                errors.append({"ch": 0, "error": "채널 설정 형식이 잘못되었습니다"})
                continue
            try:
                ch = int(spec.get("ch"))
            except (TypeError, ValueError):
                errors.append({"ch": 0, "error": "채널 번호가 없습니다"})
                continue
            if not self.config.has_channel(ch):
                errors.append({"ch": ch, "error": "없는 채널입니다"})
                continue
            try:
                self.apply_input(ch, kind=str(spec.get("kind") or ""),
                                 path=str(spec.get("path") or spec.get("url") or ""),
                                 device=str(spec.get("device") or ""),
                                 format_code=str(spec.get("format_code") or ""),
                                 port_no=spec.get("port_no"))
                applied.append(ch)
            except ValueError as exc:
                errors.append({"ch": ch, "error": str(exc)})
        return {"ok": not errors, "applied": applied, "errors": errors,
                "summary": {"ok": len(applied), "fail": len(errors)},
                "warnings": self.config.port_warnings(),
                "warning_text": self.config.port_warnings_text()}

    def set_all_inputs(self, mode: str, devices: list[str] | None = None) -> dict:
        if mode not in ("file", "decklink"):
            raise ValueError("mode는 file 또는 decklink")
        if mode == "file":
            specs = [{"ch": ch, "kind": "sample"} for ch in range(1, 9)]
        else:
            docs = devices or []
            specs = [{"ch": ch, "kind": "decklink", "port_no": ch,
                      "device": (docs[ch - 1] if len(docs) >= ch else "")}
                     for ch in range(1, 9)]
        return self.apply_inputs(specs)

    def _apply_input(self, ch: int, c: dict) -> None:
        w = self.workers[ch]
        for k in ("mode", "device", "format_code", "source", "origin", "kind", "port_no"):
            w.cfg[k] = c[k]
        w.reload(path=c["source"], mode=c["mode"], device=c["device"],
                 format_code=c["format_code"], origin=c.get("origin", ""),
                 kind=c.get("kind", w.cfg.get("kind", "")))

    def input_view(self, ch: int) -> dict:
        """입력 탭이 바로 그릴 수 있는 채널 입력 정보(적용 직후 응답에도 쓴다)."""
        c = self.config.channel(ch)
        w = self.workers.get(ch)
        return {"ch": ch, "badge": c["badge"], "title": c["title"],
                "kind": c["kind"], "mode": c["mode"], "source": c["source"],
                "source_name": (Path(w.path).name if w and w.path else ""),
                "device": c["device"], "format_code": c["format_code"],
                "origin": c["origin"], "port_no": c["port_no"],
                "input_state": (_input_state(w) if w else
                                {"state": "error", "text": "오류", "detail": "수신기 없음"})}

    # ---------------- 저장 ----------------
    def _save_incidents(self, day: str | None = None) -> None:
        """이력을 날짜 파일에 저장한다. day를 주면 그 날짜 파일에 쓴다.

        v1.2.2 — 락은 '데이터 복사·정규화'까지만 잡고 JSON 변환·파일 쓰기는 밖에서 한다.
        v1.2.3 — 저장 전용 락으로 파일 쓰기를 직렬화하고, 스냅샷 번호가 더 새로운
        저장이 이미 끝났으면 늦게 도착한 옛 스냅샷을 건너뛴다. 임시 파일은 저장마다
        고유 이름을 쓰고, 교체가 실패하면 재시도한 뒤 실패를 기록한다.
        """
        target = day or self._today
        path = STORAGE.incidents / f"{target}.json"
        with self._lock:
            raw_incidents = list(self.incidents) if isinstance(self.incidents, list) else []
            # 저장할 때도 기본값을 채워, 깨진 옛 기록이 다음 실행에서 다시 문제를 만들지 않게 한다.
            data = [{k: v for k, v in _normalize_incident(i, index).items()
                     if not k.startswith("_")}
                    for index, i in enumerate(raw_incidents) if isinstance(i, dict)]
            self._save_seq += 1
            seq = self._save_seq
        with self._save_lock:
            if seq <= self._save_written.get(path, 0):
                return
            try:
                text = json.dumps(data, ensure_ascii=False, indent=2)
            except Exception as exc:
                self._log({"event": "incidents_save_error", "date": target,
                           "error": f"json: {str(exc)[:200]}", "attempts": 0})
                return
            last_exc: Exception | None = None
            for attempt in range(3):
                tmp_name: str | None = None
                try:
                    fd, tmp_name = tempfile.mkstemp(prefix=f".{target}.", suffix=".tmp",
                                                    dir=str(path.parent))
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        f.write(text)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp_name, path)   # 읽는 쪽에서 반쯤 쓰인 JSON을 보지 않도록
                    self._save_written[path] = seq
                    return
                except Exception as exc:
                    last_exc = exc
                    if tmp_name:
                        try:
                            os.unlink(tmp_name)
                        except Exception:
                            pass
                    if attempt < 2:
                        time.sleep(0.05 * (attempt + 1))
            self._log({"event": "incidents_save_error", "date": target,
                       "error": str(last_exc)[:200], "attempts": 3})

    def _load_today(self) -> None:
        path = STORAGE.incidents / f"{self._today}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = []
        if not isinstance(data, list):
            data = []
        # 전날 장애가 오늘 파일/이력에 섞이지 않도록 시작 날짜로 걸러 낸다.
        # 시작 시각이 빠진 깨진 기록은 오늘 파일에 있던 것으로 보고 기본값으로 살린다.
        kept = []
        for index, raw in enumerate(data):
            if not isinstance(raw, dict):
                continue
            if _incident_day(raw) != self._today and _incident_text(raw.get("started_at")):
                continue
            kept.append(_normalize_incident(raw, index))
        dropped = len(data) - len(kept)
        if dropped:
            self._log({"event": "incidents_day_filter", "date": self._today, "dropped": dropped})
        self.incidents = kept
        for inc in self.incidents:
            inc.setdefault("_key", tuple(sorted(i["type"] for i in inc.get("issues", []))))
            inc.setdefault("_sig", _signature(inc.get("issues", [])))
            if inc.get("status") == "진행":
                inc["status"] = "종료"

    def _log(self, payload: dict) -> None:
        try:
            payload = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), **payload}
            with self._event_log.open("a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _clips_changed(self) -> None:
        """클립 개수가 바뀌었음을 서버에 알린다(콜백이 없어도 감시는 그대로)."""
        cb = getattr(self, "on_clips_changed", None)
        if cb is not None:
            try:
                cb()
            except Exception:                              # noqa: BLE001 — 캐시 무효화 실패가 저장을 막지 않게
                pass

    def _cleanup(self) -> None:
        days = int(self.config.settings.get("retention_days", 30))
        cutoff = time.time() - days * 86400
        deleted_clips = False
        # v1.1.4 — 폴더당 한 번에 최대 2000개까지만 훑는다. 파일이 수천 개 쌓여도
        # 시작·자정 정리가 느려지지 않게 하고, 나머지는 다음 정리 때 본다.
        for folder in (STORAGE.clips, STORAGE.snapshots, STORAGE.graphs,
                       STORAGE.reports, STORAGE.incidents):
            try:
                for n, p in enumerate(folder.iterdir()):
                    if n >= 2000:
                        break
                    if p.is_file() and p.stat().st_mtime < cutoff:
                        p.unlink()
                        if folder == STORAGE.clips:
                            deleted_clips = True
            except Exception:
                pass
        if deleted_clips:
            self._clips_changed()
