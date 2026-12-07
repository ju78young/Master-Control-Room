"""한 PC에서 프로그램은 하나만 — 중복 실행 방지와 실행 중 인스턴스 찾기.

같은 프로그램을 두 번 실행하면 포트가 갈라지고, 작업 관리자에 `SDI_Monitor.exe`가
여러 개 남는다. 그래서 시작할 때 단일 인스턴스를 잡는다.

- Windows: 이름 있는 뮤텍스 `Local\\SDI_Monitor_Single` (`ctypes` `CreateMutexW`)
- macOS·Linux: 데이터 폴더의 `instance.lock` + `fcntl.flock`(프로세스가 죽으면 OS가 풀어 준다)

실행 중인 인스턴스는 자기 포트·PID를 `STORAGE.runtime / "instance.json"`에 남긴다.
두 번째 실행은 그 파일과 `/api/health`로 기존 인스턴스를 찾아,

  a) 응답하면 그 화면을 앞으로 가져오거나 주소를 열고 스스로 끝나고,
  b) 아직 응답하지 않으면(시작 중·종료 중) 몇 초 기다렸다가 이어서 뜨고,
  c) PID가 죽었는데 파일만 남아 있으면 무시하고 정상 시작한다.

자동 업데이트는 **앱 자신의 PID 하나**만 기다렸다가 새 실행 파일을 띄우므로(updater.py),
이 단일 인스턴스 검사와 충돌하지 않는다. 새 프로세스가 뜰 때 옛 프로세스는 이미 끝났고
뮤텍스·lock은 OS가 반납한 뒤다.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

MUTEX_NAME = "Local\\SDI_Monitor_Single"
LOCK_NAME = "instance.lock"
INSTANCE_NAME = "instance.json"
HEALTH_TIMEOUT = 0.6          # /api/health 응답을 기다리는 시간(초)
WAIT_START_SEC = 8.0          # 기존 인스턴스가 끝나기를 기다리는 최대 시간(초)


# ---------------------------------------------------------------- 경로·파일
def _runtime() -> Path:
    from .config import STORAGE

    return STORAGE.runtime


def instance_path() -> Path:
    return _runtime() / INSTANCE_NAME


def lock_path() -> Path:
    return _runtime() / LOCK_NAME


def read_instance() -> Optional[dict]:
    """instance.json — 없거나 깨져 있으면 None."""
    try:
        data = json.loads(instance_path().read_text(encoding="utf-8"))
    except Exception:                                        # noqa: BLE001 — 없으면 없는 것
        return None
    return data if isinstance(data, dict) else None


def write_instance(port: int, pid: Optional[int] = None, version: str = "",
                   state: str = "running") -> Optional[Path]:
    """이 인스턴스의 포트·PID를 남긴다(두 번째 실행이 찾아올 수 있게)."""
    path = instance_path()
    data = {"pid": int(pid if pid is not None else os.getpid()), "port": int(port),
            "url": f"http://127.0.0.1:{int(port)}", "version": str(version),
            "state": str(state), "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception:                                        # noqa: BLE001
        return None
    return path


def mark_stopping() -> None:
    """종료 단계 — 두 번째 실행이 ‘곧 끝난다’고 알 수 있게 상태만 바꾼다."""
    data = read_instance()
    if not data or int(data.get("pid") or 0) != os.getpid():
        return
    data["state"] = "stopping"
    data["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        instance_path().write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
    except Exception:                                        # noqa: BLE001
        pass


def clear_instance() -> None:
    """이 프로세스가 남긴 instance.json만 지운다(다른 인스턴스의 것을 건드리지 않는다)."""
    data = read_instance()
    if data and int(data.get("pid") or 0) not in (0, os.getpid()):
        return
    try:
        instance_path().unlink()
    except OSError:
        pass


# ---------------------------------------------------------------- 확인
def pid_alive(pid: int) -> bool:
    """PID가 살아 있는지 — 윈도우는 OpenProcess로 본다(os.kill은 프로세스를 끝낼 수 있다)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform.startswith("win"):
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:                                    # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True            # 다른 사용자의 프로세스 — 살아 있다
    except OSError:
        return False
    return True


def probe_health(url: str, timeout: float = HEALTH_TIMEOUT) -> Optional[dict]:
    """`/api/health`를 짧게 두드려 본다 — 응답이 있으면 그 JSON, 없으면 None."""
    base = str(url or "").rstrip("/")
    if not base:
        return None
    try:
        with urllib.request.urlopen(f"{base}/api/health", timeout=max(0.1, timeout)) as r:
            data = json.loads(r.read().decode("utf-8") or "{}")
        return data if isinstance(data, dict) else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def detect(probe=probe_health) -> Optional[dict]:
    """이미 떠 있는 인스턴스 — instance.json을 읽고 PID 생존·응답 여부를 붙여 돌려준다."""
    data = read_instance()
    if not data:
        return None
    pid = int(data.get("pid") or 0)
    port = int(data.get("port") or 0)
    url = str(data.get("url") or (f"http://127.0.0.1:{port}" if port else "")).rstrip("/")
    info = dict(data)
    info["alive"] = pid_alive(pid) if pid else False
    info["url"] = url
    info["health"] = probe(url) if url else None
    health = info["health"] or {}
    # 우리 프로그램의 /api/health인지(다른 프로그램이 같은 포트를 쓰는 경우를 거른다)
    info["responsive"] = bool(health.get("ok")) and "version" in health
    if not info["alive"] and not info["responsive"]:
        # 죽은 PID의 흔적 — 무시하고 정상 시작한다.
        return None
    return info


def request_raise(url: str, timeout: float = 1.5) -> bool:
    """기존 인스턴스에 ‘창을 앞으로’ 요청을 보낸다(로컬 요청만 받는 API)."""
    base = str(url or "").rstrip("/")
    if not base:
        return False
    req = urllib.request.Request(f"{base}/api/instance/raise", data=b"",
                                 method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=max(0.2, timeout)) as r:
            return 200 <= r.status < 300
    except (urllib.error.URLError, OSError):
        return False


def open_url(url: str) -> None:
    try:
        from .sysenv import open_in_browser

        open_in_browser(url)
    except Exception:                                        # noqa: BLE001
        pass


# ---------------------------------------------------------------- 단일 인스턴스
class SingleInstance:
    """단일 인스턴스 잠금 — 잡으면 True, 이미 다른 인스턴스가 잡고 있으면 False."""

    def __init__(self, name: str = MUTEX_NAME, lock_dir: Optional[Path] = None,
                 platform: Optional[str] = None) -> None:
        self.name = name
        self._lock_dir = lock_dir
        self.platform = platform or sys.platform
        self._handle = None
        self._file = None
        self.acquired = False

    # -- 윈도우: 이름 있는 뮤텍스
    def _acquire_mutex(self) -> bool:
        import ctypes
        from ctypes import wintypes

        ERROR_ALREADY_EXISTS = 183
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        handle = kernel32.CreateMutexW(None, wintypes.BOOL(True), self.name)
        err = ctypes.get_last_error()
        if not handle:
            return False
        if err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)      # 다른 인스턴스가 이미 잡고 있다
            return False
        self._handle = handle
        self.acquired = True
        return True

    # -- macOS·Linux: lock 파일 + flock
    def _acquire_flock(self) -> bool:
        import fcntl

        path = Path(self._lock_dir) / LOCK_NAME if self._lock_dir else lock_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            f = open(path, "a+")              # 남아 있는 파일은 그대로 쓴다(내용은 PID)
        except OSError:
            return False
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        try:
            f.seek(0)
            f.truncate()
            f.write(str(os.getpid()))
            f.flush()
        except OSError:
            pass
        self._file = f
        self.acquired = True
        return True

    def acquire(self) -> bool:
        if self.acquired:
            return True
        try:
            if str(self.platform).startswith("win"):
                return self._acquire_mutex()
            return self._acquire_flock()
        except Exception:                                    # noqa: BLE001 — 잠금 실패는 시작 실패가 아니다
            return False

    def release(self) -> None:
        if self._handle is not None:
            try:
                import ctypes
                from ctypes import wintypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.ReleaseMutex(wintypes.HANDLE(self._handle))
                kernel32.CloseHandle(wintypes.HANDLE(self._handle))
            except Exception:                                # noqa: BLE001
                pass
            self._handle = None
        if self._file is not None:
            try:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
            except Exception:                                # noqa: BLE001
                pass
            try:
                self._file.close()
            except Exception:                                # noqa: BLE001
                pass
            self._file = None
        self.acquired = False

    def __enter__(self) -> "SingleInstance":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        if self.acquired:
            self.release()


def resolve(instance: Optional[SingleInstance] = None, probe=probe_health,
            wait_sec: float = WAIT_START_SEC, log=None) -> dict:
    """시작 전 판단 — {action: 'start'|'raise'|'give_up', ...}.

    · start   : 이 프로세스가 잠금을 잡았다(정상 시작)
    · raise   : 기존 인스턴스가 응답한다 — 그 화면을 열어 주고 끝낸다
    · give_up : 기존 인스턴스가 잠금을 쥐고 응답도 없다 — 안내하고 끝낸다
    """
    inst = instance or SingleInstance()
    say = log or (lambda *a, **k: None)
    if inst.acquire():               # 잠금은 그대로 쥔 채 돌려준다(부르는 쪽이 끝날 때 푼다)
        return {"action": "start", "instance": inst}
    other = detect(probe)
    if other and other.get("responsive"):
        say("기존 인스턴스가 실행 중", other.get("url", ""))
        return {"action": "raise", "other": other, "instance": inst}
    deadline = time.time() + max(0.0, float(wait_sec))
    while time.time() < deadline:
        time.sleep(0.5)
        if inst.acquire():
            return {"action": "start", "instance": inst}
        other = detect(probe)
        if other and other.get("responsive"):
            return {"action": "raise", "other": other, "instance": inst}
    return {"action": "give_up", "other": other, "instance": inst}
