"""시작 기록과 오류 알림 — 왜 안 떴는지 파일에 남기고, 화면으로도 알린다.

프로그램이 조용히 안 뜨면(서버 실패·포트 문제·예외 크래시·창 열기 실패) 사용자는
무엇이 잘못됐는지 알 수 없다. 그래서

- `STORAGE.runtime / "logs" / "startup.log"` 에 시작 단계별 시각을 남기고(5개 로테이션),
- 처리되지 않은 예외의 traceback도 같은 파일에 적고,
- 실패는 오류 창(Windows `MessageBoxW` / macOS `osascript display dialog`)으로 알린다.
  창에는 무엇이 실패했는지, 로그 파일 경로, "이미 실행 중일 수 있습니다" 같은 안내가 들어간다.

시험에서는 `show_error`·`ask_continue`를 바꿔 끼워 창 없이 호출 여부만 확인한다.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

MAX_LOG_BYTES = 512 * 1024      # 이보다 커지면 startup.log.1 … .5 로 돌린다
KEEP = 5


# ---------------------------------------------------------------- 로그 파일
def log_path() -> Path:
    """시작 로그 — 데이터 폴더의 logs/startup.log(설정에서 폴더를 바꾸면 그 폴더)."""
    from .config import STORAGE

    return STORAGE.logs / "startup.log"


def rotate(path: Path, max_bytes: int = MAX_LOG_BYTES, keep: int = KEEP) -> None:
    """커진 로그를 startup.log.1 → .2 … 로 밀고, keep개를 넘으면 지운다."""
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return
        for i in range(keep - 1, 0, -1):
            src = path.with_name(f"{path.name}.{i}")
            dst = path.with_name(f"{path.name}.{i + 1}")
            if src.exists():
                os.replace(src, dst)
        os.replace(path, path.with_name(f"{path.name}.1"))
    except OSError:
        pass


def log_step(step: str, detail: str = "", path: Optional[Path] = None) -> None:
    """시작 단계 한 줄 — `[시각] 단계 — 설명`."""
    target = Path(path) if path else log_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        rotate(target)
        line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {step}"
        if detail:
            line += f" — {detail}"
        with target.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def append_block(text: str, path: Optional[Path] = None) -> None:
    """여러 줄(traceback 등)을 그대로 덧붙인다."""
    target = Path(path) if path else log_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as f:
            f.write(text.rstrip() + "\n")
    except OSError:
        pass


def tail(path: Optional[Path] = None, lines: int = 12) -> str:
    """오류 창에 곁들일 로그 마지막 몇 줄(없으면 빈 문자열)."""
    target = Path(path) if path else log_path()
    try:
        rows = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(rows[-max(1, lines):])


# ---------------------------------------------------------------- 오류 창
def _escape_applescript(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace('"', '\\"')


def _macos_script(title: str, text: str, buttons: list[str], default: str) -> str:
    quoted = " & return & ".join(f'"{_escape_applescript(line)}"'
                                 for line in str(text).split("\n"))
    btn = ", ".join(f'"{_escape_applescript(b)}"' for b in buttons)
    return (f'display dialog {quoted} with title "{_escape_applescript(title)}" '
            f'buttons {{{btn}}} default button "{_escape_applescript(default)}" '
            f'with icon stop')


def _platform_dialog(title: str, text: str, buttons: list[str], default: str) -> str:
    """OS 기본 창을 띄우고 사용자가 고른 단추 이름을 돌려준다(창이 없으면 빈 문자열).

    Windows는 `MessageBoxW`가 사용자가 닫을 때까지 그 자리에서 기다린다(별도 스레드 불필요).
    """
    if sys.platform.startswith("win"):
        try:
            import ctypes

            MB_ICONERROR, MB_ICONWARNING = 0x10, 0x30
            MB_YESNO, MB_SETFOREGROUND = 0x04, 0x10000
            if len(buttons) >= 2:
                flags = MB_YESNO | MB_ICONWARNING | MB_SETFOREGROUND
                # 예 = buttons[0](계속 기다리기), 아니오 = buttons[1](종료)
                ask = f"{text}\n\n[예] {buttons[0]}    [아니오] {buttons[1]}"
                res = ctypes.windll.user32.MessageBoxW(None, ask, title, flags)  # type: ignore[attr-defined]
                return buttons[0] if res == 6 else buttons[1]
            res = ctypes.windll.user32.MessageBoxW(None, text, title,  # type: ignore[attr-defined]
                                                   MB_ICONERROR | MB_SETFOREGROUND)
            return buttons[0] if res else ""
        except Exception:                                    # noqa: BLE001
            return ""
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["osascript", "-e",
                                  _macos_script(title, text, buttons, default)],
                                 capture_output=True, text=True, timeout=600)
            got = (out.stdout or "") + (out.stderr or "")
            for b in buttons:
                if f"button returned:{b}" in got:
                    return b
            return buttons[0] if out.returncode == 0 else ""
        except Exception:                                    # noqa: BLE001
            return ""
    # 리눅스·헤드리스: 창 대신 표준 오류로 남긴다.
    try:
        sys.stderr.write(f"[{title}] {text}\n")
        sys.stderr.flush()
    except Exception:                                        # noqa: BLE001
        pass
    return ""


def show_error(title: str, message: str, path: Optional[Path] = None,
               dialog: Optional[Callable[..., str]] = None) -> bool:
    """오류 창 — 무엇이 실패했는지 + 로그 파일 경로. 창을 띄웠으면 True.

    사용자가 창을 닫을 때까지 기다린다(Windows MessageBoxW·osascript 모두 그 자리에서 대기).
    """
    target = Path(path) if path else log_path()
    text = f"{message}\n\n로그 파일: {target}"
    try:
        fn = dialog or _platform_dialog
        fn(title, text, ["확인"], "확인")
        return True
    except Exception:                                        # noqa: BLE001 — 창 실패는 치명적이지 않다
        return False


def ask_continue(title: str, message: str, path: Optional[Path] = None,
                 dialog: Optional[Callable[..., str]] = None) -> bool:
    """'계속 기다리기 / 종료' — 계속 기다리기를 고르면 True."""
    target = Path(path) if path else log_path()
    text = f"{message}\n\n로그 파일: {target}"
    try:
        fn = dialog or _platform_dialog
        picked = fn(title, text, ["계속 기다리기", "종료"], "계속 기다리기")
    except Exception:                                        # noqa: BLE001
        return False
    return str(picked) == "계속 기다리기"


# ---------------------------------------------------------------- 예외 갈고리
def install_excepthooks(path: Optional[Path] = None, show_dialog: bool = True,
                        dialog: Optional[Callable[..., str]] = None) -> None:
    """처리되지 않은 예외를 startup.log에 남기고(치명적이면 창으로도) 알린다."""
    target = Path(path) if path else log_path()

    def _log_trace(title: str, text: str) -> None:
        log_step(title, path=target)
        append_block(text, path=target)

    def _hook(exc_type, exc, tb) -> None:
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        _log_trace(f"처리되지 않은 예외 — {exc_type.__name__}", text)
        try:
            sys.__stderr__.write(text)
        except Exception:                                    # noqa: BLE001
            pass
        if show_dialog:
            show_error("SDI Monitor — 예기치 않은 오류",
                       f"프로그램이 예기치 않은 오류로 멈췄습니다.\n"
                       f"{exc_type.__name__}: {exc}\n\n"
                       f"다시 실행해도 같으면 위 로그 파일을 담당자에게 보내 주세요.\n"
                       f"이미 실행 중인 창이 있지 않은지도 확인해 주세요.",
                       path=target, dialog=dialog)

    sys.excepthook = _hook

    def _thread_hook(args) -> None:
        name = getattr(getattr(args, "thread", None), "name", "?")
        exc_type = getattr(args, "exc_type", Exception)
        exc = getattr(args, "exc_value", None)
        text = "".join(traceback.format_exception(exc_type, exc,
                                                  getattr(args, "exc_traceback", None)))
        _log_trace(f"스레드 예외({name}) — {getattr(exc_type, '__name__', 'Exception')}", text)

    threading.excepthook = _thread_hook
