"""독립 앱 창(pywebview)과 종료 수명.

v1.0.5부터 조정실 PC에서는 브라우저 탭이 아니라 **하나의 앱 창**으로 뜬다
(macOS WebKit · Windows Edge WebView2). 창을 닫으면 그 안에서 돌던 uvicorn 서버와
채널 수신 스레드를 모두 정리하고 프로세스를 끝내므로, 곧바로 다시 실행해도 포트가
막히지 않는다(예전에는 브라우저만 닫히고 서버가 남아 재실행이 안 됐다).

pywebview가 없는 환경(리눅스 개발·헤드리스·시험)에서는 `run_window()`가 False를
돌려주고, 부르는 쪽(`__main__`)이 브라우저 또는 서버 전용 모드로 물러난다.
"""
from __future__ import annotations

import os
import sys
import time
from typing import Callable, Optional


def webview_module():
    """pywebview 모듈 — 없으면 None(설치 안 됨·GUI 라이브러리 없음)."""
    try:
        import webview  # type: ignore

        return webview
    except Exception:                                        # noqa: BLE001 — 없으면 폴백
        return None


def webview_available() -> bool:
    return webview_module() is not None


def shutdown(server=None, engine=None, server_thread: Optional[object] = None,
             wait: float = 3.0, exit_func: Callable[[int], None] = os._exit,
             code: int = 0) -> None:
    """창을 닫았을 때의 정리 — 서버 종료 신호 → 수신 스레드 종료 → 프로세스 끝.

    exit_func를 바꿔 끼우면 시험에서 실제 종료 없이 호출 순서만 확인할 수 있다.
    """
    if server is not None:
        try:
            server.should_exit = True
        except Exception:                                    # noqa: BLE001
            pass
    if engine is not None:
        try:
            engine.stop()
        except Exception:                                    # noqa: BLE001 — 정리는 끝까지
            pass
    # uvicorn이 소켓을 닫고 스레드가 끝날 때까지 잠깐 기다린다(포트 즉시 반납).
    th = server_thread
    if th is not None:
        try:
            deadline = time.time() + max(0.2, wait)
            while getattr(th, "is_alive", lambda: False)() and time.time() < deadline:
                time.sleep(0.05)
        except Exception:                                    # noqa: BLE001
            pass
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:                                        # noqa: BLE001
        pass
    exit_func(code)


def run_window(url: str, title: str = "SDI 주조정실 출력 감시", size=(1440, 900),
               on_closed: Optional[Callable[[], None]] = None,
               module=None) -> bool:
    """앱 창을 띄우고 닫힐 때까지 기다린다. 창을 못 열면 False(폴백 신호)."""
    webview = module or webview_module()
    if webview is None:
        return False
    try:
        window = webview.create_window(title, url, width=int(size[0]), height=int(size[1]),
                                       min_size=(880, 560), confirm_close=False,
                                       background_color="#05070a")
    except Exception:                                        # noqa: BLE001 — 폴백
        return False
    events = getattr(window, "events", None)
    if events is not None and hasattr(events, "closed"):
        def _closed() -> None:
            if on_closed is not None:
                on_closed()

        events.closed += _closed
    from .sysenv import hide_console, show_console

    try:
        hide_console()          # 윈도우: 앱 창 뒤의 검은 콘솔을 숨긴다
        webview.start()
        return True
    except Exception:                                        # noqa: BLE001 — 폴백
        show_console()
        return False
