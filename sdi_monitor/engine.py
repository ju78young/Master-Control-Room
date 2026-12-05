"""감시 엔진 — 8채널 상태 대조, 장애 확정·이력·증거·알림.

계획서 VIII·IX·X장의 흐름(수신→분석→판정·대조→증거→표시·알림)을 한 곳에서 돌린다.
0.2초 주기로 8채널 상태를 모아 장애 발생·지속·복구를 판정하고, 확정 순간 스냅샷과
텔레그램 문자를, 10초 뒤에는 20초 클립·라우드니스 그래프를 남긴다.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from .analysis import ISSUE_META
from .channel import ChannelWorker
from .config import (CLIP_DIR, GRAPH_DIR, INCIDENT_DIR, LOG_DIR, REPORT_DIR, RUNTIME_DIR,
                     SNAP_DIR, VERSION)
from .netutil import lan_ip
from .notifier import TelegramNotifier, format_incident
from .recorder import loudness_graph, save_snapshot, warm_up, write_clip
from .verdict import judge

GRADE_TEXT = {1: "1등급", 2: "2등급", 0: "경고"}


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S%z")


class MonitorEngine:
    def __init__(self, config) -> None:
        self.config = config
        self.started_at = time.time()
        self.workers: dict[int, ChannelWorker] = {}
        self.notifier = TelegramNotifier(config)
        self.clients = 0
        self.incidents: list[dict] = []
        self.open_incidents: dict[int, dict] = {}
        self._last_notified: dict[tuple[int, str], float] = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._loop_thread: threading.Thread | None = None
        self._timers: list[threading.Timer] = []
        self._today = datetime.now().strftime("%Y-%m-%d")
        self._event_log = LOG_DIR / "events.jsonl"

    # ---------------- 수명 ----------------
    def start(self) -> None:
        self._load_today()
        for ch in range(1, 9):
            w = ChannelWorker(self.config.channel(ch), self.config)
            self.workers[ch] = w
            w.start()
        self._cleanup()
        threading.Thread(target=warm_up, name="mpl-warmup", daemon=True).start()
        self._loop_thread = threading.Thread(target=self._loop, name="engine", daemon=True)
        self._loop_thread.start()

    def stop(self) -> None:
        self._stop.set()
        for t in self._timers:
            t.cancel()
        for w in self.workers.values():
            w.stop()
        for w in self.workers.values():
            try:
                w.join(3.0)
            except Exception:
                pass
        with self._lock:
            for inc in list(self.open_incidents.values()):
                self._close_incident(inc, datetime.now().astimezone())

    # ---------------- 본체 ----------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as exc:  # 엔진은 어떤 경우에도 멈추지 않는다
                self._log({"event": "engine_error", "error": str(exc)[:300]})
            time.sleep(0.2)

    def _tick(self) -> None:
        today = datetime.now().strftime("%Y-%m-%d")
        if today != self._today:
            self._today = today
            self._save_incidents()
            with self._lock:
                self.incidents = []
                self.open_incidents = {}
            self._load_today()
            self._cleanup()

        states = {}
        for ch, w in self.workers.items():
            states[ch] = w.status

        for ch, w in self.workers.items():
            issues = list(w.issues)
            key = tuple(sorted(i["type"] for i in issues))
            with self._lock:
                inc = self.open_incidents.get(ch)
                if issues and inc is None:
                    self._open_incident(ch, issues, states)
                elif not issues and inc is not None:
                    self._close_incident(inc, datetime.now().astimezone())
                elif issues and inc is not None:
                    if key != tuple(inc.get("_key", ())):
                        self._close_incident(inc, datetime.now().astimezone())
                        self._open_incident(ch, issues, states)
                    else:
                        primary = issues[0]
                        inc["duration_sec"] = max(primary.get("sec", 0), inc.get("duration_sec", 0))
                        inc["evidence"] = {"frame": w.frame_meas, "audio": w.audio_meas}

    # ---------------- 장애 이력 ----------------
    def _open_incident(self, ch: int, issues: list[dict], states: dict[int, str]) -> dict:
        now = datetime.now().astimezone()
        w = self.workers[ch]
        cfg = self.config.channel(ch)
        primary = sorted(issues, key=lambda i: i["grade"])[0]
        verdict = judge(ch, primary.get("label", ""), states)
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
            "evidence": {"frame": w.frame_meas, "audio": w.audio_meas},
            "snapshot": None,
            "clip": None,
            "graph": None,
            "notified": None,
            "notify_result": None,
            "clip_state": "예약",
            "_key": tuple(sorted(i["type"] for i in issues)),
        }
        snap = f"snapshots/{inc_id}.jpg"
        if save_snapshot(w.ring.latest() or w.jpeg or b"", RUNTIME_DIR / snap):
            inc["snapshot"] = snap
        self.incidents.append(inc)
        self.open_incidents[ch] = inc
        self._log({"event": "incident_open", "id": inc_id, "ch": ch, "type": primary["type"],
                   "grade": primary["grade"], "verdict": verdict.as_dict()})
        self._save_incidents()

        post = float(self.config.settings["alerts"].get("clip_post", 10))
        timer = threading.Timer(post, self._finish_clip, args=(inc_id,))
        timer.daemon = True
        self._timers = [t for t in self._timers if t.is_alive()]
        self._timers.append(timer)
        timer.start()
        if primary["grade"] <= 2:
            threading.Thread(target=self._notify_start, args=(inc,), daemon=True).start()
        else:
            inc["notified"] = "filtered"
        return inc

    def _close_incident(self, inc: dict, now: datetime) -> None:
        inc["status"] = "종료"
        inc["ended_at"] = _iso(now)
        inc["duration_sec"] = round(max(time.time() - inc["started_ts"], 0.0), 1)
        self.open_incidents.pop(inc["ch"], None)
        self._log({"event": "incident_close", "id": inc["id"], "duration": inc["duration_sec"]})
        self._save_incidents()
        self._write_report()

    def _finish_clip(self, inc_id: str) -> None:
        with self._lock:
            inc = next((i for i in self.incidents if i["id"] == inc_id), None)
        if not inc:
            return
        w = self.workers[inc["ch"]]
        pre = float(self.config.settings["alerts"].get("clip_pre", 10))
        post = float(self.config.settings["alerts"].get("clip_post", 10))
        t0 = inc["started_ts"] - pre
        t1 = inc["started_ts"] + post
        frames = w.ring.between(t0, t1)
        clip_rel = f"clips/{inc_id}.mp4"
        clip_path = write_clip(frames, RUNTIME_DIR / clip_rel,
                               fps=float(self.config.settings["alerts"].get("video_fps", 7)),
                               duration=pre + post)
        inc["clip_state"] = "저장" if clip_path else "실패"
        if clip_path:
            inc["clip"] = clip_rel
            inc["clip_seconds"] = round(pre + post, 1)
        graph_rel = f"graphs/{inc_id}.png"
        gp = loudness_graph(w.audio_history(t0 - 10), RUNTIME_DIR / graph_rel,
                            f"{inc['badge']} {inc['title']} — {inc['label']}",
                            marks=[(inc["started_ts"], "장애")])
        if gp:
            inc["graph"] = graph_rel
        self._save_incidents()
        self._write_report()
        self._notify_evidence(inc)

    # ---------------- 알림 ----------------
    def web_url(self) -> str:
        s = self.config.settings["web"]
        port = int(s.get("port", 8080))
        return f"http://{lan_ip()}:{port}"

    def _grade_allowed(self, grade: int) -> bool:
        mg = int(self.config.settings["telegram"].get("min_grade", 2))
        if grade == 0:
            return mg >= 3
        if grade == 2:
            return mg >= 2
        return True

    def _notify_start(self, inc: dict) -> None:
        if not self._grade_allowed(inc["grade"]):
            inc["notified"] = "filtered"
            return
        key = (inc["ch"], inc["type"])
        last = self._last_notified.get(key, 0.0)
        dedupe = float(self.config.settings["alerts"].get("dedupe_seconds", 300))
        if inc["grade"] != 1 and time.time() - last < dedupe:
            inc["notified"] = "묶음(중복 억제)"
            return
        self._last_notified[key] = time.time()
        text = format_incident(inc, self.web_url())
        res = self.notifier.send_text(text)
        inc["notified"] = "발송" if res.get("ok") else "실패"
        inc["notify_result"] = {k: v for k, v in res.items() if k != "text"}
        self._log({"event": "telegram_text", "id": inc["id"], "result": res})
        self._save_incidents()

    def _notify_evidence(self, inc: dict) -> None:
        if inc.get("notified") in ("filtered", "묶음(중복 억제)"):
            return
        tg = self.config.settings["telegram"]
        if not tg.get("enabled"):
            return
        caption = (f"{inc['badge']} {inc['title']} — {inc['label']} "
                   f"{inc['duration_sec']}초 · {inc['verdict'].get('cause', '')}")
        results = {}
        if tg.get("send_photo") and inc.get("snapshot"):
            results["photo"] = self.notifier.send_photo(RUNTIME_DIR / inc["snapshot"], caption)
        if tg.get("send_video") and inc.get("clip"):
            results["video"] = self.notifier.send_video(RUNTIME_DIR / inc["clip"], caption + f" · 클립 {inc.get('clip_seconds')}초")
        if inc.get("graph"):
            results["graph"] = self.notifier.send_photo(RUNTIME_DIR / inc["graph"], caption + " · 라우드니스")
        inc["evidence_result"] = results
        self._save_incidents()

    # ---------------- 조회 ----------------
    def _timecode(self, w: ChannelWorker) -> str:
        d = datetime.fromtimestamp(w.stream_start + w.position)
        frame_no = int((w.position % 1.0) * max(w.fps, 1))
        return f"{d:%H:%M:%S}:{frame_no:02d}"

    def public_incident(self, inc: dict) -> dict:
        out = {k: v for k, v in inc.items() if not k.startswith("_")}
        cfg = self.config.channel(inc["ch"])
        out["title"] = cfg["title"]
        out["badge"] = cfg["badge"]
        out["grade_text"] = GRADE_TEXT.get(inc.get("grade", 2), "2등급")
        out["media"] = {
            "snapshot": f"/media/{inc['snapshot']}" if inc.get("snapshot") else None,
            "clip": f"/media/{inc['clip']}" if inc.get("clip") else None,
            "graph": f"/media/{inc['graph']}" if inc.get("graph") else None,
        }
        return out

    def snapshot(self) -> dict:
        chs = []
        now = time.time()
        for ch in range(1, 9):
            w = self.workers[ch]
            cfg = self.config.channel(ch)
            chs.append({
                "ch": ch,
                "badge": cfg["badge"],
                "title": cfg["title"],
                "node": cfg["node"],
                "sub": cfg["sub"],
                "role": cfg.get("role", "주"),
                "port": cfg.get("port", ""),
                "watch": cfg.get("watch", []),
                "source": (cfg.get("device") or "DeckLink") if cfg.get("mode") == "decklink"
                          else (Path(w.path).name if w.path else ""),
                "mode": cfg.get("mode", "file"),
                "device": cfg.get("device", ""),
                "format": cfg.get("format_code", ""),
                "status": w.status,
                "signal": w.signal_ok,
                "audio_available": w.audio_available,
                "issues": w.issues,
                "forced": sorted(w.faults),
                "metrics": {
                    **(w.frame_meas or {}),
                    "audio": w.audio_meas or {},
                },
                "timecode": self._timecode(w) if w.frame is not None else "--:--:--:--",
                "fps": round(w.fps, 2),
                "video_age_ms": int(max(0.0, now - w.jpeg_ts) * 1000) if w.jpeg_ts else -1,
                "error": w.error,
                "position": round(w.position, 2),
            })
        counts = {"ok": 0, "warn": 0, "fault": 0}
        for c in chs:
            counts[c["status"]] = counts.get(c["status"], 0) + 1
        with self._lock:
            ongoing = [i for i in self.incidents if i.get("status") == "진행"]
            latest = self.public_incident(ongoing[-1]) if ongoing else None
            today_count = sum(1 for i in self.incidents if i.get("grade") in (1, 2))
            recent = [self.public_incident(i) for i in self.incidents[-30:]][::-1]
        web = self.config.settings["web"]
        return {
            "version": VERSION,
            "server_time": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %a"),
            "uptime_sec": int(time.time() - self.started_at),
            "channels": chs,
            "summary": counts,
            "today_count": today_count,
            "latest_incident": latest,
            "incidents": recent,
            "clients": self.clients,
            "web": {
                "url": self.web_url(),
                "qr": "/qr.png",
                "readonly": not bool(web.get("allow_remote_control")),
                "port": int(web.get("port", 8080)),
                "ip": lan_ip(),
            },
            "view": self.config.settings.get("view", "multiview"),
            "telegram": {"mode": self.notifier.mode(),
                         "min_grade": self.config.settings["telegram"].get("min_grade", 2)},
        }

    def incidents_public(self, limit: int = 100) -> list[dict]:
        with self._lock:
            return [self.public_incident(i) for i in self.incidents[::-1][:limit]]

    def report_markdown(self, date: str | None = None) -> str:
        date = date or datetime.now().strftime("%Y-%m-%d")
        path = REPORT_DIR / f"{date}.md"
        if date != self._today and path.exists():
            return path.read_text(encoding="utf-8")
        incs = [i for i in self.incidents if i["started_at"].startswith(date)]
        lines = [f"# {date} SDI 출력 감시 일일 리포트", "",
                 f"- 생성 시각: {datetime.now():%Y-%m-%d %H:%M:%S}",
                 f"- 감시 채널: 8개 (SBS NET main → Master SW 출력 → VANC → 라우드니스 → MUX OUT)",
                 f"- 장애 {sum(1 for i in incs if i['grade'] in (1, 2))}건 · 경고 {sum(1 for i in incs if i['grade'] == 0)}건", "",
                 "| 시각 | 채널 | 증상 | 등급 | 지속 | 판정 | 1차 조치 |",
                 "|---|---|---|---|---|---|---|"]
        for i in incs:
            v = i.get("verdict", {})
            lines.append(f"| {i['started_at'][11:19]} | {i['badge']} {i['title'][:14]} | {i['label']} "
                         f"| {GRADE_TEXT.get(i['grade'])} | {i['duration_sec']}초 | {v.get('cause', '')} "
                         f"| {v.get('action', '')} |")
        if not incs:
            lines.append("| - | - | 이상 없음 | - | - | - | - |")
        lines += ["", "## 채널별 상태", ""]
        for ch in range(1, 9):
            cfg = self.config.channel(ch)
            w = self.workers.get(ch)
            lines.append(f"- {cfg['badge']} {cfg['title']}: {w.status if w else '-'} "
                         f"(소스 {Path(w.path).name if w and w.path else '-'})")
        return "\n".join(lines) + "\n"

    def _write_report(self) -> None:
        date = datetime.now().strftime("%Y-%m-%d")
        try:
            (REPORT_DIR / f"{date}.md").write_text(self.report_markdown(date), encoding="utf-8")
        except Exception:
            pass

    # ---------------- 제어 ----------------
    def set_fault(self, ch: int, kind: str, on: bool) -> dict:
        w = self.workers.get(ch)
        if not w:
            raise ValueError("없는 채널입니다")
        w.set_fault(kind, on)
        return {"ch": ch, "kind": kind, "on": on, "faults": sorted(w.faults)}

    def clear_faults(self) -> None:
        for w in self.workers.values():
            w.clear_faults()

    def set_source(self, ch: int, path: str) -> None:
        w = self.workers[ch]
        self.config.set_source(ch, path)
        w.cfg["source"] = path
        w.reload(path, mode="file")

    def set_input(self, ch: int, mode: str, device: str = "", format_code: str = "") -> dict:
        c = self.config.set_input(ch, mode, device, format_code)
        self._apply_input(ch, c)
        return c

    def set_all_inputs(self, mode: str) -> list[dict]:
        out = self.config.set_all_inputs(mode)
        for c in out:
            self._apply_input(c["ch"], c)
        return out

    def _apply_input(self, ch: int, c: dict) -> None:
        w = self.workers[ch]
        for k in ("mode", "device", "format_code", "source"):
            w.cfg[k] = c[k]
        w.reload(path=c["source"], mode=c["mode"], device=c["device"],
                 format_code=c["format_code"])

    # ---------------- 저장 ----------------
    def _save_incidents(self) -> None:
        with self._lock:
            data = [{k: v for k, v in i.items() if not k.startswith("_")} for i in self.incidents]
        try:
            (INCIDENT_DIR / f"{self._today}.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _load_today(self) -> None:
        path = INCIDENT_DIR / f"{self._today}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = []
        self.incidents = data
        for inc in self.incidents:
            inc.setdefault("_key", tuple(sorted(i["type"] for i in inc.get("issues", []))))
            if inc.get("status") == "진행":
                inc["status"] = "종료"

    def _log(self, payload: dict) -> None:
        try:
            payload = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), **payload}
            with self._event_log.open("a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _cleanup(self) -> None:
        days = int(self.config.settings.get("retention_days", 30))
        cutoff = time.time() - days * 86400
        for folder in (CLIP_DIR, SNAP_DIR, GRAPH_DIR, REPORT_DIR, INCIDENT_DIR):
            try:
                for p in folder.iterdir():
                    if p.is_file() and p.stat().st_mtime < cutoff:
                        p.unlink()
            except Exception:
                pass
