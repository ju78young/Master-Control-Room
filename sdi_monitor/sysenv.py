"""OS 차이를 한곳에 모은다 — Windows / macOS(Apple Silicon) / Linux.

- FFmpeg 실행 파일 찾기 — **앱에 함께 들어 있는 FFmpeg(imageio-ffmpeg 정적 빌드)** 포함.
  별도 설치(`brew install ffmpeg`) 없이 설치만 하면 SDI 보드 감시를 뺀 나머지가 바로 돈다.
- 자식 프로세스 생성 옵션(윈도우 콘솔 창 숨김)
- 한글 폰트 후보(그래프·이미지 생성)

FFmpeg를 찾는 순서(v1.1.1)

  1. 설정 화면의 `FFmpeg 경로`        — 사용자가 직접 고른 것(가장 세다)
  2. `SDI_MONITOR_FFMPEG` 환경변수     — 시험·현장에서 임시로 바꿀 때
  3. 앱 폴더 안 `bin/ffmpeg`           — 빌드가 따로 넣어 둔 바이너리(있으면)
  4. PATH의 `ffmpeg`                  — 사용자가 설치한 풀 빌드(DeckLink 지원 빌드일 수 있음)
  5. **앱에 묶인 imageio-ffmpeg 바이너리** — 설치만 하면 여기서 찾는다
  6. OS별 일반 설치 경로(Homebrew·C:\\ffmpeg 등)

**DeckLink(SDI 보드) 입력은 풀 FFmpeg가 필요하다.** imageio-ffmpeg의 정적 빌드에는
`--enable-decklink`가 없어 SDI 보드를 열지 못한다 — 그래서 SDI를 쓰는 PC에서만 1번에
DeckLink 지원 FFmpeg 경로를 지정하면 된다. 그 구분은 `decklink.py`가 안내 문구로 나눈다.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

IS_WINDOWS = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

# find_ffmpeg가 돌려준 경로가 어디서 왔는지 — 화면·점검·보고에 그대로 쓴다.
SOURCE_CONFIGURED = "설정 경로"
SOURCE_ENV = "환경변수"
SOURCE_APP_BIN = "앱 내장(bin)"
SOURCE_PATH = "PATH"
SOURCE_BUNDLED = "앱 내장(묶음)"
SOURCE_COMMON = "일반 설치 경로"


def _exec_bit(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def _runnable(path: Path) -> bool:
    """파일이 있고 실행 비트가 서 있는지(맥 .app 안에서 풀린 파일은 비트가 빠질 수 있다)."""
    return _exec_bit(path)


def _cache_dir() -> Path:
    """실행 비트가 빠진 묶음 FFmpeg를 풀어 둘 사용자 폴더(한 번만 복사)."""
    env = os.environ.get("SDI_MONITOR_FFMPEG_CACHE")
    base = Path(env) if env else (Path.home() / ".sdi_monitor_ffmpeg")
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return base


def _copy_to_cache(src: Path) -> str | None:
    """묶인 바이너리 사본을 사용자 폴더에 실행 비트를 줘서 만든다.

    `.app` 안에서 chmod를 하면 ad-hoc 서명이 깨지므로, **번들 파일은 건드리지 않는다.**
    창을 열 때 잠깐 늦어질 뿐(한 번만) 이후에는 이 사본을 그대로 쓴다.
    """
    if IS_WINDOWS:
        return str(src)
    dst = _cache_dir() / f"ffmpeg-{src.name}-{int(src.stat().st_mtime)}"
    try:
        if not _exec_bit(dst):
            shutil.copyfile(src, dst)
            dst.chmod(0o755)
        if _exec_bit(dst):
            return str(dst)
    except OSError:
        pass
    # 최후 수단 — 사본도 안 되면(읽기 전용 홈 등) 번들 파일에 직접 비트를 준다.
    try:
        src.chmod(src.stat().st_mode | 0o755)
    except OSError:
        return None
    return str(src) if _exec_bit(src) else None


@lru_cache(maxsize=1)
def bundled_ffmpeg() -> str | None:
    """앱에 함께 묶인 FFmpeg 경로 — `imageio-ffmpeg` 휠이 들고 있는 정적 바이너리.

    윈도우·맥(Apple Silicon)·리눅스 모두 pip 휠이 그 플랫폼 바이너리를 넣어 주므로,
    빌드 워크플로를 고치지 않고 requirements·spec에 넣기만 하면 함께 배포된다.
    없으면 None(그때는 PATH·일반 경로를 계속 찾는다).
    """
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:                                        # noqa: BLE001 — 아래 직접 탐색으로
        return _bundled_from_dir()
    if not exe:
        return _bundled_from_dir()
    path = Path(str(exe))
    # 시스템 ffmpeg를 돌려주는 경우(`ffmpeg` 문자열)는 PATH 후보가 이미 처리한다.
    if not path.is_file():
        return _bundled_from_dir()
    return str(path) if _exec_bit(path) else _copy_to_cache(path)


def _bundled_from_dir() -> str | None:
    """묶음 안 `imageio_ffmpeg/binaries/`를 직접 뒤지는 마지막 수단.

    PyInstaller로 얼린 앱에서 `importlib.resources` 조회가 실패하는 경우가 있어
    (버전·빌드 방식에 따라 다르다) 파일을 직접 찾는다 — 이게 실제 배포본의 보험이다.
    """
    root = bundle_dir() / "imageio_ffmpeg" / "binaries"
    if not root.is_dir():
        return None
    want = "win" if IS_WINDOWS else ("macos" if IS_MAC else "linux")
    for p in sorted(root.iterdir()):
        if not p.is_file() or "ffmpeg" not in p.name.lower() or want not in p.name.lower():
            continue
        if _exec_bit(p):
            return str(p)
    # 실행 비트가 빠져 있으면(맥 .app 안 데이터 파일) 사본으로 살린다.
    for p in sorted(root.iterdir()):
        if p.is_file() and "ffmpeg" in p.name.lower() and want in p.name.lower():
            got = _copy_to_cache(p)
            if got:
                return got
    return None


@lru_cache(maxsize=8)
def ffmpeg_version(path: str) -> str:
    """`ffmpeg -version` 첫 줄 — 실행되지 않으면 빈 문자열(경로 존재만으로는 부족하다)."""
    try:
        p = subprocess.run([path, "-version"], capture_output=True, text=True,
                           timeout=15, **spawn_kwargs())
    except Exception:                                        # noqa: BLE001
        return ""
    line = (p.stdout or p.stderr or "").splitlines()
    return line[0].strip()[:160] if p.returncode == 0 and line else ""


def find_ffmpeg_source(configured: str | None = None) -> tuple[str | None, str]:
    """(경로, 어디서 찾았는지) — 못 찾으면 (None, "")."""
    env = os.environ.get("SDI_MONITOR_FFMPEG")
    exe = "ffmpeg.exe" if IS_WINDOWS else "ffmpeg"
    base = bundle_dir()
    pairs: list[tuple[str | None, str]] = [
        (configured, SOURCE_CONFIGURED),
        (env, SOURCE_ENV),
        (str(base / "bin" / exe), SOURCE_APP_BIN),
        (str(base / "bin" / "ffmpeg"), SOURCE_APP_BIN),
        (shutil.which("ffmpeg"), SOURCE_PATH),
        (bundled_ffmpeg(), SOURCE_BUNDLED),
    ]
    if IS_MAC:
        pairs += [("/opt/homebrew/bin/ffmpeg", SOURCE_COMMON),
                  ("/usr/local/bin/ffmpeg", SOURCE_COMMON),
                  ("/Applications/ffmpeg", SOURCE_COMMON)]
    if IS_WINDOWS:
        pairs += [(r"C:\ffmpeg\bin\ffmpeg.exe", SOURCE_COMMON),
                  (r"C:\Program Files\ffmpeg\bin\ffmpeg.exe", SOURCE_COMMON),
                  (r"C:\Program Files (x86)\ffmpeg\bin\ffmpeg.exe", SOURCE_COMMON)]
    for cand, source in pairs:
        if not cand:
            continue
        try:
            if Path(cand).is_file() or Path(cand).exists():
                return str(cand), source
        except OSError:
            continue
    return None, ""


def find_ffmpeg(configured: str | None = None) -> str | None:
    """FFmpeg 실행 파일 — 설정값 → 환경변수 → 앱 내장 → PATH → OS별 일반 경로 순."""
    return find_ffmpeg_source(configured)[0]


def ffmpeg_info(configured: str | None = None) -> dict:
    """화면·점검용 요약 — 경로·출처·버전·묶음 여부 + GPU 가속(v1.1.17)."""
    path, source = find_ffmpeg_source(configured)
    info = {"path": path or "", "source": source,
            "version": ffmpeg_version(path) if path else "",
            "bundled": source == SOURCE_BUNDLED,
            "decklink_hint": ("앱에 묶인 FFmpeg에는 DeckLink 입력이 없습니다 — SDI 보드는 설정에서 "
                              "DeckLink 지원 FFmpeg 경로를 지정하세요") if source == SOURCE_BUNDLED else ""}
    info["gpu"] = gpu_info(path)
    return info


def gpu_info(ffmpeg: str | None = None) -> dict:
    """지금 쓰는 FFmpeg로 가능한 GPU 가속 — 있으면 이름, 없으면 CPU(v1.1.17).

    감지는 `gpu.py`가 한다(실제 한 번 디코딩해 보고 검증). 여기서는 예외를
    모두 삼켜 화면·점검이 감지 실패로 멈추지 않게 한다.
    """
    try:
        from . import gpu

        return gpu.summary(ffmpeg)
    except Exception:                                        # noqa: BLE001
        return {"backend": "", "label": "CPU", "verified": False, "hwaccels": [],
                "encoders": [], "platform": "", "nvidia": False, "detail": "",
                "ffmpeg": ffmpeg or ""}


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
