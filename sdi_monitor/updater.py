"""인앱 자동 업데이트 — Windows(설치형·포터블)와 macOS(.app).

화면 위쪽 **[업데이트 확인]** 버튼이 이 모듈을 쓴다.

  1. GitHub `ju78young/Master-Control-Room` 의 최신 릴리즈(releases/latest)를 조회한다.
  2. 지금 버전과 비교해 새 버전이면 릴리즈 노트와 받을 파일을 보여 준다.
  3. 내려받아 SHA-256(또는 최소한 크기)을 확인한 뒤, 앱이 스스로를 덮어쓰지 않도록
     **앱이 완전히 끝난 뒤에 도는 백그라운드 스크립트**로 설치·재실행한다.

플랫폼별 적용
  · Windows 설치형 : `SDI_Monitor-Setup-v*.exe` 를 `/VERYSILENT /CLOSEAPPLICATIONS` 로 설치
  · Windows 포터블 : `SDI_Monitor-v*-windows-portable.zip` 을 풀어 설치 폴더에 덮어쓰기
  · macOS(.app)     : `SDI_Monitor-v*-macos-arm64.dmg` → `hdiutil attach -nobrowse -readonly`
                      → `ditto` 로 .app 교체(실패하면 백업으로 되돌림) → `xattr -cr`
                      → `codesign --force --deep --sign -` → `hdiutil detach` → `open`

macOS는 서명·공증이 없는 ad-hoc 배포라, 처음 받은 .dmg 에는 격리 속성(quarantine)이 붙는다.
그래서 자동 업데이트도 마지막에 `xattr -cr` 과 `codesign` 을 다시 해 주고, 첫 설치 안내는
README·화면 도움말·릴리즈 노트에 함께 적어 둔다.

내려받는 곳은 설치 폴더 '밖'(임시 폴더)이다. 설치형에서 설치 폴더 안에 Setup.exe 를 두면
설치 프로그램이 설치 폴더의 프로세스를 정리할 때 자기 자신까지 닫혀 설치가 사라진다.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .config import STORAGE, VERSION

REPO = "ju78young/Master-Control-Room"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGE_LATEST = f"https://github.com/{REPO}/releases/latest"
USER_AGENT = f"SDI-Monitor/{VERSION} (+{PAGE_LATEST})"
CURRENT = VERSION

MAC_APP_NAME = "SDI Monitor.app"
SETUP_MARK = "sdi_monitor-setup-v"
PORTABLE_MARK = "-windows-portable.zip"
MAC_MARK = "-macos-arm64.dmg"
SUMS_WINDOWS = "sha256sums-windows.txt"
SUMS_MACOS = "sha256sums-macos.txt"

_IS_MAC = sys.platform == "darwin"
_IS_WINDOWS = sys.platform.startswith("win")


# ---------------------------------------------------------------- 버전·릴리즈
def parse_version(text) -> tuple[int, ...]:
    """'v1.0.4' · '1.0.4' → (1, 0, 4). 숫자가 아닌 글자는 무시하고, 없으면 빈 튜플."""
    nums = re.findall(r"\d+", str(text or ""))
    return tuple(int(n) for n in nums[:4])


def is_newer(latest, current=CURRENT) -> bool:
    """latest 가 current 보다 새 버전인가 — (1,0,10) > (1,0,9), 짧은 쪽은 0으로 채운다."""
    a, b = parse_version(latest), parse_version(current)
    if not a or not b:
        return False
    n = max(len(a), len(b))
    a += (0,) * (n - len(a))
    b += (0,) * (n - len(b))
    return a > b


def platform_key(system: str | None = None) -> str:
    system = (system or sys.platform).lower()
    if system.startswith("darwin") or system == "mac":
        return "macos"
    if system.startswith("win"):
        return "windows"
    return "other"


def install_kind(system: str | None = None) -> str:
    """지금 실행 중인 설치 형태 — installer / portable / bundle / source / other.

    Windows 설치형은 Program Files 아래에 있고, 포터블은 실행 파일 옆 폴더에 있다.
    소스에서 실행하면 자동 적용을 하지 않는다(파일을 내려받아 안내만 한다).
    """
    platform = platform_key(system)
    if not getattr(sys, "frozen", False):
        return "source"
    if platform == "macos":
        return "bundle"
    if platform == "windows":
        exe = str(Path(sys.executable).resolve()).lower()
        return "installer" if "program files" in exe else "portable"
    return "other"


def normalize_release(payload: dict) -> dict:
    """GitHub releases/latest 응답 → 화면·판단에 쓰기 좋은 모양."""
    tag = str(payload.get("tag_name") or payload.get("name") or "").strip()
    version = ".".join(str(n) for n in parse_version(tag)) or tag.lstrip("vV")
    assets: list[dict] = []
    for a in payload.get("assets") or []:
        if not isinstance(a, dict) or not a.get("name"):
            continue
        digest = str(a.get("digest") or "")
        sha = digest.split(":", 1)[1].strip().lower() if digest.startswith("sha256:") else ""
        if not sha and a.get("sha256"):
            sha = str(a["sha256"]).strip().lower()
        assets.append({
            "name": str(a["name"]),
            "url": str(a.get("browser_download_url") or a.get("url") or ""),
            "size": int(a.get("size") or 0),
            "sha256": sha,
        })
    notes = str(payload.get("body") or "")
    return {
        "tag": tag,
        "version": version,
        "name": str(payload.get("name") or tag),
        "notes": notes[:8000],
        "page": str(payload.get("html_url") or PAGE_LATEST),
        "published": str(payload.get("published_at") or ""),
        "assets": assets,
    }


def select_asset(assets, system: str | None = None, kind: str | None = None) -> dict | None:
    """내려받을 파일 고르기 — 설치 형태에 가장 맞는 것 하나.

    macos  : `*-macos-arm64.dmg` (arm64 우선, 없으면 아무 dmg)
    windows: 설치형이면 Setup exe 먼저, 포터블이면 portable zip 먼저
    """
    platform = platform_key(system)
    items = [a for a in (assets or []) if isinstance(a, dict) and a.get("name") and a.get("url")]
    low = [(a, a["name"].lower()) for a in items]

    if platform == "macos":
        dmg = [a for a, n in low if n.endswith(".dmg")]
        arm = [a for a in dmg if "arm64" in a["name"].lower()]
        pick = (arm or dmg)
        return _as_kind(pick[0], "dmg") if pick else None

    if platform == "windows":
        setup = [a for a, n in low if n.endswith(".exe") and SETUP_MARK in n]
        portable = [a for a, n in low if n.endswith("-windows-portable.zip") or n.endswith(".zip")]
        if kind is None:
            kind = install_kind()
        order = (portable, setup) if kind == "portable" else (setup, portable)
        for group, label in zip(order, ("portable", "installer") if kind == "portable"
                               else ("installer", "portable")):
            if group:
                return _as_kind(group[0], label)
        return None

    zips = [a for a, n in low if n.endswith((".zip", ".tar.gz"))]
    return _as_kind(zips[0], "archive") if zips else None


def _as_kind(asset: dict, kind: str) -> dict:
    out = dict(asset)
    out["kind"] = kind
    return out


def ssl_context():
    """HTTPS 요청에 쓸 SSL 컨텍스트 — 번들(macOS .app·윈도우 exe)에서도 인증서를 찾게.

    PyInstaller로 묶으면 파이썬이 시스템 인증서 경로를 잃어
    `SSL: CERTIFICATE_VERIFY_FAILED`가 난다. certifi의 인증서 파일을 직접 넘겨
    해결하고, certifi가 없는 환경(개발·시험)에서는 기본 컨텍스트로 물러난다.
    """
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:                                        # noqa: BLE001 — certifi 없음
        try:
            return ssl.create_default_context()
        except Exception:                                    # noqa: BLE001 — SSL 자체가 없음
            return None


def _open(req: urllib.request.Request, timeout: float, opener=None):
    """모든 HTTPS 요청의 단일 통로 — certifi 컨텍스트를 반드시 태운다(시험은 opener 주입)."""
    if opener is not None:
        return opener(req, timeout=timeout)
    url = str(getattr(req, "full_url", req))
    ctx = ssl_context() if url.lower().startswith("https://") else None
    if ctx is not None:
        return urllib.request.urlopen(req, timeout=timeout, context=ctx)
    return urllib.request.urlopen(req, timeout=timeout)


def _net_error(exc: Exception) -> str:
    """연결 실패 사유를 화면에 보여 줄 한 줄로 — 인증서·시간 초과를 구분한다."""
    reason = getattr(exc, "reason", exc)
    text = str(reason or exc)
    if isinstance(reason, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in text:
        return ("GitHub 보안 인증서 확인에 실패했습니다(SSL). 앱에 포함한 certifi 인증서로 "
                "다시 시도했지만 실패했습니다 — 사내 프록시·방화벽 인증서를 확인하세요.")
    if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in text.lower():
        return "GitHub 응답이 없습니다(시간 초과). 네트워크 연결을 확인한 뒤 다시 시도하세요."
    if isinstance(reason, socket.gaierror):
        return "GitHub 주소를 찾지 못했습니다(DNS). 네트워크 연결을 확인하세요."
    return f"GitHub에 연결하지 못했습니다: {text}"


def _get_json(url: str, timeout: float, opener=None) -> dict:
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with _open(req, timeout, opener) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def check(current: str | None = None, timeout: float = 8.0, system: str | None = None,
          kind: str | None = None, opener=None) -> dict:
    """최신 릴리즈 조회 — 새 버전 여부·릴리즈 노트·받을 파일을 돌려준다.

    네트워크·GitHub 오류도 예외를 던지지 않고 `ok: False` 와 사유로 돌려준다
    (조정실 PC가 인터넷이 막혀 있어도 화면이 멈추지 않게).
    """
    current = current or VERSION
    out = {
        "ok": False, "current": current, "latest": "", "has_update": False,
        "tag": "", "name": "", "notes": "", "page": PAGE_LATEST, "published": "",
        "asset": None, "assets": [], "error": "", "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "platform": platform_key(system), "install_kind": kind or install_kind(system),
    }
    try:
        payload = _get_json(API_LATEST, timeout, opener)
    except urllib.error.HTTPError as e:
        out["error"] = ("아직 등록된 릴리즈가 없습니다." if e.code == 404
                        else ("GitHub 요청 한도를 넘었습니다(403) — 잠시 뒤 다시 확인하세요."
                              if e.code == 403
                              else f"GitHub 응답 오류({e.code}) — 잠시 뒤 다시 확인하세요."))
        return out
    except Exception as e:                                   # noqa: BLE001 — 화면에 사유만 보여 준다
        out["error"] = _net_error(e)
        out["error_kind"] = ("ssl" if "인증서" in out["error"] else
                             "timeout" if "시간 초과" in out["error"] else "network")
        return out

    info = normalize_release(payload)
    if not info["version"]:
        out["error"] = "최신 릴리즈에서 버전을 읽지 못했습니다."
        return out
    asset = select_asset(info["assets"], system, out["install_kind"])
    out.update({
        "ok": True, "latest": info["version"], "tag": info["tag"], "name": info["name"],
        "notes": info["notes"], "page": info["page"], "published": info["published"],
        "asset": asset, "assets": info["assets"],
        "has_update": is_newer(info["version"], current),
    })
    if out["has_update"] and not asset:
        out["error"] = "새 버전은 있지만 이 운영체제에 맞는 파일이 없습니다. 릴리즈 페이지에서 받아 주세요."
    return out


# ---------------------------------------------------------------- 해시·내려받기
def sha256_file(path, chunk: int = 1048576) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def parse_sha256sums(text: str) -> dict[str, str]:
    """`SHA256SUMS` 형식('hash  파일') → {파일 이름: 해시}. `*파일` 표기도 받는다."""
    out: dict[str, str] = {}
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            continue
        name = parts[1].strip().lstrip("*")
        out[Path(name).name] = parts[0].lower()
    return out


def download_dir() -> Path:
    """내려받을 폴더 — 설치 폴더와 시스템 임시 폴더(%TEMP%) 밖의, 지워지지 않는 곳.

    %TEMP%는 정리 프로그램·재부팅·저장소 센서로 중간에 비워질 수 있고, 일부 백신이
    실행을 막는다. 업데이터를 다시 받지 않아도 되도록 데이터 폴더(updates)를 먼저 쓰고,
    그곳이 읽기 전용일 때만 홈, 마지막으로 임시 폴더로 내려간다.
    """
    cands = [STORAGE.updates,
             Path.home() / "SDI_Monitor-update",
             Path(tempfile.gettempdir()) / "SDI_Monitor-update"]
    for cand in cands:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / ".쓰기확인"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return cand
        except OSError:
            continue
    return cands[-1]


def _safe_name(name: str) -> str:
    """릴리즈 자산 이름 → 파일 이름으로 안전하게 (경로 문자 제거)."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", Path(str(name or "update.bin")).name) or "update.bin"


def download_asset(asset: dict, dest_dir=None, progress=None, should_stop=None,
                   timeout: float = 30.0, opener=None) -> Path:
    """자산 내려받기 — `.part` 로 받고 끝나면 이름을 바꾼다(중간에 끊겨도 안전).

    progress(받은 바이트, 전체 바이트) 로 화면 진행률을 알린다.
    """
    if not asset or not asset.get("url"):
        raise RuntimeError("내려받을 파일 주소가 없습니다.")
    dest = Path(dest_dir or download_dir()) / _safe_name(asset["name"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(asset["url"], headers={"User-Agent": USER_AGENT})
    got = total = 0
    try:
        with _open(req, timeout, opener) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or asset.get("size") or 0)
            while True:
                if should_stop and should_stop():
                    raise RuntimeError("내려받기를 멈췄습니다.")
                chunk = r.read(262144)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if progress:
                    progress(got, total)
    except Exception:
        try:
            part.unlink()
        except OSError:
            pass
        raise
    if total and got != total:
        try:
            part.unlink()
        except OSError:
            pass
        raise RuntimeError(f"내려받은 크기가 맞지 않습니다 ({got:,}/{total:,}바이트)")
    os.replace(part, dest)
    return dest


def _sums_assets(assets) -> list[dict]:
    return [a for a in (assets or [])
            if isinstance(a, dict) and a.get("url") and "sha256" in str(a.get("name", "")).lower()]


def verify_download(path, asset: dict, assets=None, timeout: float = 10.0) -> tuple[bool, str]:
    """받은 파일이 릴리즈와 같은지 → (맞음, 사유).

    1순위 GitHub 자산의 sha256 digest, 2순위 SHA256SUMS-*.txt, 둘 다 없으면 크기만 확인하고
    '해시 정보 없음' 이라고 남긴다(예전 릴리즈도 막지 않기 위해).
    """
    path = Path(path)
    try:
        size = path.stat().st_size
        got = sha256_file(path)
    except OSError as e:
        return False, f"받은 파일을 확인하지 못했습니다: {e}"

    want = str((asset or {}).get("sha256") or "").strip().lower()
    source = "릴리즈 해시" if want else ""
    if not want:
        for a in _sums_assets(assets):
            try:
                text_ = _get_text(a["url"], timeout)
            except Exception:                                # noqa: BLE001 — 다음 후보로
                continue
            table = parse_sha256sums(text_)
            name = Path(asset.get("name") or path.name).name
            if name in table:
                want, source = table[name], "SHA256SUMS"
                break

    expect_size = int((asset or {}).get("size") or 0)
    if expect_size and size != expect_size:
        return False, f"크기가 다릅니다 (기록 {expect_size:,} / 받은 {size:,}바이트)"
    if want and got != want:
        return False, f"SHA-256이 다릅니다 (기록 {want[:12]}… / 받은 {got[:12]}…)"
    if want:
        return True, f"SHA-256 확인 ({source})"
    return True, "해시 정보 없음 — 크기만 확인"


def _get_text(url: str, timeout: float) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with _open(req, timeout) as r:
        return r.read().decode("utf-8", "replace")


def human_size(n) -> str:
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit in ("B", "KB") else f"{n:.1f}{unit}"
        n /= 1024.0
    return f"{n:.1f}GB"


# ---------------------------------------------------------------- 적용 스크립트
def mac_app_path(exe=None) -> Path | None:
    """실행 중인 `.app` 번들 경로 — `.../SDI Monitor.app/Contents/MacOS/SDI_Monitor` 에서 찾는다."""
    exe = Path(exe or sys.executable).resolve()
    for p in exe.parents:
        if p.suffix == ".app":
            return p
    fallback = Path("/Applications") / MAC_APP_NAME
    return fallback if fallback.exists() else None


def _ps_quote(value) -> str:
    """PowerShell 작은따옴표 문자열 — 안쪽 ' 는 '' 로."""
    return "'" + str(value).replace("'", "''") + "'"


def windows_install_script(kind: str, installer: Path | str, app_dir: Path | str,
                           exe: Path | str, pid: int, version: str,
                           log_path: Path | str | None = None,
                           zip_path: Path | str | None = None,
                           work_dir: Path | str | None = None) -> str:
    """Windows 설치 스크립트(PowerShell) — 앱이 끝난 뒤 설치/교체하고 다시 실행한다.

    앱 **자신의 PID 하나**만 기다린다. 다른 프로그램이나 설치기 자체를 이름으로 찾아
    닫거나 강제 종료하는 코드는 없다.
    """
    log = Path(log_path or (STORAGE.runtime / "update.log"))
    setup = str(installer) if kind == "installer" else ""
    zpath = str(zip_path or (installer if kind == "portable" else ""))
    work = str(work_dir or download_dir())
    return f"""# SDI Monitor 자동 업데이트 — v{version}
# 앱이 스스로를 덮어쓰지 않도록, 앱이 끝난 뒤에 이 스크립트가 설치·교체하고 다시 엽니다.
$ErrorActionPreference = 'Continue'
$log = {_ps_quote(log)}
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $log) | Out-Null
function Write-Log($m) {{
  Add-Content -LiteralPath $log -Value ("[{{0}}] {{1}}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m)
}}
Write-Log '=== 자동 업데이트 시작 (v{version}) ==='

# 1) 앱이 끝날 때까지 기다린다 (최대 60초)
$targetPid = {int(pid)}
for ($i = 0; $i -lt 120; $i++) {{
  if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) {{ break }}
  Start-Sleep -Milliseconds 500
}}
Write-Log '앱 종료 확인'

$setup = {_ps_quote(setup)}
$zip = {_ps_quote(zpath)}
$appDir = {_ps_quote(app_dir)}
$exe = {_ps_quote(exe)}

if ($setup -and (Test-Path -LiteralPath $setup)) {{
  Write-Log '설치형: 조용히 설치합니다 (UAC 창이 뜨면 허용을 눌러 주세요)'
  # 앱 닫기·재시작 옵션 없이 조용히 설치한다 — 설치기가 다른 프로그램을 건드리지 않게.
  # 앱은 위에서 이미 스스로 끝났다.
  $p = Start-Process -FilePath $setup -Wait -PassThru -ArgumentList `
    '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'
  Write-Log ("설치 프로그램 종료 코드: {{0}}" -f $p.ExitCode)
}}
elseif ($zip -and (Test-Path -LiteralPath $zip)) {{
  # 압축 풀기도 %TEMP%가 아니라 업데이트 폴더에서 — 정리 프로그램에 지워지지 않게.
  $work = {_ps_quote(work)}
  New-Item -ItemType Directory -Force -Path $work | Out-Null
  $tmp = Join-Path $work ('sdi_update_' + [guid]::NewGuid().ToString('N'))
  Write-Log "포터블: 압축을 풉니다 — $tmp"
  Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
  $src = Join-Path $tmp 'SDI_Monitor'
  if (-not (Test-Path -LiteralPath $src)) {{ $src = $tmp }}
  # 설정·클립이 든 SDI_Monitor_Data 는 건드리지 않는다.
  & robocopy $src $appDir /E /XD (Join-Path $appDir 'SDI_Monitor_Data') /NFL /NDL /NJH /NJS /NP | Out-Null
  Write-Log ("파일 교체 완료 (robocopy {{0}})" -f $LASTEXITCODE)
  Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}}
else {{
  Write-Log '받아 둔 설치 파일을 찾지 못했습니다.'
}}

if (Test-Path -LiteralPath $exe) {{
  Write-Log '새 버전을 실행합니다'
  Start-Process -FilePath $exe
}} else {{
  Write-Log "실행 파일이 없습니다: $exe"
}}
Write-Log '=== 자동 업데이트 끝 ==='
"""


def macos_install_script(dmg: Path | str, app: Path | str, pid: int, version: str,
                         log_path: Path | str | None = None,
                         mount_root: str = "/tmp") -> str:
    """macOS 설치 스크립트(bash) — DMG를 붙여 .app을 교체하고 꼬리표 제거·재서명 후 다시 연다."""
    log = Path(log_path or (STORAGE.runtime / "update.log"))
    q = shlex.quote
    safe_ver = re.sub(r"[^0-9A-Za-z._-]", "_", version)
    return f"""#!/bin/bash
# SDI Monitor 자동 업데이트 — v{version}
# 앱이 스스로를 덮어쓰지 않도록, 앱이 끝난 뒤에 이 스크립트가 교체하고 다시 엽니다.
set -u
LOG={q(str(log))}
mkdir -p "$(dirname "$LOG")"
exec >>"$LOG" 2>&1
echo "=== $(date '+%Y-%m-%d %H:%M:%S') 자동 업데이트 시작 (v{version}) ==="

APP={q(str(app))}
DMG={q(str(dmg))}
OLDPID={int(pid)}

# 1) 앱이 끝날 때까지 기다린다 (최대 60초)
for i in $(seq 1 120); do
  if ! kill -0 "$OLDPID" 2>/dev/null; then break; fi
  sleep 0.5
done
echo "앱 종료 확인 (PID $OLDPID)"

# 2) 쓸 수 있는 위치인지 — /Applications 에 권한이 없으면 ~/Applications 로
if [ ! -w "$(dirname "$APP")" ]; then
  ALT="$HOME/Applications/$(basename "$APP")"
  echo "설치 폴더에 쓸 수 없어 $ALT 로 설치합니다."
  mkdir -p "$HOME/Applications"
  APP="$ALT"
fi

MNT="$(mktemp -d {q(mount_root)}/sdi-monitor-update.XXXXXX)"
cleanup() {{
  hdiutil detach "$MNT" -quiet -force >/dev/null 2>&1
  rmdir "$MNT" 2>/dev/null
}}
trap cleanup EXIT

# 3) 디스크 이미지 연결(읽기 전용)
echo "디스크 이미지 연결: $DMG"
if ! hdiutil attach -nobrowse -readonly -mountpoint "$MNT" "$DMG"; then
  echo "디스크 이미지를 열지 못했습니다."
  exit 1
fi

SRC=""
for cand in "$MNT"/*.app; do
  if [ -d "$cand" ]; then SRC="$cand"; break; fi
done
if [ -z "$SRC" ]; then
  echo "디스크 이미지 안에 .app 이 없습니다."
  exit 1
fi

# 4) 이전 버전 백업 → 교체 (실패하면 되돌린다)
BAK="${{APP}}.bak-{safe_ver}"
rm -rf "$BAK"
if [ -d "$APP" ]; then
  ditto "$APP" "$BAK" || echo "백업 실패 — 그대로 진행합니다."
fi
echo "교체: $SRC -> $APP"
rm -rf "$APP"
if ! ditto "$SRC" "$APP"; then
  echo "교체 실패 — 이전 버전으로 되돌립니다."
  rm -rf "$APP"
  if [ -d "$BAK" ]; then ditto "$BAK" "$APP"; fi
  exit 1
fi

# 5) 받은 파일에 붙는 격리 속성 제거 + ad-hoc 서명 (처음 설치와 같은 처리)
xattr -cr "$APP"
codesign --force --deep --sign - "$APP"
if codesign --verify --deep --strict "$APP"; then
  echo "서명 확인 완료"
else
  echo "서명 확인 실패 — 앱은 실행되지만 첫 실행 안내가 필요할 수 있습니다."
fi

hdiutil detach "$MNT" -quiet -force >/dev/null 2>&1
rm -rf "$BAK"
rm -f "$DMG"

echo "새 버전 실행"
open "$APP"
echo "=== $(date '+%Y-%m-%d %H:%M:%S') 자동 업데이트 끝 ==="
"""


def install_context() -> dict:
    """지금 실행 환경에서 자동 적용이 가능한지 — 화면·안내에 쓴다."""
    kind = install_kind()
    ctx = {"frozen": bool(getattr(sys, "frozen", False)), "kind": kind,
           "pid": os.getpid(), "exe": str(Path(sys.executable)), "app": "",
           "app_dir": str(Path(sys.executable).parent), "supported": False,
           "reason": ""}
    if kind == "bundle":
        app = mac_app_path()
        ctx["app"] = str(app) if app else ""
        ctx["supported"] = bool(app)
        ctx["reason"] = "" if app else "실행 중인 .app 번들을 찾지 못했습니다."
    elif kind in ("installer", "portable"):
        ctx["supported"] = True
    elif kind == "source":
        ctx["reason"] = ("소스에서 실행 중입니다 — 자동 적용은 설치형(.exe·.app)에서만 됩니다. "
                         "릴리즈 페이지에서 받아 주세요.")
    else:
        ctx["reason"] = "이 운영체제에서는 자동 적용을 지원하지 않습니다."
    return ctx


def build_install_script(asset: dict, downloaded: Path | str, version: str,
                         ctx: dict | None = None, log_path=None) -> Path:
    """플랫폼에 맞는 설치 스크립트를 파일로 쓴다."""
    ctx = ctx or install_context()
    downloaded = Path(downloaded)
    out_dir = download_dir()
    kind = (asset or {}).get("kind") or ""
    if ctx["kind"] == "bundle" or kind == "dmg":
        if not ctx.get("app"):
            raise RuntimeError(ctx.get("reason") or "실행 중인 .app 번들을 찾지 못했습니다.")
        text = macos_install_script(downloaded, ctx["app"], int(ctx["pid"]), version,
                                    log_path=log_path)
        path = out_dir / f"sdi-monitor-update-v{version}.sh"
    elif ctx["kind"] in ("installer", "portable") or kind in ("installer", "portable"):
        # 설치형인데 Setup exe 가 없어 포터블 zip 으로 대신하는 경우도 있다 — 파일 종류를 따른다.
        script_kind = kind if kind in ("installer", "portable") else ctx["kind"]
        text = windows_install_script(script_kind,
                                      downloaded if script_kind == "installer" else "",
                                      ctx["app_dir"], ctx["exe"], int(ctx["pid"]), version,
                                      log_path=log_path,
                                      zip_path=downloaded if script_kind == "portable" else None)
        path = out_dir / f"sdi-monitor-update-v{version}.ps1"
    else:
        raise RuntimeError(ctx.get("reason") or "자동 적용을 지원하지 않는 환경입니다.")
    path.write_text(text, encoding="utf-8-sig" if path.suffix == ".ps1" else "utf-8")
    return path


def launch_install_script(script: Path | str) -> None:
    """스크립트를 앱과 분리된 프로세스로 띄운다 — 앱이 끝나도 계속 돈다."""
    script = Path(script)
    if _IS_MAC:
        script.chmod(0o755)
        subprocess.Popen(["/bin/bash", str(script)], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        return
    if _IS_WINDOWS:
        flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                          "-WindowStyle", "Hidden", "-File", str(script)],
                         creationflags=flags, close_fds=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    raise RuntimeError("이 운영체제에서는 자동 적용을 지원하지 않습니다.")


# ---------------------------------------------------------------- 상태 관리
class UpdateManager:
    """서버가 들고 있는 업데이트 상태 — 확인·내려받기(스레드)·적용."""

    def __init__(self, runtime_dir=None, current: str | None = None,
                 system: str | None = None):
        self.dir = Path(runtime_dir or STORAGE.updates)
        self.current = current or CURRENT
        self.system = system
        self.lock = threading.Lock()
        self.info: dict | None = None
        self.state = "idle"
        self.progress = 0.0
        self.received = 0
        self.total = 0
        self.message = ""
        self.error = ""
        self.downloaded = ""
        self.verified = ""
        self.thread: threading.Thread | None = None

    # ---- 조회
    def snapshot(self) -> dict:
        with self.lock:
            return {
                "state": self.state, "progress": round(self.progress, 1),
                "received": self.received, "total": self.total,
                "received_text": human_size(self.received), "total_text": human_size(self.total),
                "message": self.message, "error": self.error,
                "downloaded": self.downloaded, "verified": self.verified,
                "current": self.current,
                "latest": (self.info or {}).get("latest", ""),
                "has_update": bool((self.info or {}).get("has_update")),
                "context": install_context(),
            }

    def check(self, timeout: float = 8.0) -> dict:
        with self.lock:
            self.state = "checking"
            self.message = "최신 버전을 확인하는 중…"
            self.error = ""
        try:
            info = check(self.current, timeout=timeout, system=self.system)
        except Exception as e:                                # noqa: BLE001 — 화면에 사유만
            info = {"ok": False, "current": self.current, "error": str(e), "has_update": False,
                    "latest": "", "asset": None, "assets": [], "notes": "", "page": PAGE_LATEST}
        with self.lock:
            self.info = info
            self.state = "idle" if info.get("ok") else "error"
            self.error = "" if info.get("ok") else str(info.get("error") or "확인 실패")
            if info.get("ok"):
                self.message = (f"새 버전 v{info['latest']} 이 있습니다." if info.get("has_update")
                                else f"최신 버전입니다 (v{self.current}).")
                if info.get("has_update") and info.get("asset"):
                    self.message += f" 받을 파일: {info['asset']['name']}"
            else:
                self.message = self.error
        return info

    # ---- 내려받기
    def start_download(self) -> dict:
        info = self.info
        if not info or not info.get("ok"):
            return{"ok": False, "error": "먼저 [업데이트 확인]을 눌러 최신 버전을 확인하세요."}
        if not info.get("has_update"):
            return {"ok": False, "error": f"이미 최신 버전입니다 (v{self.current})."}
        asset = info.get("asset")
        if not asset:
            return {"ok": False, "error": info.get("error") or "받을 파일이 없습니다."}
        with self.lock:
            if self.state == "downloading":
                return {"ok": True, "already": True, "state": self.state}
            if self.state == "ready" and self.downloaded:
                return {"ok": True, "already": True, "state": self.state}
            self.state = "downloading"
            self.progress = 0.0
            self.received = self.total = 0
            self.error = ""
            self.message = f"내려받는 중 — {asset['name']} ({human_size(asset.get('size'))})"
        self.thread = threading.Thread(target=self._download, args=(info, asset), daemon=True)
        self.thread.start()
        return {"ok": True, "state": "downloading", "asset": asset}

    def _progress(self, got: int, total: int) -> None:
        with self.lock:
            self.received = got
            self.total = total or self.total
            self.progress = min(100.0, got * 100.0 / total) if total else 0.0

    def _download(self, info: dict, asset: dict) -> None:
        try:
            dest = download_asset(asset, self.dir, progress=self._progress)
            ok, note = verify_download(dest, asset, info.get("assets") or [])
            if not ok:
                try:
                    dest.unlink()
                except OSError:
                    pass
                raise RuntimeError(note)
            with self.lock:
                self.state = "ready"
                self.progress = 100.0
                self.downloaded = str(dest)
                self.verified = note
                self.message = f"내려받기 완료 — {note}. [적용하고 재시작]을 누르세요."
        except Exception as e:                                # noqa: BLE001 — 화면에 사유
            with self.lock:
                self.state = "error"
                self.error = str(e)
                self.message = f"내려받기 실패 — {e}"

    # ---- 적용
    def apply(self, dry_run: bool = False) -> dict:
        info, asset = self.info or {}, (self.info or {}).get("asset") or {}
        with self.lock:
            if self.state != "ready" or not self.downloaded:
                return {"ok": False, "error": "먼저 업데이트를 내려받아 주세요."}
            downloaded = Path(self.downloaded)
            state = self.state
        if not downloaded.exists():
            return {"ok": False, "error": "내려받은 파일이 없습니다. 다시 내려받아 주세요."}
        ctx = install_context()
        if not ctx["supported"]:
            return {"ok": False, "error": ctx.get("reason") or "자동 적용을 지원하지 않습니다.",
                    "context": ctx}
        try:
            script = build_install_script(asset, downloaded, info.get("latest") or "", ctx)
        except Exception as e:                                # noqa: BLE001
            return {"ok": False, "error": str(e)}
        if dry_run:
            return {"ok": True, "dry_run": True, "script": str(script),
                    "kind": ctx["kind"], "target": ctx.get("app") or ctx.get("app_dir")}
        try:
            launch_install_script(script)
        except Exception as e:                                # noqa: BLE001
            return {"ok": False, "error": f"설치 스크립트를 실행하지 못했습니다: {e}"}
        with self.lock:
            self.state = "applying"
            self.message = "앱을 닫고 새 버전으로 다시 엽니다…"
        return {"ok": True, "state": "applying", "script": str(script),
                "message": "잠시 뒤 앱이 닫히고 새 버전으로 다시 열립니다."}
