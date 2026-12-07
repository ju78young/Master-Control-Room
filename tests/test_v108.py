"""v1.0.8 시험 — 종료 속도·중복 실행 방지·화면 종료 단추.

브라우저에서 실제로 눌러 보는 시험은 `tools/verify_v108_ui.py`가 하고, 여기서는

  1) 8채널·16채널에서 엔진 종료가 **하나의 예산(2.5초)** 안에 끝나는지
     (join이 멈춰 있는 가짜 worker로 — 채널마다 3초씩 쌓이지 않는지),
  2) `desktop.shutdown()`이 무엇이 멈춰 있어도 **하드 데드라인(4초)** 안에 끝나는지,
  3) 두 번째 실행이 기존 인스턴스를 찾아내는지 / 죽은 PID의 흔적은 무시하는지,
  4) [프로그램 종료]가 로컬 요청만 받고 `/api/shutdown`으로 끝나는지
를 확인한다.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import desktop, instance, server as server_mod
from sdi_monitor import config as cfgmod
from sdi_monitor.config import BASE_DIR, STORAGE, Config
from sdi_monitor.engine import MonitorEngine
from sdi_monitor.server import create_app

STATIC = BASE_DIR / "static"


@pytest.fixture
def store(tmp_path, monkeypatch):
    """데이터 폴더를 시험용 임시 폴더로 — 실제 runtime/을 건드리지 않는다."""
    monkeypatch.setenv("SDI_MONITOR_HOME", str(tmp_path / "home"))
    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    yield tmp_path / "data"
    STORAGE.set_root(old)


# ---------------------------------------------------------------- 1) 종료 예산
class _StuckWorker:
    """stop 신호는 받지만 join이 오래 걸리는 수신 스레드 흉내.

    join은 넘겨받은 시간만큼만 기다린다(실제 스레드와 같다) — 그래서 남은 예산이
    0이 되면 더 기다리지 않고 돌아와야 한다.
    """

    def __init__(self, events: list, name: str) -> None:
        self.events = events
        self.name = name
        self.stopped = 0

    def stop(self) -> None:
        self.stopped += 1
        self.events.append(("stop", self.name))

    def join(self, timeout: float | None = None) -> None:
        self.events.append(("join", self.name))
        time.sleep(min(max(0.0, float(timeout or 0.0)), 30.0))


def _fake_incident(ch: int, ts: float) -> dict:
    return {"id": f"INC-TEST-CH{ch}", "ch": ch, "badge": f"CH{ch}", "title": f"채널 {ch}",
            "started_at": datetime.now().astimezone().isoformat(), "started_ts": ts,
            "status": "진행", "verdict": {"cause": "무신호", "rule": "정상"}, "issues": []}


def _engine_with_stuck_workers(count: int, open_incs: int = 4):
    eng = MonitorEngine(Config())
    events: list = []
    eng.workers = {ch: _StuckWorker(events, f"CH{ch}") for ch in range(1, count + 1)}
    eng.incidents = [_fake_incident(ch, time.time() - 5) for ch in range(1, open_incs + 1)]
    eng.open_incidents = {i["ch"]: i for i in eng.incidents}
    calls = {"save": 0, "report": 0}
    eng._save_incidents = lambda *a, **k: calls.__setitem__("save", calls["save"] + 1)
    eng._write_report = lambda *a, **k: calls.__setitem__("report", calls["report"] + 1)
    return eng, events, calls


@pytest.mark.parametrize("count", [8, 16])
def test_engine_stop_finishes_within_one_budget(store, count):
    """8채널이든 16채널이든 종료는 채널 수와 무관하게 예산 안에서 끝난다."""
    eng, events, calls = _engine_with_stuck_workers(count)
    t0 = time.time()
    eng.stop()
    elapsed = time.time() - t0
    assert elapsed < 4.0, f"{count}채널 종료가 {elapsed:.2f}초 걸렸습니다"
    # 신호는 먼저 전부 — 첫 join보다 늦게 stop을 받은 채널이 없다.
    kinds = [k for k, _ in events]
    assert kinds.count("stop") == count
    assert kinds.index("join") > max(i for i, k in enumerate(kinds) if k == "stop")
    assert all(w.stopped == 1 for w in eng.workers.values())
    # 열린 장애 4건을 닫아도 저장·리포트는 한 번씩만
    assert calls == {"save": 1, "report": 1}
    assert not eng.open_incidents
    assert all(i["status"] == "종료" for i in eng.incidents)


def test_engine_stop_is_repeatable_without_extra_report(store):
    eng, _events, calls = _engine_with_stuck_workers(8, open_incs=1)
    eng.stop(timeout=0.2)
    eng.stop(timeout=0.2)
    assert calls["save"] == 2          # 저장은 부를 때마다(이력이 비었으니 한 줄)
    assert calls["report"] == 1        # 리포트는 첫 종료에서만


def test_desktop_shutdown_hits_hard_deadline(store):
    """엔진이 멈춰 있어도 정해진 시간(4초) 안에 프로세스를 끝낸다."""
    blocked = threading.Event()
    order: list = []

    class SlowEngine:
        def stop(self):
            order.append("engine.stop")
            blocked.wait(20)

    class FakeServer:
        should_exit = False

    srv = FakeServer()
    exits: list = []

    def exit_func(code):
        exits.append((code, time.time()))

    th = threading.Thread(
        target=lambda: desktop.shutdown(server=srv, engine=SlowEngine(), hard_deadline=2.0,
                                        exit_func=exit_func),
        daemon=True)
    t0 = time.time()
    th.start()
    for _ in range(60):
        if exits:
            break
        time.sleep(0.05)
    assert exits, "하드 데드라인 안에 끝나지 않았습니다"
    assert time.time() - t0 < 2.8
    assert exits[0][0] == 0
    assert srv.should_exit is True and order == ["engine.stop"]
    blocked.set()
    th.join(3.0)


# ---------------------------------------------------------------- 2) 중복 실행
class _HealthHandler(BaseHTTPRequestHandler):
    payload = {"ok": True, "version": "1.0.8", "uptime": 3}

    def do_GET(self):  # noqa: N802
        body = json.dumps(self.payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def health_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _HealthHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def test_detects_running_instance(store, health_server):
    instance.write_instance(health_server, pid=os.getpid())
    found = instance.detect()
    assert found and found["responsive"] is True and found["alive"] is True
    assert found["url"] == f"http://127.0.0.1:{health_server}"
    assert found["port"] == health_server


def test_ignores_dead_pid_leftover(store):
    instance.write_instance(1, pid=999_999_999)     # 죽은 PID의 흔적만 남은 상태
    assert instance.detect() is None
    # lock 파일만 남아 있어도 잠금은 잡힌다(프로세스가 죽으면 OS가 풀어 준다)
    instance.lock_path().write_text("999999999", encoding="utf-8")
    one = instance.SingleInstance()
    assert one.acquire() is True
    one.release()


def test_second_instance_sees_the_first(store):
    first = instance.SingleInstance()
    assert first.acquire() is True
    try:
        second = instance.SingleInstance()
        assert second.acquire() is False, "두 번째 인스턴스가 잠금을 잡았습니다"
        assert instance.resolve(second, wait_sec=0.2)["action"] == "give_up"
    finally:
        first.release()


def test_resolve_raises_existing_window(store, health_server):
    first = instance.SingleInstance()
    assert first.acquire() is True
    try:
        instance.write_instance(health_server, pid=os.getpid())
        res = instance.resolve(instance.SingleInstance(), wait_sec=0.2)
        assert res["action"] == "raise"
        assert res["other"]["url"].endswith(str(health_server))
    finally:
        first.release()
        instance.clear_instance()


def test_resolve_starts_when_no_instance(store):
    res = instance.resolve(instance.SingleInstance(), wait_sec=0.0)
    assert res["action"] == "start" and res["instance"].acquired is True
    res["instance"].release()


# ---------------------------------------------------------------- 3) 종료 단추·API
def test_shutdown_api_is_local_only(store, monkeypatch):
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    called: list = []
    app = create_app(cfg)
    app.state.shutdown_hook = lambda: called.append(1)

    with TestClient(app) as client:
        r = client.post("/api/shutdown")
        assert r.status_code == 200 and r.json().get("shutting_down") is True
        for _ in range(40):
            if called:
                break
            time.sleep(0.05)
    assert called == [1]

    # 사내망(원격) 화면에서는 거부 — 서버를 남이 끝낼 수 없다.
    monkeypatch.setattr(server_mod, "_is_local", lambda req: False)
    app2 = create_app(Config())
    app2.state.config.settings["telegram"]["mock"] = True
    with TestClient(app2) as client:
        assert client.post("/api/shutdown").status_code == 403


def test_quit_button_is_in_the_top_bar(store):
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert 'id="btn-quit"' in html and "프로그램 종료" in html
    assert "/api/shutdown" in js and "function quitApp" in js
    assert ".btn.quit" in css
    # 화면 상단(도구 묶음) 안에 있어야 한다.
    tools = html.split('<div class="tools">', 1)[1].split("</header>", 1)[0]
    assert 'id="btn-quit"' in tools


def test_browser_idle_guard_exits_only_after_last_client_left(store, monkeypatch):
    """"마지막 화면이 끊긴 뒤 N초"가 지나야 끝난다(붙은 적도 없으면 끝내지 않는다)."""
    from sdi_monitor.__main__ import _browser_idle_guard

    eng = MonitorEngine(Config())
    fired: list = []
    stop_evt = threading.Event()
    th = threading.Thread(target=_browser_idle_guard,
                          args=(eng, 0.4, lambda: fired.append(time.time()), stop_evt),
                          daemon=True)
    th.start()
    time.sleep(1.2)
    assert not fired, "화면이 붙은 적이 없는데 종료했습니다"

    eng.client_connected()
    eng.client_disconnected()
    for _ in range(40):
        if fired:
            break
        time.sleep(0.05)
    assert fired, "마지막 화면이 끊긴 뒤 자동 종료하지 않았습니다"
    stop_evt.set()


# ---------------------------------------------------------------- 4) 실패 알리기 (B)
def test_startup_log_writes_steps_with_time(store):
    from sdi_monitor import startup

    startup.log_step("설정 로드", "/tmp/data")
    startup.log_step("서버 시작", "http://127.0.0.1:8080")
    text = startup.log_path().read_text(encoding="utf-8")
    assert "설정 로드 — /tmp/data" in text
    assert "서버 시작 — http://127.0.0.1:8080" in text
    assert text.splitlines()[0].startswith("[20")     # [시각] 단계 — 설명


def test_startup_log_keeps_five_rotations(store):
    from sdi_monitor import startup

    p = startup.log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x" * 40, encoding="utf-8")
    for _ in range(8):
        startup.rotate(p, max_bytes=10, keep=5)
        p.write_text("y" * 40, encoding="utf-8")
    assert p.exists()
    for i in range(1, 6):
        assert p.with_name(f"{p.name}.{i}").exists(), f"{i}번 회전 파일이 없습니다"
    assert not p.with_name(f"{p.name}.6").exists(), "회전 파일이 5개를 넘었습니다"


def test_error_dialog_gets_message_and_log_path(store):
    from sdi_monitor import startup

    got: list = []

    def fake_dialog(title, text, buttons, default):
        got.append((title, text, list(buttons), default))
        return "확인"

    ok = startup.show_error("서버 실패", "포트를 확인하세요", dialog=fake_dialog)
    assert ok is True
    title, text, buttons, _default = got[0]
    assert "서버 실패" in title
    assert "포트를 확인하세요" in text
    assert str(startup.log_path()) in text            # 로그 파일 경로가 함께 안내된다
    assert buttons == ["확인"]


def test_ask_continue_reads_the_button(store):
    from sdi_monitor import startup

    def dialog_keep(title, text, buttons, default):
        assert buttons == ["계속 기다리기", "종료"]
        return "계속 기다리기"

    def dialog_quit(title, text, buttons, default):
        return "종료"

    assert startup.ask_continue("늦음", "15초 안에 응답 없음", dialog=dialog_keep) is True
    assert startup.ask_continue("늦음", "15초 안에 응답 없음", dialog=dialog_quit) is False


def test_server_start_failure_shows_error_and_logs(store, monkeypatch):
    """서버를 못 띄우면 오류 창을 띄우고 startup.log에 남긴 뒤 return 1."""
    import sdi_monitor.__main__ as runner
    from sdi_monitor import startup

    dialogs: list = []
    monkeypatch.setattr(startup, "show_error",
                        lambda title, message, path=None, dialog=None:
                        dialogs.append((title, message, path)) or True)
    prev_hook = sys.excepthook

    class _DeadServer:
        started = False
        should_exit = False

    class _DeadThread:
        def is_alive(self):
            return False

    monkeypatch.setattr(runner, "_serve",
                        lambda app, host, port: (_DeadServer(), _DeadThread()))
    try:
        code = runner.main(["--no-browser", "--allow-multiple",
                            "--port", str(_free_local_port())])
    finally:
        sys.excepthook = prev_hook
    assert code == 1
    assert dialogs and "서버를 시작하지 못했습니다" in dialogs[0][0]
    assert "이미 실행 중" in dialogs[0][1]           # 흔한 원인을 함께 안내
    log_text = startup.log_path().read_text(encoding="utf-8")
    assert "서버 시작 실패" in log_text


def test_unhandled_exception_is_logged_with_traceback(store):
    from sdi_monitor import startup

    shown: list = []
    prev = sys.excepthook
    startup.install_excepthooks(dialog=lambda *a, **k: shown.append(a) or "확인")
    try:
        try:
            raise RuntimeError("트레이스백 시험")
        except RuntimeError:
            sys.excepthook(*sys.exc_info())
    finally:
        sys.excepthook = prev
    text = startup.log_path().read_text(encoding="utf-8")
    assert "처리되지 않은 예외 — RuntimeError" in text
    assert "Traceback" in text and "트레이스백 시험" in text
    assert shown, "오류 창이 뜨지 않았습니다"


def test_thread_exception_is_logged(store):
    from sdi_monitor import startup

    prev_sys, prev_th = sys.excepthook, threading.excepthook
    startup.install_excepthooks(show_dialog=False)
    try:
        try:
            raise ValueError("수신 스레드 오류")
        except ValueError:
            info = sys.exc_info()
        args = type("Args", (), {})()
        args.exc_type, args.exc_value, args.exc_traceback = info
        args.thread = threading.Thread(name="CH3-video")
        threading.excepthook(args)
    finally:
        sys.excepthook, threading.excepthook = prev_sys, prev_th
    text = startup.log_path().read_text(encoding="utf-8")
    assert "스레드 예외(CH3-video) — ValueError" in text
    assert "수신 스레드 오류" in text


def test_cleanup_runs_in_background(store, monkeypatch):
    """시작 경로에서 오래된 파일 정리를 빼고 백그라운드 스레드로 — 서버가 먼저 뜬다."""
    from sdi_monitor import engine as engmod

    class DummyWorker:
        def __init__(self, cfg, config):
            self.status = "ok"
            self.issues = []
            self.faults = set()
            self.frame_meas = {}
            self.audio_meas = {}

        def start(self):
            pass

        def stop(self):
            pass

        def join(self, timeout=None):
            pass

        def watchdog(self):
            return False

    monkeypatch.setattr(engmod, "ChannelWorker", DummyWorker)
    monkeypatch.setattr(engmod, "warm_up", lambda: None)
    seen: list = []
    eng = MonitorEngine(Config())
    monkeypatch.setattr(eng, "_cleanup",
                        lambda: seen.append(threading.current_thread().name))
    eng.start()
    try:
        for _ in range(40):
            if seen:
                break
            time.sleep(0.05)
    finally:
        eng.stop(timeout=0.2)
    assert seen and seen[0] == "cleanup", "정리가 시작 스레드에서 그대로 돌았습니다"


def test_hide_console_only_hides_own_console(monkeypatch):
    """PowerShell·cmd·CI에서 돌 때(콘솔 프로세스 2개 이상)는 콘솔을 숨기지 않는다."""
    import sys as _sys

    from sdi_monitor import sysenv

    src = (BASE_DIR / "sdi_monitor" / "sysenv.py").read_text(encoding="utf-8")
    assert "GetConsoleProcessList" in src
    assert "should_hide_console" in src

    is_win = _sys.platform.startswith("win")
    monkeypatch.setattr(sysenv, "console_process_count", lambda: 2)
    assert sysenv.should_hide_console() is False          # 터미널과 함께 쓰는 콘솔
    sysenv.hide_console()                                 # 숨기지 않고 조용히 지나간다
    monkeypatch.setattr(sysenv, "console_process_count", lambda: 1)
    assert sysenv.should_hide_console() is is_win        # 전용 콘솔은 윈도우에서만 숨긴다
    monkeypatch.setattr(sysenv, "console_process_count", lambda: 2)
    sysenv.show_console()


def _free_local_port() -> int:
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ---------------------------------------------------------------- 5) 버전·배포 이름
def test_version_matches_build_metadata():
    """설치기·버전 정보·릴리즈 노트가 지금 VERSION과 같은 이름을 쓰는지.

    판이 올라가도 같은 규칙을 보도록 고정값은 두지 않는다 — v1.0.9 고정값은
    tests/test_v109.py가 본다.
    """
    from sdi_monitor.config import VERSION

    assert f'VERSION = "{VERSION}"' in (BASE_DIR / "sdi_monitor" / "config.py").read_text(
        encoding="utf-8")
    assert f'"{VERSION}"' in (BASE_DIR / "packaging" / "windows" / "SDI_Monitor.iss").read_text(
        encoding="utf-8-sig")
    info = (BASE_DIR / "packaging" / "windows" / "version_info.txt").read_text(encoding="utf-8-sig")
    nums = tuple(str(n) for n in (VERSION.split(".") + ["0", "0"])[:4])
    assert "filevers=(" + ", ".join(nums) + ")" in info
    assert f"'FileVersion', '{VERSION}'" in info
    assert (BASE_DIR / f"RELEASE_NOTES_v{VERSION}.md").exists()


def test_release_notes_explain_shutdown_and_startup():
    text = (BASE_DIR / "RELEASE_NOTES_v1.0.8.md").read_text(encoding="utf-8")
    for needle in ("프로그램 종료", "4초", "중복 실행", "startup.log", "오류 창",
                   "계속 기다리기", "PowerShell", "브라우저"):
        assert needle in text, needle


def test_update_notes_are_in_readme():
    from sdi_monitor.config import VERSION

    text = (BASE_DIR / "README.md").read_text(encoding="utf-8")
    assert f"RELEASE_NOTES_v{VERSION}.md" in text
    assert f"SDI_Monitor-Setup-v{VERSION}.exe" in text
