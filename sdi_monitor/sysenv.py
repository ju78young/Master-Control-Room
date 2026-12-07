"""OS 차이를 한곳에 모은다 — Windows / macOS(Apple Silicon) / Linux.

- FFmpeg 실행 파일 찾기(맥 Homebrew 경로, 윈도우 일반 설치 경로 포함)
- 자식 프로세스 생성 옵션(윈도우 콘솔 창 숨김)
- 한글 폰트 후보(그래프·이미지 생성)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

IS_WINDOWS = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")


def find_ffmpeg(configured: str | None = None) -> str | None:
    """설정값 → 환경변수 → 내장 bin → PATH → OS별 일반 경로 순으로 찾는다."""
    env = os.environ.get("SDI_MONITOR_FFMPEG")
    exe = "ffmpeg.exe" if IS_WINDOWS else "ffmpeg"
    base = bundle_dir()
    cands: list[str | None] = [
        configured, env,
        str(base / "bin" / exe),
        str(base / "bin" / "ffmpeg"),
        shutil.which("ffmpeg"),
    ]
    if IS_MAC:
        cands += ["/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/Applications/ffmpeg"]
    if IS_WINDOWS:
        cands += [r"C:\ffmpeg\bin\ffmpeg.exe", r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
                  r"C:\Program Files (x86)\ffmpeg\bin\ffmpeg.exe"]
    for c in cands:
        try:
            if c and Path(c).exists():
                return str(c)
        except OSError:
            continue
    return None


def spawn_kwargs() -> dict:
    """ffmpeg 자식 프로세스 옵션 — 윈도우에서 검은 콘솔 창이 뜨지 않게."""
    kw: dict = {}
    if IS_WINDOWS:
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            kw["startupinfo"] = si
        except Exception:
            pass
    return kw


def bundle_dir() -> Path:
    """PyInstaller로 묶었을 때와 소스 실행 때의 기준 폴더."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


def korean_font_candidates() -> list[str]:
    return [
        # Windows
        r"C:\Windows\Fonts\malgun.ttf",
        r"C:\Windows\Fonts\malgunbd.ttf",
        # macOS
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
        "/System/Library/Fonts/Supplemental/AppleGothic.ttf",
        "/Library/Fonts/NanumGothic.ttf",
        # Linux
        "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.otf",
        "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ]


def open_in_browser(url: str) -> None:
    import webbrowser
    try:
        webbrowser.open(url)
    except Exception:
        pass


def console_process_count() -> int:
    """이 콘솔에 붙어 있는 프로세스 수 — 윈도우가 아니면 0.

    1이면 이 프로그램 전용 콘솔(탐색기에서 실행한 .exe)이고, 2 이상이면 PowerShell·cmd
    안에서 돌고 있다는 뜻이라 **콘솔을 숨기면 사용자의 터미널이 사라진다**.
    """
    if not sys.platform.startswith("win"):
        return 0
    try:
        import ctypes

        arr = (ctypes.c_ulong * 8)()
        n = ctypes.windll.kernel32.GetConsoleProcessList(arr, 8)   # type: ignore[attr-defined]
        return int(n or 0)
    except Exception:                                        # noqa: BLE001
        return 0


def should_hide_console() -> bool:
    """콘솔을 숨겨도 되는 상황인가 — **이 프로세스 전용 콘솔(프로세스 1개)일 때만**.

    PowerShell·cmd·CI처럼 같은 콘솔에 다른 프로세스가 붙어 있으면(2개 이상) 숨기지 않는다.
    """
    if not sys.platform.startswith("win"):
        return False
    return console_process_count() == 1


def hide_console() -> None:
    """윈도우에서 앱 창을 띄울 때 검은 콘솔 창을 숨긴다.

    **이 프로세스 전용 콘솔일 때만** 숨긴다(GetConsoleProcessList 결과 1개).
    PowerShell·cmd에서 직접 실행했을 때 숨기면 사용자가 쓰던 터미널 창이 함께 사라진다.
    """
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        if not should_hide_console():
            return
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()   # type: ignore[attr-defined]
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)       # type: ignore[attr-defined]
    except Exception:                                        # noqa: BLE001
        pass


def show_console() -> None:
    """콘솔을 다시 보이게(앱 창 열기가 실패해 브라우저로 물러날 때)."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        hwnd = ctypes.windll.kernel32.GetConsoleWindow()   # type: ignore[attr-defined]
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 5)       # type: ignore[attr-defined]
    except Exception:                                        # noqa: BLE001
        pass
