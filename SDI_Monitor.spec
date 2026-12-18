# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 빌드 정의 — 윈도우(.exe)와 macOS(.app)를 이 파일 하나로 만든다.

    python -m PyInstaller SDI_Monitor.spec --noconfirm --clean

결과
  윈도우 : dist/SDI_Monitor/SDI_Monitor.exe   (onedir — Inno Setup 설치형의 원본)
  macOS  : dist/SDI Monitor.app               (BUNDLE — hdiutil .dmg의 원본)

자원(static·samples)은 번들 안에 넣고, runtime(설정·클립·이력)은 sdi_monitor/config.py가
사용자 쓰기 가능 폴더(SDI_Monitor_Data)로 잡는다. .app·Program Files 는 읽기 전용이라
번들 안에 쓰면 첫 실행에서 바로 실패한다.
"""
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH)  # noqa: F821 — PyInstaller가 넣어 주는 전역
VERSION = re.search(r'VERSION = "([^"]+)"',
                    (ROOT / "sdi_monitor" / "config.py").read_text(encoding="utf-8")).group(1)
IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")

# v1.2.2 — 앱 아이콘(tools/make_icons.py가 만든다). 없으면 예전처럼 아이콘 없이 빌드한다.
ICON_ICO = ROOT / "packaging" / "icons" / "SDI_Monitor.ico"
ICON_ICNS = ROOT / "packaging" / "icons" / "SDI_Monitor.icns"
APP_ICON = str(ICON_ICO) if IS_WIN and ICON_ICO.exists() else (
    str(ICON_ICNS) if IS_MAC and ICON_ICNS.exists() else None)

datas = [
    (str(ROOT / "static"), "static"),
    (str(ROOT / "samples"), "samples"),
]
binaries: list = []
# uvicorn은 프로토콜·루프 구현을 문자열로 골라 import 하므로 정적 분석에 안 잡힌다.
hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan.on",
    "websockets.legacy.server",
    "websockets.server",
    "qrcode.image.pil",
    "yt_dlp",
    # GitHub HTTPS — 번들에서 시스템 인증서를 못 찾는 문제(SSL: CERTIFICATE_VERIFY_FAILED) 방지
    "certifi",
]

# PyAV는 휠 안에 FFmpeg 공유 라이브러리를 함께 들고 있어 바이너리까지 모아야 한다.
# certifi는 cacert.pem(데이터 파일)을 번들에 넣어야 .app/.exe에서 GitHub HTTPS가 된다.
# imageio-ffmpeg는 **플랫폼별 FFmpeg 정적 실행 파일**을 휠 안에 들고 있다 — 그대로 묶으면
# 사용자가 brew·수동 설치를 하지 않아도 SDI 보드 감시를 뺀 나머지가 바로 돌아간다(v1.1.1).
# 데이터 파일은 실행 비트가 빠질 수 있어 sdi_monitor/sysenv.py가 풀린 뒤 chmod로 살린다.
for _pkg in ("av", "certifi", "imageio_ffmpeg"):
    _d, _b, _h = collect_all(_pkg)
    datas += _d
    binaries += _b
    hiddenimports += _h

# pywebview — 독립 앱 창. 설치돼 있지 않은 환경(시험·CI 분석)에서는 조용히 건너뛴다.
try:
    _d, _b, _h = collect_all("webview")
    datas += _d
    binaries += _b
    hiddenimports += _h
    hiddenimports += ["webview.platforms.winforms", "webview.platforms.edgechromium",
                      "webview.platforms.cocoa"]
except Exception as _exc:  # noqa: BLE001
    print(f"[spec] pywebview를 모으지 못했습니다(브라우저 폴백으로 빌드): {_exc}")

a = Analysis(  # noqa: F821
    [str(ROOT / "app_entry.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6", "wx",
              "IPython", "notebook", "jupyter", "pytest", "sphinx"],
    noarchive=False,
)

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SDI_Monitor",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,          # 실행하면 주소·QR 안내가 창에 보이고 Ctrl+C로 끝낸다
    disable_windowed_traceback=False,
    version=str(ROOT / "packaging" / "windows" / "version_info.txt") if IS_WIN else None,
    icon=APP_ICON,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="SDI_Monitor",
)

if IS_MAC:
    app = BUNDLE(  # noqa: F821
        coll,
        name="SDI Monitor.app",
        icon=APP_ICON,
        bundle_identifier="kr.ubc.sdi-monitor",
        version=VERSION,
        info_plist={
            "CFBundleName": "SDI Monitor",
            "CFBundleDisplayName": "SDI 주조정실 출력 감시",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
            "LSApplicationCategoryType": "public.app-category.utilities",
            "NSHumanReadableCopyright": "울산방송 기술국 · 사내 시연용",
        },
    )
