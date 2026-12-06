"""LAN 주소·QR 코드 — 다른 사무실에서 휴대폰으로 접속할 때 쓴다."""
from __future__ import annotations

import socket
from pathlib import Path

from .config import STORAGE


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
