"""프로그램 시작점 — 내장 웹 서버를 띄우고 앱 창(또는 브라우저)으로 화면을 연다.

    python -m sdi_monitor                 # 앱 창(설치형) · 소스 실행은 브라우저
    python -m sdi_monitor --browser       # 브라우저로 열기
    python -m sdi_monitor --window        # 독립 앱 창 강제(pywebview)
    python -m sdi_monitor --dual-monitor  # 듀얼 모니터 — 멀티뷰어 + 계통도 전용 두 번째 창
    python -m sdi_monitor --no-browser    # 화면 없이 서버만(시험·원격 접속용)
    python -m sdi_monitor --port 8090

같은 사내망의 휴대폰·태블릿은 콘솔에 표시되는 http://<PC IP>:8080 으로 접속한다.
창을 닫으면 서버·수신 스레드를 모두 정리하고 프로세스를 끝내 재실행이 바로 된다.

v1.0.8부터
  · 한 PC에서 프로그램은 하나만 뜬다(중복 실행하면 기존 화면을 앞으로 가져오고 끝난다).
  · 브라우저 모드에서는 마지막 화면이 끊긴 뒤 15초가 지나면 스스로 끝난다
    (`--browser-idle-exit 0`으로 끌 수 있고, `--no-browser` 서버 전용 모드에서는 끈다).
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time

import uvicorn

from .config import APP_TITLE, STORAGE, VERSION, Config
from .netutil import all_ips, lan_ip, qr_png
from .server import create_app

BROWSER_IDLE_EXIT_SEC = 15.0     # 마지막 화면이 끊긴 뒤 이만큼 지나면 스스로 종료(브라우저 모드)


def _port_in_use(host: str, port: int) -> bool:
    """포트를 이미 쓰고 있는지 — 연결이 되면(듣는 서버) 사용 중, 아니면 바인딩으로 확인.

    윈도우·맥에서는 SO_REUSEADDR을 주면 127.0.0.1에 잡힌 포트도 0.0.0.0으로 다시 바인딩돼
    '비어 있다'고 잘못 나온다. 그래서 연결 시도로 먼저 확인하고, 바인딩은 옵션 없이 한다.
    """
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def _free_port(host: str, port: int, tries: int = 20) -> int:
    for i in range(tries):
        if not _port_in_use(host, port + i):
            return port + i
    return port


def _serve(app, host: str, port: int):
    """uvicorn 서버를 스레드로 띄운다 — (server, thread). 시험에서 갈아 끼울 수 있게 분리."""
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port,
                                           log_level="warning", access_log=False))
    thread = threading.Thread(target=server.run, name="uvicorn", daemon=True)
    thread.start()
    return server, thread


def _wait_started(server, server_thread, seconds: float = 15.0) -> str:
    """서버가 응답할 때까지 기다린다 — 'started' | 'dead'(스레드 종료) | 'timeout'."""
    deadline = time.time() + max(0.0, seconds)
    while time.time() < deadline:
        if getattr(server, "started", False):
            return "started"
        if server_thread is not None and not server_thread.is_alive():
            return "dead"
        time.sleep(0.05)
    return "started" if getattr(server, "started", False) else "timeout"


def _browser_idle_guard(engine, idle_sec: float, on_idle, stop_evt: threading.Event) -> None:
    """브라우저 모드 — 마지막 화면이 끊긴 뒤 idle_sec초 동안 재접속이 없으면 종료한다.

    한 번도 화면이 붙은 적이 없으면(브라우저가 아직 안 열린 경우) 끝내지 않는다.
    """
    while not stop_evt.is_set():
        time.sleep(1.0)
        try:
            if engine.clients > 0:
                continue
            last = float(getattr(engine, "last_client_at", 0.0) or 0.0)
            if last and time.time() - last >= idle_sec:
                on_idle()
                return
        except Exception:                                    # noqa: BLE001 — 감시만 하는 스레드
            return


def _existing_instance(inst, log_step) -> int | None:
    """이미 실행 중인 인스턴스 처리 — 끝내야 하면 종료 코드를, 계속 시작하면 None을 준다."""
    from . import instance

    inst.acquire()
    if inst.acquired:
        return None                       # 이 프로세스가 첫 인스턴스 — 정상 시작
    other = instance.detect()
    if other and other.get("responsive"):
        log_step("이미 실행 중", f"PID {other.get('pid')} · {other.get('url')}")
        instance.request_raise(other.get("url", ""))
        return 0
    # 시작 중이거나 종료 중 — 잠금이 풀릴 때까지 몇 초 기다린다.
    deadline = time.time() + instance.WAIT_START_SEC
    while time.time() < deadline:
        time.sleep(0.5)
        inst.acquire()
        if inst.acquired:
            log_step("기존 인스턴스 종료 확인", "이어서 시작")
            return None
        other = instance.detect()
        if other and other.get("responsive"):
            instance.request_raise(other.get("url", ""))
            return 0
    log_step("이미 실행 중일 수 있습니다", "기존 인스턴스가 응답하지 않아 시작하지 못했습니다")
    return 1


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    # v1.1.16 — HTTPS 인증서(certifi)를 가장 먼저 물린다. yt-dlp·OpenCV·PyAV·FFmpeg가
    # 모두 이 환경변수를 보고 인증서를 찾으므로, 맥(.app)에서 https 주소가 '무신호'로
    # 떨어지던 문제가 여기서 막힌다. (자세한 사정은 sdi_monitor/certs.py)
    try:
        from .certs import configure as _configure_certs

        _configure_certs()
    except Exception:                                          # noqa: BLE001 — 시작을 막지는 않는다
        pass

    ap = argparse.ArgumentParser(description=f"{APP_TITLE} v{VERSION}")
    ap.add_argument("--host", default="", help="바인딩 주소 (기본 0.0.0.0)")
    ap.add_argument("--port", type=int, default=0, help="포트 (기본 8080)")
    ap.add_argument("--no-browser", action="store_true",
                    help="화면을 열지 않고 서버만 실행(시험·원격 접속용)")
    ap.add_argument("--browser", action="store_true", help="브라우저로 열기(앱 창 대신)")
    ap.add_argument("--window", action="store_true", help="독립 앱 창(pywebview)으로 열기")
    ap.add_argument("--dual-monitor", action="store_true",
                    help="듀얼 모니터 — 멀티뷰어 창과 계통도 전용 두 번째 창을 함께 열기"
                         " (설정 [화면 표시]의 듀얼 모니터와 같은 동작)")
    ap.add_argument("--runtime", default="", help="런타임 폴더(클립·이력) 경로 지정")
    ap.add_argument("--lan", action="store_true", help="사내망 접속 주소·QR을 먼저 표시")
    ap.add_argument("--browser-idle-exit", type=float, default=BROWSER_IDLE_EXIT_SEC,
                    metavar="N", help="브라우저 모드에서 마지막 화면이 끊긴 뒤 N초 뒤 자동 종료"
                                      " (0이면 끔, 기본 15)")
    ap.add_argument("--allow-multiple", action="store_true",
                    help="중복 실행 허용(시험·여러 인스턴스 비교용)")
    ap.add_argument("--version", action="version", version=f"{APP_TITLE} v{VERSION}")
    ap.add_argument("--self-check", action="store_true",
                    help="자원·라이브러리·데이터 폴더를 점검하고 종료(설치 확인)")
    args = ap.parse_args(argv)

    if args.self_check:
        from .selfcheck import run_self_check
        return run_self_check()

    if args.runtime:
        os.environ["SDI_MONITOR_RUNTIME"] = args.runtime
        # config는 import 시점에 데이터 폴더를 잡아 두므로, --runtime은 그 자리에서 바꿔 준다.
        try:
            from pathlib import Path as _Path

            STORAGE.set_root(_Path(args.runtime).expanduser())
        except Exception:                                    # noqa: BLE001
            pass

    from . import startup

    startup.install_excepthooks()
    startup.log_step("시작", f"v{VERSION} · " + ("설치형" if getattr(sys, "frozen", False)
                                                 else "소스 실행"))

    def log_step(step: str, detail: str = "") -> None:
        print(f"  {step}" + (f" — {detail}" if detail else ""))
        startup.log_step(step, detail)

    # --- 중복 실행 방지: 이미 떠 있으면 새로 띄우지 않는다.
    from . import instance

    single = instance.SingleInstance()
    if not args.allow_multiple and os.environ.get("SDI_MONITOR_SINGLE", "1") != "0":
        code = _existing_instance(single, log_step)
        if code is not None:
            single.release()
            return code

    try:
        config = Config()
        log_step("설정 로드", str(STORAGE.runtime))
        host = args.host or config.settings["web"].get("host", "0.0.0.0")
        want_port = args.port or int(config.settings["web"].get("port", 8080))
        port = _free_port("0.0.0.0", want_port)
        config.settings["web"]["port"] = port
        log_step("포트 선택", f"{port}" + ("" if port == want_port else f" ({want_port} 사용 중)"))
        port_note = ("  " if port == want_port else
                     f"  (포트 {want_port}가 사용 중이라 {port}로 열었습니다)")

        app = create_app(config)
        engine = app.state.engine
        url = f"http://127.0.0.1:{port}"
        lan = f"http://{lan_ip()}:{port}"
        try:
            qr_png(lan)
        except Exception:
            pass

        print("=" * 66)
        print(f"  {APP_TITLE}  v{VERSION}")
        print("=" * 66)
        print(f"  PC 화면      : {url}{port_note}")
        print(f"  사내망 접속  : {lan}   (휴대폰·태블릿, 설치 없음)")
        if len(all_ips()) > 1:
            print(f"  다른 IP      : {', '.join(all_ips())}")
        print(f"  QR 코드      : {STORAGE.runtime / 'qr.png'}  (설정 화면에도 표시)")
        print(f"  데이터 폴더  : {STORAGE.runtime}")
        print("  종료         : 앱 창을 닫거나 화면 위 [프로그램 종료], 또는 이 창에서 Ctrl+C")
        print("=" * 66)

        server, server_thread = _serve(app, host, port)
        status = _wait_started(server, server_thread, 15.0)
        # 15초가 지났다고 바로 끝내지 않는다 — 오류 창에서 ‘계속 기다리기 / 종료’를 묻는다.
        while status == "timeout" and server_thread.is_alive() \
                and not getattr(server, "started", False):
            log_step("서버 시작 지연", "15초 안에 응답 없음 — 계속 기다릴지 묻습니다")
            if not startup.ask_continue(
                    "SDI Monitor — 서버 시작이 늦습니다",
                    f"내장 서버가 15초 안에 응답하지 않았습니다(포트 {port}).\n"
                    f"백신·방화벽 검사 때문에 늦어지는 경우가 있습니다.\n\n"
                    f"[계속 기다리기]를 고르면 더 기다립니다.",
                    path=startup.log_path()):
                break
            status = _wait_started(server, server_thread, 15.0)
        if status != "started" and not getattr(server, "started", False):
            reason = ("서버가 시작되기 전에 멈췄습니다(다른 프로그램이 포트를 쓰는지 확인)."
                      if status == "dead" else
                      f"서버가 15초 안에 응답하지 않았습니다(포트 {port}).")
            log_step("서버 시작 실패", reason)
            try:
                server.should_exit = True
            except Exception:                            # noqa: BLE001
                pass
            startup.show_error(
                "SDI Monitor — 서버를 시작하지 못했습니다",
                f"{reason}\n\n· 포트 {port}를 다른 프로그램이 쓰고 있지 않은지 확인해 주세요.\n"
                f"· 이미 실행 중인 SDI Monitor 창이 있지 않은지 확인해 주세요"
                f"(있으면 그 창을 쓰면 됩니다).\n"
                f"· 같은 오류가 계속되면 아래 로그 파일을 담당자에게 보내 주세요.",
                path=startup.log_path())
            return 1

        log_step("서버 시작", url)
        instance.write_instance(port, version=VERSION)

        def _on_close(reason: str = "창 닫힘") -> None:
            with _close_lock:
                if _closed.is_set():
                    return
                _closed.set()
            log_step("종료 단계", reason)
            from .desktop import shutdown
            shutdown(server=server, engine=engine, server_thread=server_thread)

        app.state.server = server
        app.state.shutdown_hook = lambda: _on_close("화면의 [프로그램 종료]")

        stop_guard = threading.Event()
        _closed = threading.Event()          # 종료 단계는 한 번만 기록한다
        _close_lock = threading.Lock()

        # 설치형(.exe·.app)은 독립 앱 창, 소스 실행은 브라우저가 기본이다.
        from .desktop import diagram_window_url, run_dual_windows, run_window, webview_available
        frozen = bool(getattr(sys, "frozen", False))
        want_window = (not args.no_browser and not args.browser) and (args.window or frozen)
        # v1.1.5 — 듀얼 모니터: 설정 또는 --dual-monitor면 계통도 전용 두 번째 창도 연다.
        dual = bool(args.dual_monitor or config.display_settings().get("dual_monitor"))
        if want_window:
            log_step("창 열기", "앱 창(pywebview)" + (" · 듀얼 모니터" if dual else ""))
            if not webview_available():
                log_step("앱 창 사용 불가", "pywebview 없음 → 브라우저")
                print("  앱 창(pywebview)을 쓸 수 없어 브라우저로 엽니다.")
            elif dual and run_dual_windows(url, f"{APP_TITLE} v{VERSION}"):
                stop_guard.set()
                _on_close()          # 메인 창이 닫혔다 — 정리하고 끝낸다
                return 0
            elif not dual and run_window(url, f"{APP_TITLE} v{VERSION}"):
                stop_guard.set()
                _on_close()          # 창이 닫혔다 — 정리하고 끝낸다
                return 0
            else:
                # 창을 못 열었으면 그 사실을 알리고 브라우저로 넘어간다.
                log_step("앱 창 열기 실패", "브라우저로 전환")
                print("  앱 창을 열지 못해 브라우저로 엽니다.")
                startup.show_error(
                    "SDI Monitor — 앱 창을 열지 못했습니다",
                    "앱 창(pywebview/WebView2)을 열지 못해 브라우저로 엽니다.\n"
                    "브라우저가 열리지 않으면 아래 주소를 직접 열어 주세요.\n"
                    f"  {url}\n\n"
                    "Windows에서는 ‘Microsoft Edge WebView2 런타임’을 설치하면 앱 창으로 뜹니다.",
                    path=startup.log_path())

        if not args.no_browser:
            from .sysenv import open_in_browser
            log_step("화면 열기", "브라우저")
            threading.Timer(1.0, lambda: open_in_browser(url)).start()
            # v1.1.5 — 브라우저 모드에서도 듀얼 모니터면 계통도 탭을 하나 더 연다.
            if dual:
                threading.Timer(1.6, lambda: open_in_browser(diagram_window_url(url))).start()
            # 브라우저 탭을 닫으면 서버가 남지 않도록 — 마지막 화면이 끊긴 뒤 N초면 종료.
            if args.browser_idle_exit and args.browser_idle_exit > 0:
                threading.Thread(target=_browser_idle_guard,
                                 args=(engine, float(args.browser_idle_exit),
                                       lambda: _on_close("브라우저 화면이 끊김"), stop_guard),
                                 name="browser-idle", daemon=True).start()

        try:
            while server_thread.is_alive():
                server_thread.join(0.5)
        except KeyboardInterrupt:
            pass
        stop_guard.set()
        _on_close("Ctrl+C·서버 종료")
        return 0
    finally:
        try:
            single.release()
        except Exception:                                    # noqa: BLE001
            pass


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    raise SystemExit(main())
