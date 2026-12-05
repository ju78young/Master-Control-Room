"""프로그램 시작점 — PC에서 실행하면 내장 웹 서버를 띄우고 브라우저를 연다.

    python -m sdi_monitor                # 기본 0.0.0.0:8080, 브라우저 자동 열기
    python -m sdi_monitor --port 8090 --no-browser

같은 사내망의 휴대폰·태블릿은 콘솔에 표시되는 http://<PC IP>:8080 으로 접속한다.
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time

import uvicorn

from .config import APP_TITLE, RUNTIME_DIR, VERSION, Config
from .netutil import all_ips, lan_ip, qr_png
from .server import create_app


def _free_port(host: str, port: int, tries: int = 10) -> int:
    for i in range(tries):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind((host, port + i))
            return port + i
        except OSError:
            continue
        finally:
            s.close()
    return port


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description=f"{APP_TITLE} v{VERSION}")
    ap.add_argument("--host", default="", help="바인딩 주소 (기본 0.0.0.0)")
    ap.add_argument("--port", type=int, default=0, help="포트 (기본 8080)")
    ap.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않음")
    ap.add_argument("--runtime", default="", help="런타임 폴더(클립·이력) 경로 지정")
    ap.add_argument("--lan", action="store_true", help="사내망 접속 주소·QR을 먼저 표시")
    ap.add_argument("--version", action="version", version=f"{APP_TITLE} v{VERSION}")
    ap.add_argument("--self-check", action="store_true",
                    help="자원·라이브러리·데이터 폴더를 점검하고 종료(설치 확인)")
    args = ap.parse_args(argv)

    if args.self_check:
        from .selfcheck import run_self_check
        return run_self_check()

    config = Config()
    host = args.host or config.settings["web"].get("host", "0.0.0.0")
    want_port = args.port or int(config.settings["web"].get("port", 8080))
    port = _free_port("0.0.0.0", want_port)
    config.settings["web"]["port"] = port

    app = create_app(config)
    url = f"http://127.0.0.1:{port}"
    lan = f"http://{lan_ip()}:{port}"
    try:
        qr_png(lan)
    except Exception:
        pass

    print("=" * 66)
    print(f"  {APP_TITLE}  v{VERSION}")
    print("=" * 66)
    print(f"  PC 화면      : {url}")
    print(f"  사내망 접속  : {lan}   (휴대폰·태블릿, 설치 없음)")
    if len(all_ips()) > 1:
        print(f"  다른 IP      : {', '.join(all_ips())}")
    print(f"  QR 코드      : {RUNTIME_DIR / 'qr.png'}  (설정 화면에도 표시)")
    print(f"  데이터 폴더  : {RUNTIME_DIR}")
    print(f"  종료         : 이 창에서 Ctrl+C")
    print("=" * 66)

    if not args.no_browser:
        from .sysenv import open_in_browser
        threading.Timer(1.5, lambda: open_in_browser(url)).start()

    uvicorn.run(app, host=host, port=port, log_level="warning", access_log=False)
    # OpenCV/PyAV가 만든 C++ 스레드가 남아 종료 시 abort 메시지를 내는 경우가 있어,
    # 종료 처리는 엔진(lifespan shutdown)에서 이미 끝냈으므로 곧바로 빠져나간다.
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
