"""OS 파일 선택 창 — 조정실 PC에서 ‘찾아보기’로 감시할 영상 파일을 고른다.

화면의 **[📁 파일 찾기]** 버튼이 `POST /api/system/pick-file`을 부르면 이 모듈이 실제
운영체제 대화상자를 띄운다. 서버(uvicorn)는 요청 스레드에서 돌기 때문에 대화상자를
어떻게 띄우느냐가 플랫폼마다 다르다 — 아래 순서로 시도한다.

  1. pywebview  — 앱 창(맥 WebKit · 윈도우 Edge WebView2)이 떠 있으면 그 창의 네이티브
     대화상자를 쓴다. 앱 창의 부모에 붙으므로 창 뒤로 숨지 않는다.
  2. 윈도우      — PowerShell + System.Windows.Forms.OpenFileDialog (Multiselect)
  3. macOS      — osascript `choose file` (여러 개 선택 허용)
  4. tkinter    — 파이썬 기본 대화상자(설치된 환경이면 어디서든)
  5. 리눅스     — zenity (있을 때만)

대화상자를 띄울 수 없는 환경(헤드리스 서버·CI·원격 접속)에서는 예외를 던지지 않고
`ok: False`와 사유를 돌려준다 — 화면은 그 문구를 보여 주고 경로 직접 입력으로 넘어간다.
사용자가 [취소]를 누른 것도 오류가 아니라 `canceled: True`로 구분한다.

고른 경로는 실제로 존재하는 파일만 남긴다(지워진 파일·폴더·URL 제외).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

# 화면의 ‘영상 파일만’ 필터 — 대화상자마다 문법이 달라 backend가 골라 쓴다.
# 확장자를 늘릴 때는 `video_ok()`(고른 뒤 확인)도 같이 맞춘다.
FILTERS = {
    "video": ["*.mp4", "*.mov", "*.mkv", "*.ts", "*.m4v", "*.avi",
              "*.webm", "*.wmv", "*.flv", "*.mpg", "*.mpeg", "*.m2ts", "*.mts",
              "*.mxf", "*.3gp"],
    "all": ["*"],
}

# 확장자가 없거나 낯설어도 ffmpeg·OpenCV가 열 수 있는 경우가 있어 ‘거절’이 아니라 ‘알림’만 한다.
_TITLE_DEFAULT = "감시할 영상 파일 선택"


def video_ok(path: str) -> bool:
    """영상으로 보이는 확장자인가(대소문자 무시) — 창을 띄울 수 없을 때의 확인용."""
    ext = Path(str(path or "")).suffix.lower()
    return ext in {e.lstrip("*").lower() for e in FILTERS["video"]}


def _clean_paths(raw) -> list[str]:
    """대화상자 결과 → 존재하는 파일의 절대 경로 목록(중복 제거)."""
    out: list[str] = []
    for item in raw or ():
        text = str(item or "").strip()
        if not text:
            continue
        path = Path(text).expanduser()
        try:
            if not path.is_file():
                continue
            resolved = str(path.resolve())
        except OSError:
            continue
        if resolved not in out:
            out.append(resolved)
    return out


def _exts(kinds) -> list[str]:
    """종류 목록 → 확장자 목록. `all`이 섮여 있으면 필터를 걸지 않는다(`["*"]`)."""
    kinds = kinds if isinstance(kinds, (list, tuple)) and kinds else ["video"]
    exts: list[str] = []
    for kind in kinds:
        for ext in FILTERS.get(str(kind), FILTERS["video"]):
            if ext not in exts:
                exts.append(ext)
    # 예전에는 video+all을 합치면 `*.mp4;…;*`가 되어 NSOpenPanel이 아무것도 못 고르게 했다.
    return ["*"] if "*" in exts else exts


# ------------------------------------------------------------------ pywebview
def _pick_pywebview(multiple: bool, title: str, directory: str, kinds):
    """앱 창이 떠 있으면 그 창의 네이티브 파일 대화상자.

    **macOS(v1.1.1)**: `file_types`를 넘기지 않는다. pywebview의 macOS 대화상자는
    `NSOpenPanel.setAllowedFileTypes`(macOS 12+에서 무시·폐기)로 확장자를 거르는데,
    필터 문자열이 조금만 어긋나면 **영상까지 회색으로 막혀** 아무것도 고를 수 없었다.
    그래서 맥에서는 모든 파일을 고를 수 있게 열고, 고른 뒤 확장자를 우리가 확인한다
    (`video_ok`). 윈도우는 `*.mp4;*.mov` 문법이 그대로 먹으므로 필터를 유지한다.
    """
    from . import desktop

    window = getattr(desktop, "_WINDOW", None)
    webview = desktop.webview_module()
    if window is None or webview is None:
        return None
    exts = _exts(kinds)
    kwargs: dict = {"allow_multiple": bool(multiple)}
    if exts != ["*"] and sys.platform != "darwin":
        label = "영상 파일"
        kwargs["file_types"] = (f"{label} ({';'.join(exts)})", "모든 파일 (*.*)")
    if directory:
        kwargs["directory"] = directory
    result = window.create_file_dialog(webview.OPEN_DIALOG, **kwargs)
    if result is None:
        return False                       # 취소
    if isinstance(result, (str, Path)):
        return [str(result)]
    return [str(p) for p in result]


# ------------------------------------------------------------------ 윈도우
_PS_SCRIPT = r"""
$OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
$dlg = New-Object System.Windows.Forms.OpenFileDialog
$dlg.Title = {title}
$dlg.Filter = {filter}
$dlg.Multiselect = {multi}
$dlg.CheckFileExists = $true
{directory}
if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
  foreach ($f in $dlg.FileNames) { Write-Output $f }
} else { Write-Output "__CANCELED__" }
"""


def _pick_powershell(multiple: bool, title: str, directory: str, kinds):
    if not sys.platform.startswith("win"):
        return None
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        return None
    exts = _exts(kinds)
    patterns = ";".join(exts)
    win_filter = f"영상 파일|{patterns}|모든 파일|*.*" if patterns != "*" else "모든 파일|*.*"
    directory_line = ""
    if directory:
        directory_line = f"$dlg.InitialDirectory = {json.dumps(directory, ensure_ascii=False)}"
    script = (_PS_SCRIPT
              .replace("{title}", json.dumps(title, ensure_ascii=False))
              .replace("{filter}", json.dumps(win_filter, ensure_ascii=False))
              .replace("{multi}", "$true" if multiple else "$false")
              .replace("{directory}", directory_line))
    # 명령줄 인자 대신 UTF-8(BOM) 파일로 넘긴다 — 한글 제목·경로가 콘솔 코드페이지에서
    # 깨지지 않고, 긴 스크립트도 인용 문제 없이 전달된다.
    import tempfile

    tmp = Path(tempfile.gettempdir()) / f"sdi_pick_{os.getpid()}.ps1"
    try:
        tmp.write_text("\ufeff" + script, encoding="utf-8")
        proc = subprocess.run([ps, "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
                               "-File", str(tmp)],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=300)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "PowerShell 실패").strip()[:200])
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if not lines or lines[-1] == "__CANCELED__":
        return False
    return lines


# ------------------------------------------------------------------ macOS
# AppleScript `choose file of type {...}`는 **확장자(*.mp4)**가 아니라 UTI·4글자 형식을 받는다.
# `of type {"mp4"}`로 넘기면 어떤 파일도 조건에 맞지 않아 창 안이 전부 회색이 되었다(v1.1.0 버그).
# 그래서 맥에서는 `of type`을 쓰지 않고 모든 파일을 고를 수 있게 연 뒤, 고른 뒤에 확인한다.
# (UTI로 거르다가 .mkv·.m2ts 같은 컨테이너를 놓치는 위험도 이렇게 없앤다.)


def _osascript_source(title: str, directory: str, multiple: bool) -> str:
    """맥 `choose file` 애플스크립트 — 시험에서 그대로 볼 수 있게 밖에서 만든다."""
    prompt = f"set thePrompt to {json.dumps(title, ensure_ascii=False)}"
    where = ""
    if directory:
        where = f" default location POSIX file {json.dumps(directory, ensure_ascii=False)}"
    if multiple:
        lines = [prompt,
                 f"set theFiles to choose file with prompt thePrompt{where} with multiple selections allowed",
                 'set out to ""',
                 "repeat with f in theFiles",
                 "  set out to out & POSIX path of f & linefeed",
                 "end repeat",
                 "return out"]
    else:
        lines = [prompt,
                 f"set theFile to choose file with prompt thePrompt{where}",
                 "return POSIX path of theFile"]
    return "\n".join(lines)


def _pick_osascript(multiple: bool, title: str, directory: str, kinds):
    if sys.platform != "darwin":
        return None
    if not shutil.which("osascript"):
        return None
    script = _osascript_source(title or _TITLE_DEFAULT, directory or "", bool(multiple))
    proc = subprocess.run(["osascript", "-e", script],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300)
    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        if "User canceled" in err or "-128" in err:
            return False
        raise RuntimeError(err[:200] or "osascript 실패")
    return [p for p in (proc.stdout or "").splitlines() if p.strip()]


# ------------------------------------------------------------------ tkinter
def _pick_tkinter(multiple: bool, title: str, directory: str, kinds):
    try:
        import tkinter
        from tkinter import filedialog
    except Exception:                                        # noqa: BLE001 — 없으면 다음 방식
        return None
    exts = _exts(kinds)
    filetypes = ([("영상 파일", " ".join(exts)), ("모든 파일", "*.*")] if exts != ["*"]
                 else [("모든 파일", "*.*")])
    root = tkinter.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:                                        # noqa: BLE001
        pass
    try:
        if multiple:
            picked = filedialog.askopenfilenames(parent=root, title=title,
                                                 initialdir=directory or None,
                                                 filetypes=filetypes)
        else:
            one = filedialog.askopenfilename(parent=root, title=title,
                                             initialdir=directory or None,
                                             filetypes=filetypes)
            picked = [one] if one else []
    finally:
        try:
            root.destroy()
        except Exception:                                    # noqa: BLE001
            pass
    return list(picked) if picked else False


# ------------------------------------------------------------------ 리눅스
def _pick_zenity(multiple: bool, title: str, directory: str, kinds):
    if sys.platform.startswith("win") or sys.platform == "darwin":
        return None
    exe = shutil.which("zenity")
    if not exe:
        return None
    cmd = [exe, "--file-selection", f"--title={title}", "--separator=\n"]
    if multiple:
        cmd.append("--multiple")
    if directory:
        cmd.append(f"--filename={directory.rstrip('/')}/")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300)
    if proc.returncode != 0:
        return False
    return [p for p in (proc.stdout or "").splitlines() if p.strip()]


def backend_order() -> list[tuple[str, object]]:
    """이 플랫폼에서 시도할 대화상자 순서 — 앞에서부터 되면 멈춘다."""
    order: list[tuple[str, object]] = [("pywebview", _pick_pywebview)]
    if sys.platform.startswith("win"):
        order += [("powershell", _pick_powershell), ("tkinter", _pick_tkinter)]
    elif sys.platform == "darwin":
        order += [("osascript", _pick_osascript), ("tkinter", _pick_tkinter)]
    else:
        order += [("zenity", _pick_zenity), ("tkinter", _pick_tkinter)]
    return order


def pick_files(multiple: bool = True, title: str = _TITLE_DEFAULT, directory: str = "",
               kinds=None, backend=None) -> dict:
    """대화상자를 띄워 고른 파일 경로를 돌려준다.

    돌려주는 값: {ok, canceled, path, paths, count, method, error}
      · ok=True        — paths(1개 이상)에 실제 존재하는 파일
      · canceled=True  — 사용자가 창을 닫았다(오류 아님)
      · ok=False       — 대화상자를 띄울 수 없다(사유는 error)
    backend를 주면 그 목록만 쓴다(시험에서 가짜 대화상자를 끼울 때).
    """
    order = backend if backend is not None else backend_order()
    tried: list[str] = []
    for name, fn in order:
        try:
            raw = fn(multiple=bool(multiple), title=title or _TITLE_DEFAULT,
                     directory=directory or "", kinds=kinds)
        except Exception as exc:                             # noqa: BLE001 — 다음 방식으로
            tried.append(f"{name}: {str(exc)[:120]}")
            continue
        if raw is None:                                      # 이 환경에는 없는 방식
            tried.append(f"{name}: 사용할 수 없음")
            continue
        if raw is False:
            return {"ok": False, "canceled": True, "path": "", "paths": [], "count": 0,
                    "method": name, "error": "파일 선택을 취소했습니다"}
        paths = _clean_paths(raw)
        if not paths:
            return {"ok": False, "canceled": True, "path": "", "paths": [], "count": 0,
                    "method": name, "error": "고른 파일이 없습니다(지워졌거나 폴더)"}
        want_video = isinstance(kinds, (list, tuple)) and "video" in [str(k) for k in kinds]
        odd = [Path(p).name for p in paths if want_video and not video_ok(p)]
        warning = (f"영상 확장자가 아닌 파일도 있습니다: {', '.join(odd[:3])}"
                   f"{' 외 ' + str(len(odd) - 3) + '개' if len(odd) > 3 else ''}"
                   " — 그래도 그대로 넣었습니다(열리지 않으면 다른 파일을 고르세요)") if odd else ""
        return {"ok": True, "canceled": False, "path": paths[0], "paths": paths,
                "count": len(paths), "method": name, "error": "", "warning": warning}
    return {"ok": False, "canceled": False, "path": "", "paths": [], "count": 0, "method": "",
            "error": "이 환경에서는 파일 선택 창을 열 수 없습니다 — 경로를 직접 입력하세요"
                     + (f" ({tried[-1]})" if tried else "")}


def available() -> tuple[bool, str]:
    """지금 파일 선택 창을 띄울 수 있을 것 같은지(화면 안내용 — 실제 시도는 버튼에서)."""
    if sys.platform.startswith("win"):
        if shutil.which("powershell") or shutil.which("pwsh"):
            return True, "Windows 파일 창"
    elif sys.platform == "darwin":
        if shutil.which("osascript"):
            return True, "macOS 파일 창"
    else:
        if shutil.which("zenity"):
            return True, "zenity 파일 창"
    try:
        import tkinter  # noqa: F401
        return True, "tkinter 파일 창"
    except Exception:                                        # noqa: BLE001
        pass
    try:
        from . import desktop

        if getattr(desktop, "_WINDOW", None) is not None:
            return True, "앱 창 파일 창"
    except Exception:                                        # noqa: BLE001
        pass
    return False, "이 환경에서는 파일 선택 창을 열 수 없습니다(경로 직접 입력)"
