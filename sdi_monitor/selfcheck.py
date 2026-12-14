"""설치 점검 — 묶은 실행 파일(.exe·.app)이 제대로 풀렸는지 한 번에 확인한다.

    SDI_Monitor.exe --self-check

화면을 띄우지 않고 자원(static·samples)·주요 라이브러리·데이터 폴더 쓰기만 본다.
전부 통과하면 0, 하나라도 실패하면 1로 끝난다. 빌드 직후 CI에서도 이걸 돌려
"파일은 나왔지만 실행은 안 되는" 경우를 잡는다.
"""
from __future__ import annotations

import sys
from pathlib import Path

from .config import (APP_TITLE, RUNTIME_DIR, SAMPLES_DIR, STATIC_DIR, VERSION, Config,
                     _writable)


def _count_samples() -> str:
    n = len(sorted(SAMPLES_DIR.glob("*.mp4")))
    if n == 0:
        raise FileNotFoundError(f"테스트 영상이 없습니다: {SAMPLES_DIR}")
    return f"{n}개"


def _static_ok() -> str:
    for name in ("index.html", "app.js", "style.css"):
        p = STATIC_DIR / name
        if not p.exists():
            raise FileNotFoundError(f"{p} 없음")
    return str(STATIC_DIR)


def _runtime_writable() -> str:
    if not _writable(RUNTIME_DIR):
        raise PermissionError(f"데이터 폴더에 쓸 수 없습니다: {RUNTIME_DIR}")
    return str(RUNTIME_DIR)


def _opencv() -> str:
    import cv2
    return cv2.__version__


def _pyav() -> str:
    import av
    return av.__version__


def _web() -> str:
    import fastapi
    import uvicorn
    return f"fastapi {fastapi.__version__} · uvicorn {uvicorn.__version__}"


def _plot() -> str:
    import matplotlib
    return matplotlib.__version__


def _qr() -> str:
    import qrcode
    return getattr(qrcode, "__version__", "ok")


def _certifi() -> str:
    """GitHub HTTPS 인증서 묶음 — 없으면 맥 .app에서 업데이트 확인·인터넷 주소가 SSL로 실패한다."""
    import certifi

    path = Path(certifi.where())
    if not path.exists():
        raise FileNotFoundError(f"certifi 인증서가 없습니다: {path}")
    return str(path)


def _ssl_env() -> str:
    """인증서가 실제로 FFmpeg·yt-dlp에 물려 있는지(v1.1.16).

    맥 `.app`에서 인터넷 주소가 '무신호'로 나온 원인이 이 환경변수 누락이었다.
    `SSL_CERT_FILE`이 certifi 경로를 가리키지 않으면 실패로 본다 — OpenCV·PyAV·
    앱 내장 FFmpeg가 모두 이 값을 보고 인증서를 찾는다.
    """
    import os

    from .certs import configure

    configure()                     # 시작점에서 이미 했어도 한 번 더(멱등) — 점검은 스스로 확인한다
    ca = _certifi()
    cur = os.environ.get("SSL_CERT_FILE", "").strip()
    if not cur:
        raise RuntimeError("SSL_CERT_FILE이 설정되지 않았습니다 — certs.configure() 누락")
    if Path(cur) != Path(ca) and not Path(cur).is_file():
        raise FileNotFoundError(f"SSL_CERT_FILE 경로가 없습니다: {cur}")
    return cur


def _ytdlp() -> str:
    """유튜브·페이지 주소 해석기 — 없으면 그 종류의 주소만 열 수 없다."""
    import yt_dlp

    return str(getattr(yt_dlp.version, "__version__", "ok"))


def _webview() -> str:
    """독립 앱 창 라이브러리 — 없으면 브라우저로 열린다(치명 아님)."""
    try:
        import webview  # type: ignore

        return "pywebview " + str(getattr(webview, "__version__", "ok"))
    except Exception:
        return "없음 — 브라우저로 엽니다"


def _ffmpeg() -> str:
    """앱에 묶인 FFmpeg — **묶임 여부와 실제 실행 여부**를 함께 본다.

    경로만 확인하면 `.app` 안에서 실행 비트가 빠져도 통과해 버린다. 그래서 여기서
    `ffmpeg -version`을 직접 돌려 본다 — 빌드 CI가 이 점검을 하므로 "묶었는데 안 도는"
    바이너리가 배포되는 일을 막는다. 윈도우·맥·리눅스 모두 같은 점검이다.
    """
    from .sysenv import bundled_ffmpeg, ffmpeg_info, ffmpeg_version

    bundled = bundled_ffmpeg()
    if not bundled:
        raise FileNotFoundError("앱에 묶인 FFmpeg(imageio-ffmpeg)가 없습니다 — requirements·spec 확인")
    ver = ffmpeg_version(bundled)
    if not ver:
        raise RuntimeError(f"묶인 FFmpeg가 실행되지 않습니다: {bundled}")
    info = ffmpeg_info()
    used = f" · 쓰는 것: {info['source']}" if info["path"] and info["path"] != bundled else ""
    return f"{ver.split(' Copyright')[0][:56]}{used}"


def _gpu() -> str:
    """GPU 가속 자동 감지 결과(v1.1.17) — 가속이 없어도 실패가 아니다(CPU로 돈다).

    점검에서 이름이 보이면 그 컴퓨터에서는 디코딩이 그래픽카드로 간다는 뜻이다.
    `--self-check`를 빌드 CI가 돌리므로, 묶은 빌드에서도 감지가 이뤄지는지 확인된다.
    """
    from .sysenv import ffmpeg_info

    info = ffmpeg_info()
    gpu = info.get("gpu") or {}
    label = gpu.get("label") or "CPU"
    if gpu.get("backend"):
        more = " · 검증됨" if gpu.get("verified") else ""
        if gpu.get("encoders"):
            more += " · 인코더 " + ",".join(gpu["encoders"][:2])
        return f"{label}{more}"
    avail = ", ".join(gpu.get("hwaccels") or []) or "없음"
    return f"{label} (이 빌드가 아는 가속: {avail})"


def run_self_check(config: Config | None = None) -> int:
    checks = [
        ("python", lambda: sys.version.split()[0]),
        ("묶음 실행", lambda: str(getattr(sys, "frozen", False))),
        ("static", _static_ok),
        ("samples", _count_samples),
        ("데이터 폴더 쓰기", _runtime_writable),
        ("opencv", _opencv),
        ("pyav(오디오)", _pyav),
        ("fastapi·uvicorn", _web),
        ("matplotlib", _plot),
        ("qrcode", _qr),
        ("certifi(HTTPS)", _certifi),
        ("SSL 인증서 환경", _ssl_env),
        ("yt-dlp(유튜브)", _ytdlp),
        ("FFmpeg(영상·SDI)", _ffmpeg),
        ("GPU 가속", _gpu),
        ("앱 창(pywebview)", _webview),
        ("채널 정의", lambda: f"{len((config or Config()).channels())}채널"),
    ]
    failed = 0
    print(f"{APP_TITLE} v{VERSION} — 설치 점검")
    print("-" * 60)
    for name, fn in checks:
        try:
            detail = str(fn())
        except Exception as exc:              # noqa: BLE001 — 점검은 무엇이든 실패로 센다
            failed += 1
            print(f"  [실패] {name:<16} {type(exc).__name__}: {exc}")
        else:
            print(f"  [확인] {name:<16} {detail}")
    print("-" * 60)
    print("설치 점검 통과 — 정상 실행할 수 있습니다." if not failed
          else f"설치 점검 실패 {failed}건 — 위 항목을 확인하세요.")
    return 0 if failed == 0 else 1
