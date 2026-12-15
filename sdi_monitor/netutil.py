"""LAN·Tailscale 주소와 QR 코드 — 다른 사무실·외부에서 휴대폰으로 접속할 때 쓴다."""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from .config import STORAGE

# Tailscale이 기기에 주는 주소 대역(CGNAT 100.64.0.0/10).
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

_ts_cache: tuple[float, str | None] = (0.0, None)
_TS_TTL = 10.0   # 설정 화면을 열 때마다 tailscale 명령을 부르지 않는다


def lan_ip() -> str:
    """기본 경로가 쓰는 LAN IP. 실패하면 127.0.0.1."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"
    finally:
        s.close()


def all_ips() -> list[str]:
    ips = {lan_ip()}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except Exception:
        pass
    return sorted(ips)


def is_tailscale_ip(ip: str) -> bool:
    """100.64.0.0/10 대역인가 — Tailscale 주소인지 가리는 기준."""
    try:
        return ipaddress.ip_address(str(ip).strip()) in TAILSCALE_NET
    except Exception:
        return False


def _tailscale_cli() -> str | None:
    """tailscale 실행 파일 경로. PATH에 없으면 설치 기본 위치를 본다."""
    found = shutil.which("tailscale")
    if found:
        return found
    candidates = []
    if sys.platform == "darwin":
        candidates = ["/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                      "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale"]
    elif sys.platform.startswith("win"):
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                     os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
            candidates.append(str(Path(base) / "Tailscale" / "tailscale.exe"))
    for c in candidates:
        if Path(c).exists():
            return c
    return None


def _from_cli() -> str | None:
    cli = _tailscale_cli()
    if not cli:
        return None
    try:
        kw = {}
        if sys.platform.startswith("win"):
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run([cli, "ip", "-4"], capture_output=True, text=True,
                             timeout=3, **kw)
    except Exception:
        return None
    if out.returncode != 0:
        return None
    for ip in _IPV4.findall(out.stdout or ""):
        if is_tailscale_ip(ip):
            return ip
    return None


def _from_interfaces() -> str | None:
    """명령이 없을 때 — 인터페이스 주소 목록에서 100.64/10 대역을 찾는다."""
    candidates = set(all_ips())
    # Tailscale MagicDNS(100.100.100.100) 쪽 경로가 있으면 그 인터페이스 주소가 나온다.
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("100.100.100.100", 53))
        candidates.add(s.getsockname()[0])
    except Exception:
        pass
    finally:
        s.close()
    # OS 주소 목록(ipconfig·ifconfig·ip addr) — 호스트명 조회에 안 잡히는 가상 어댑터용.
    cmds = (["ipconfig"],) if sys.platform.startswith("win") else \
        (["ifconfig"], ["ip", "-4", "addr"])
    for cmd in cmds:
        exe = shutil.which(cmd[0])
        if not exe:
            continue
        try:
            kw = {}
            if sys.platform.startswith("win"):
                kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.run([exe, *cmd[1:]], capture_output=True, text=True,
                                 timeout=3, **kw)
            candidates.update(_IPV4.findall(out.stdout or ""))
        except Exception:
            pass
    for ip in sorted(candidates):
        if is_tailscale_ip(ip):
            return ip
    return None


def tailscale_ip(force: bool = False) -> str | None:
    """Tailscale이 켜져 있으면 이 기기의 100.x.x.x 주소, 꺼져 있으면 None.

    `tailscale ip -4`를 먼저 보고, 명령이 없으면 인터페이스 주소에서
    100.64.0.0/10 대역을 찾는다. 결과는 10초 캐시한다.
    """
    global _ts_cache
    now = time.monotonic()
    if not force and now - _ts_cache[0] < _TS_TTL:
        return _ts_cache[1]
    ip = _from_cli() or _from_interfaces()
    _ts_cache = (now, ip)
    return ip


def tailscale_url(port: int) -> str | None:
    """Tailscale 접속 주소. 꺼져 있으면 None."""
    ip = tailscale_ip()
    return f"http://{ip}:{int(port)}" if ip else None


def qr_png(url: str, path: Path | None = None) -> Path | None:
    """URL QR 코드 PNG. qrcode 미설치면 None(앱은 나머지 기능으로 동작)."""
    try:
        import qrcode
    except Exception:
        return None
    path = path or (STORAGE.runtime / "qr.png")
    path.parent.mkdir(parents=True, exist_ok=True)
    qr = qrcode.QRCode(box_size=6, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0b0e11", back_color="#ffffff")
    img.save(path)
    return path
