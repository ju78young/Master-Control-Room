"""프로그램 시작점 — 내장 웹 서버를 띄우고 앱 창(또는 브라우저)으로 화면을 연다.

    python -m sdi_monitor                 # 앱 창(설치형) · 소스 실행은 브라우저
    python -m sdi_monitor --browser       # 브라우저로 열기
    python -m sdi_monitor --window        # 독립 앱 창 강제(pywebview)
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

    ap = argparse.ArgumentParser(description=f"{APP_TITLE} v{VERSION}")
    ap.add_argument("--host", default="", help="바인딩 주소 (기본 0.0.0.0)")
    ap.add_argument("--port", type=int, default=0, help="포트 (기본 8080)")
    ap.add_argument("--no-browser", action="store_true",
                    help="화면을 열지 않고 서버만 실행(시험·원격 접속용)")
    ap.add_argument("--browser", action="store_true", help="브라우저로 열기(앱 창 대신)")
    ap.add_argument("--window", action="store_true", help="독립 앱 창(pywebview)으로 열기")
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

    def log_step(step: str, detail: str = "") -> None:
        print(f"  {step}" + (f" — {detail}" if detail else ""))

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
        host = args.host or config.settings["web"].get("host", "0.0.0.0")
        want_port = args.port or int(config.settings["web"].get("port", 8080))
        port = _free_port("0.0.0.0", want_port)
        config.settings["web"]["port"] = port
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
        if status == "timeout":
            # 15초가 지났다고 바로 끝내지 않는다 — 서버 스레드가 살아 있으면 계속 기다릴 수 있다.
            while server_thread.is_alive() and not getattr(server, "started", False):
                print("  서버가 15초 안에 응답하지 않았습니다 — 계속 기다립니다.")
                status = _wait_started(server, server_thread, 15.0)
                if status != "timeout":
                    break
                break
        if status != "started" and not getattr(server, "started", False):
            print(f"  서버를 시작하지 못했습니다 — 포트 {port} 상태를 확인하세요.")
            try:
                server.should_exit = True
            except Exception:                                # noqa: BLE001
                pass
            return 1

        instance.write_instance(port, version=VERSION)

        def _on_close() -> None:
            from .desktop import shutdown
            shutdown(server=server, engine=engine, server_thread=server_thread)

        app.state.server = server
        app.state.shutdown_hook = _on_close

        stop_guard = threading.Event()

        # 설치형(.exe·.app)은 독립 앱 창, 소스 실행은 브라우저가 기본이다.
        from .desktop import run_window, webview_available
        frozen = bool(getattr(sys, "frozen", False))
        want_window = (not args.no_browser and not args.browser) and (args.window or frozen)
        if want_window:
            if not webview_available():
                print("  앱 창(pywebview)을 쓸 수 없어 브라우저로 엽니다.")
            elif run_window(url, f"{APP_TITLE} v{VERSION}"):
                stop_guard.set()
                _on_close()          # 창이 닫혔다 — 정리하고 끝낸다
                return 0
            else:
                print("  앱 창을 열지 못해 브라우저로 엽니다.")

        if not args.no_browser:
            from .sysenv import open_in_browser
            threading.Timer(1.0, lambda: open_in_browser(url)).start()
            # 브라우저 탭을 닫으면 서버가 남지 않도록 — 마지막 화면이 끊긴 뒤 N초면 종료.
            if args.browser_idle_exit and args.browser_idle_exit > 0:
                threading.Thread(target=_browser_idle_guard,
                                 args=(engine, float(args.browser_idle_exit), _on_close,
                                       stop_guard),
                                 name="browser-idle", daemon=True).start()

        try:
            while server_thread.is_alive():
                server_thread.join(0.5)
        except KeyboardInterrupt:
            pass
        stop_guard.set()
        _on_close()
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
