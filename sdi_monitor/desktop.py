"""독립 앱 창(pywebview)과 종료 수명.

v1.0.5부터 조정실 PC에서는 브라우저 탭이 아니라 **하나의 앱 창**으로 뜬다
(macOS WebKit · Windows Edge WebView2). 창을 닫으면 그 안에서 돌던 uvicorn 서버와
채널 수신 스레드를 모두 정리하고 프로세스를 끝내므로, 곧바로 다시 실행해도 포트가
막히지 않는다(예전에는 브라우저만 닫히고 서버가 남아 재실행이 안 됐다).

v1.0.8부터는 **하드 데드라인**을 둔다. 무엇 하나가 응답하지 않아 정리가 늘어져도
정해진 시간(기본 4초)이 지나면 프로세스를 끝내므로, 창을 닫은 뒤 작업 관리자에
`SDI_Monitor.exe`가 남아 있지 않다.

pywebview가 없는 환경(리눅스 개발·헤드리스·시험)에서는 `run_window()`가 False를
돌려주고, 부르는 쪽(`__main__`)이 브라우저 또는 서버 전용 모드로 물러난다.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from typing import Callable, Optional

# 정리 단계(서버 종료 신호 → 엔진 종료 → 서버 스레드 대기)를 통틀어 기다리는 최대 시간.
SHUTDOWN_HARD_DEADLINE = 4.0

_WINDOW = None          # 열려 있는 앱 창(pywebview) — 이미 실행 중일 때 앞으로 가져오는 데 쓴다


def webview_module():
    """pywebview 모듈 — 없으면 None(설치 안 됨·GUI 라이브러리 없음)."""
    try:
        import webview  # type: ignore

        return webview
    except Exception:                                        # noqa: BLE001 — 없으면 폴백
        return None


def webview_available() -> bool:
    return webview_module() is not None


def _flush() -> None:
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:                                        # noqa: BLE001
        pass


def shutdown(server=None, engine=None, server_thread: Optional[object] = None,
             wait: float = 1.2, exit_func: Callable[[int], None] = os._exit,
             code: int = 0, hard_deadline: Optional[float] = None) -> None:
    """창을 닫았을 때의 정리 — 서버 종료 신호 → 수신 스레드 종료 → 프로세스 끝.

    순서(should_exit → engine.stop → os._exit)는 그대로 두고, **워치독 스레드**를 하나 둬
    전체 정리가 hard_deadline(기본 4초)을 넘으면 무엇이 남았든 끝낸다.
    exit_func를 바꿔 끼우면 시험에서 실제 종료 없이 호출 순서만 확인할 수 있다.
    """
    limit = SHUTDOWN_HARD_DEADLINE if hard_deadline is None else float(hard_deadline)
    # wait를 크게 주는 시험(예: 서버 스레드를 실제로 내리는 시험)에서는 그보다 넉넉히 잡는다.
    limit = max(limit, float(wait) + 1.0)
    finished = threading.Event()

    def _force() -> None:
        if finished.wait(max(0.5, limit)):
            return
        try:
            from . import startup

            startup.log_step("종료 지연 — 강제 종료",
                             f"{limit:.1f}초 안에 정리가 끝나지 않아 프로세스를 끝냅니다")
        except Exception:                                    # noqa: BLE001
            pass
        _flush()
        exit_func(code)          # 정해진 시간을 넘겼다 — 남은 것을 기다리지 않는다

    threading.Thread(target=_force, name="shutdown-watchdog", daemon=True).start()
    try:
        try:
            from . import instance

            instance.mark_stopping()
        except Exception:                                    # noqa: BLE001 — 알림용일 뿐
            pass
        if server is not None:
            try:
                server.should_exit = True
            except Exception:                                # noqa: BLE001
                pass
        if engine is not None:
            try:
                engine.stop()
            except Exception:                                # noqa: BLE001 — 정리는 끝까지
                pass
        # uvicorn이 소켓을 닫고 스레드가 끝날 때까지 잠깐 기다린다(포트 즉시 반납).
        th = server_thread
        if th is not None:
            try:
                deadline = time.time() + max(0.2, min(float(wait), max(0.2, limit - 0.2)))
                while getattr(th, "is_alive", lambda: False)() and time.time() < deadline:
                    time.sleep(0.05)
            except Exception:                                # noqa: BLE001
                pass
        try:
            from . import instance

            instance.clear_instance()
        except Exception:                                    # noqa: BLE001
            pass
        try:
            from . import startup

            startup.log_step("종료 완료", "서버·수신 스레드 정리")
        except Exception:                                    # noqa: BLE001
            pass
        _flush()
    finally:
        finished.set()
    exit_func(code)


def diagram_window_url(base_url: str) -> str:
    """두 번째 모니터용 계통도 창 주소 — 같은 서버, 계통도 보기 전용.

    메인 창과 같은 서버·같은 채널 상태를 실시간으로 공유한다(별도 서버 없음).
    """
    base = (base_url or "").rstrip("/")
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}view=diagram&dual=1"


def run_dual_windows(url: str, title: str = "SDI 주조정실 출력 감시",
                     size=(1440, 900), on_closed: Optional[Callable[[], None]] = None,
                     module=None) -> bool:
    """듀얼 모니터 — 멀티뷰어 창 + 계통도 전용 두 번째 창을 함께 띄운다.

    메인 창(멀티뷰어)이 닫히면 on_closed → 서버·수신 정리로 이어진다.
    계통도 창만 닫히면 그 창만 닫히고 멀티뷰어 감시는 그대로 돈다.
    pywebview가 없으면 False(부르는 쪽이 브라우저로 물러난다).
    """
    webview = module or webview_module()
    if webview is None:
        return False
    try:
        main = webview.create_window(title, url, width=int(size[0]), height=int(size[1]),
                                     min_size=(880, 560), confirm_close=False,
                                     background_color="#05070a")
        diagram = webview.create_window(f"{title} — 계통도", diagram_window_url(url),
                                        width=int(size[0]), height=int(size[1]),
                                        min_size=(880, 560), confirm_close=False,
                                        background_color="#05070a")
    except Exception:                                        # noqa: BLE001 — 폴백
        return False
    events = getattr(main, "events", None)
    if events is not None and hasattr(events, "closed"):
        def _closed() -> None:
            if on_closed is not None:
                on_closed()

        events.closed += _closed
    from .sysenv import hide_console, show_console

    global _WINDOW
    _WINDOW = main
    try:
        hide_console()          # 윈도우: 앱 창 뒤의 검은 콘솔을 숨긴다
        webview.start()
        return True
    except Exception:                                        # noqa: BLE001 — 폴백
        show_console()
        return False
    finally:
        _WINDOW = None


def run_window(url: str, title: str = "SDI 주조정실 출력 감시", size=(1440, 900),
               on_closed: Optional[Callable[[], None]] = None,
               module=None) -> bool:
    """앱 창을 띄우고 닫힐 때까지 기다린다. 창을 못 열면 False(폴백 신호)."""
    global _WINDOW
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

    _WINDOW = window
    try:
        hide_console()          # 윈도우: 앱 창 뒤의 검은 콘솔을 숨긴다
        webview.start()
        return True
    except Exception:                                        # noqa: BLE001 — 폴백
        show_console()
        return False
    finally:
        _WINDOW = None


def raise_window() -> bool:
    """이미 떠 있는 앱 창을 앞으로 가져온다 — 두 번째 실행이 기존 인스턴스에 보내는 요청.

    pywebview 창이 없으면(브라우저 모드 등) False를 돌려주고, 부르는 쪽이 브라우저를 연다.
    """
    win = _WINDOW
    if win is None:
        return False
    for name in ("restore", "show"):
        try:
            fn = getattr(win, name, None)
            if callable(fn):
                fn()
        except Exception:                                    # noqa: BLE001 — 최선만 다한다
            pass
    if sys.platform.startswith("win"):
        try:
            import ctypes

            native = getattr(win, "native", None)
            hwnd = getattr(native, "Handle", None) or getattr(native, "handle", None)
            if hwnd:
                ctypes.windll.user32.ShowWindow(int(hwnd), 9)          # SW_RESTORE
                ctypes.windll.user32.SetForegroundWindow(int(hwnd))    # type: ignore[attr-defined]
        except Exception:                                    # noqa: BLE001
            pass
    return True
