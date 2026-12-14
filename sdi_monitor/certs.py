"""HTTPS 인증서 묶음(certifi)을 앱 전체에 물려 준다 — 맥(macOS)에서 특히 중요하다.

왜 필요한가 (v1.1.16)

  윈도우는 파이썬의 `ssl`이 **윈도우 인증서 저장소**를 그대로 읽는다. 그래서
  https 인터넷 주소·유튜브 해석·업데이트 확인이 특별한 설정 없이 된다.
  맥(macOS)은 다르다. 파이썬 `ssl`의 기본 인증서 경로가 `.app` 번들 안에 없어서
  `SSL: CERTIFICATE_VERIFY_FAILED`가 나고, 화면에는 그 사정이 안 보인 채
  **"무신호"** 로만 남았다.

  인증서 문제는 한 곳이 아니다. 같은 실패가 세 갈래에서 난다.
    1. `yt-dlp`·`urllib`(유튜브·페이지 주소 해석) — 파이썬 ssl 기본 경로
    2. OpenCV가 들고 있는 FFmpeg(cv2.VideoCapture) — OpenSSL 기본 경로
    3. PyAV(오디오)·앱 내장 FFmpeg(영상 파이프) — OpenSSL 기본 경로

  OpenSSL은 `SSL_CERT_FILE` 환경변수를 읽어 신뢰할 인증서 파일을 정한다.
  그래서 **프로그램이 시작할 때 이 변수들을 certifi의 cacert.pem으로 맞춰 두면**
  세 갈래가 한 번에 해결된다. (윈도우에서도 해가 없다 — 같은 묶음을 쓰게 될 뿐이다.)
"""
from __future__ import annotations

import os
from pathlib import Path

# OpenSSL·requests·curl이 각각 읽는 변수 이름들 — 하나라도 빠지면 그 도구만 실패한다.
ENV_KEYS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")

_applied: dict | None = None


def ca_bundle() -> str:
    """신뢰할 인증서 파일 경로 — certifi의 cacert.pem(묶음 안 포함). 없으면 ""."""
    try:
        import certifi

        path = Path(certifi.where())
        if path.is_file():
            return str(path)
    except Exception:                                          # noqa: BLE001 — 아래 대체 경로
        pass
    # PyInstaller `.app`/`.exe` 안에서 import가 실패하는 경우 → 묶인 파일을 직접 찾는다.
    try:
        from .sysenv import bundle_dir

        for cand in (bundle_dir() / "certifi" / "cacert.pem",
                     bundle_dir() / "certifi" / "cacert.pem".upper()):
            if cand.is_file():
                return str(cand)
    except Exception:                                          # noqa: BLE001
        pass
    return ""


def configure(force: bool = False) -> dict:
    """SSL_CERT_FILE·REQUESTS_CA_BUNDLE·CURL_CA_BUNDLE을 인증서 묶음으로 맞춘다.

    · 이미 사용자가 직접 지정한 값(파일이 실제로 있는 것)은 건드리지 않는다.
    · 한 번만 적용한다(force=True면 다시).
    · 돌려주는 dict는 화면·점검·로그에 그대로 쓴다.
    """
    global _applied
    if _applied is not None and not force:
        return dict(_applied)
    path = ca_bundle()
    out: dict = {"ca_bundle": path, "set": [], "kept": [], "ok": bool(path)}
    if not path:
        out["error"] = "certifi 인증서 파일을 찾지 못했습니다"
        _applied = out
        return dict(out)
    for key in ENV_KEYS:
        cur = os.environ.get(key, "").strip()
        if cur and Path(cur).is_file():
            out["kept"].append(key)      # 사용자가 지정한 유효한 값은 그대로 둔다
            continue
        os.environ[key] = path
        out["set"].append(key)
    _applied = out
    return dict(out)


def info() -> dict:
    """지금 상태 요약 — self-check·화면 표시용(적용을 새로 하지 않는다)."""
    cur = _applied or {}
    return {"ca_bundle": cur.get("ca_bundle", "") or ca_bundle(),
            "env": {k: os.environ.get(k, "") for k in ENV_KEYS},
            "applied": bool(cur.get("ok", False))}
