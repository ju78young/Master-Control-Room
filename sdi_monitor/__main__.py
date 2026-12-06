"""프로그램 시작점 — 내장 웹 서버를 띄우고 앱 창(또는 브라우저)으로 화면을 연다.

    python -m sdi_monitor                 # 앱 창(설치형) · 소스 실행은 브라우저
    python -m sdi_monitor --browser       # 브라우저로 열기
    python -m sdi_monitor --window        # 독립 앱 창 강제(pywebview)
    python -m sdi_monitor --no-browser    # 화면 없이 서버만(시험·원격 접속용)
    python -m sdi_monitor --port 8090

같은 사내망의 휴대폰·태블릿은 콘솔에 표시되는 http://<PC IP>:8080 으로 접속한다.
창을 닫으면 서버·수신 스레드를 모두 정리하고 프로세스를 끝내 재실행이 바로 된다.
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
    ap.add_argument("--version", action="version", version=f"{APP_TITLE} v{VERSION}")
    ap.add_argument("--self-check", action="store_true",
                    help="자원·라이브러리·데이터 폴더를 점검하고 종료(설치 확인)")
    args = ap.parse_args(argv)

    if args.self_check:
        from .selfcheck import run_self_check
        return run_self_check()

    if args.runtime:
        os.environ["SDI_MONITOR_RUNTIME"] = args.runtime

    config = Config()
    host = args.host or config.settings["web"].get("host", "0.0.0.0")
    want_port = args.port or int(config.settings["web"].get("port", 8080))
    port = _free_port("0.0.0.0", want_port)
    config.settings["web"]["port"] = port
    port_note = ("" if port == want_port else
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
    print("  종료         : 앱 창을 닫거나 이 창에서 Ctrl+C")
    print("=" * 66)

    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port,
                                           log_level="warning", access_log=False))
    server_thread = threading.Thread(target=server.run, name="uvicorn", daemon=True)
    server_thread.start()
    for _ in range(300):
        if server.started or not server_thread.is_alive():
            break
        time.sleep(0.05)
    if not server.started:
        print(f"  서버를 시작하지 못했습니다 — 포트 {port} 상태를 확인하세요.")
        return 1

    def _on_close() -> None:
        from .desktop import shutdown
        shutdown(server=server, engine=engine, server_thread=server_thread)

    # 설치형(.exe·.app)은 독립 앱 창, 소스 실행은 브라우저가 기본이다.
    from .desktop import run_window, webview_available
    frozen = bool(getattr(sys, "frozen", False))
    want_window = (not args.no_browser and not args.browser) and (args.window or frozen)
    if want_window:
        if not webview_available():
            print("  앱 창(pywebview)을 쓸 수 없어 브라우저로 엽니다.")
        elif run_window(url, f"{APP_TITLE} v{VERSION}"):
            _on_close()          # 창이 닫혔다 — 정리하고 끝낸다
            return 0
        else:
            print("  앱 창을 열지 못해 브라우저로 엽니다.")

    if not args.no_browser:
        from .sysenv import open_in_browser
        threading.Timer(1.0, lambda: open_in_browser(url)).start()

    try:
        while server_thread.is_alive():
            server_thread.join(0.5)
    except KeyboardInterrupt:
        pass
    _on_close()
    return 0


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    raise SystemExit(main())
