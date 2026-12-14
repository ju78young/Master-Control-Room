"""채널 소스 해석 — 로컬 파일 · 직접 스트림 URL · 유튜브/페이지 URL(yt-dlp).

입력 화면의 소스 칸에 경로 대신 URL을 넣어도 되게 한다.

  D:\\SDI_samples\\ch1.mp4                 → 그대로
  https://example.com/live/stream.m3u8     → 그대로(HLS)
  rtsp://10.0.0.5:8554/main               → 그대로
  https://www.youtube.com/watch?v=...      → yt-dlp로 실제 스트림 주소를 뽑아 저장

유튜브에서 뽑은 주소는 보통 6시간 안팎이면 만료되므로, 다시 보려면 입력 화면에서
한 번 더 「불러오기」를 누르면 된다(원래 주소는 origin으로 함께 저장한다).
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

MEDIA_EXTS = {".mp4", ".mov", ".mkv", ".ts", ".m4v", ".avi", ".webm", ".flv", ".mpd",
              ".m3u8", ".m3u", ".mp3", ".aac", ".flac"}
DIRECT_SCHEMES = ("rtsp://", "rtmp://", "rtmps://", "udp://", "srt://", "rtp://")
HTTP_SCHEMES = ("http://", "https://")
MAX_LEN = 2000

# 실패 원인을 화면 문장으로 바꿀 때 쓰는 표 — (정규식, 안내)
ERROR_HINTS = (
    (r"certificate|CERTIFICATE|SSL|tls|TLS|인증서",
     "HTTPS 인증서 확인 실패 — 앱의 인증서 설정이 적용되지 않았습니다(맥에서 흔함). "
     "앱을 다시 실행하거나, 주소를 http로 바꾸거나, 스트림 주소를 직접 넣어 보세요"),
    (r"yt-dlp|Unsupported URL|no suitable|Unable to extract|Unsupported site",
     "이 주소는 유튜브·페이지 해석으로 열 수 없습니다 — 스트림 주소(.m3u8·.mp4·rtsp)를 직접 넣어 보세요"),
    (r"404|Not Found",
     "주소가 없거나 만료됐습니다(404) — 스트림 주소를 다시 확인하세요"),
    (r"403|Forbidden",
     "서버가 접근을 거부했습니다(403) — 로그인·지역 제한·만료된 주소일 수 있습니다"),
    (r"timed out|timeout|Timeout|Operation timed out",
     "연결 시간 초과 — 주소와 네트워크(방화벽)를 확인하세요"),
    (r"Name or service not known|nodename nor servname|getaddrinfo|No route to host",
     "주소를 찾지 못했습니다 — 인터넷 연결·도메인 이름을 확인하세요"),
    (r"Connection refused|Connection reset|network is unreachable",
     "서버가 연결을 받지 않았습니다 — 서버가 켜져 있는지, 포트·방화벽을 확인하세요"),
    (r"Invalid data found|moov atom not found|could not find codec",
     "영상 형식이 아니거나 파일이 상했습니다 — 다른 주소를 써 보세요"),
)


def explain_error(text: str) -> str:
    """ffmpeg·yt-dlp의 오류 문장 → 화면에 보여 줄 우리말 안내(모르면 원문 축약)."""
    raw = " ".join(str(text or "").split())
    for pattern, hint in ERROR_HINTS:
        if re.search(pattern, raw):
            # 포인터 주소(0x55f…)는 사람에게 의미가 없어 지운다.
            tail = re.sub(r"@ 0x[0-9a-fA-F]+", "", raw)[-160:].strip()
            return f"{hint} ({tail})" if tail else hint
    return raw[-200:] or "원인을 알 수 없는 오류"



def _scheme(value: str) -> str:
    low = value.lower()
    for s in DIRECT_SCHEMES + HTTP_SCHEMES:
        if low.startswith(s):
            return s
    return ""


def is_remote(value: str) -> bool:
    return bool(_scheme((value or "").strip()))


def is_page_url(value: str) -> bool:
    """유튜브·페이지 주소(그 자체로는 재생할 수 없고 yt-dlp로 해석해야 하는 주소)인지."""
    v = (value or "").strip()
    return is_remote(v) and not is_direct_stream(v)


def is_direct_stream(value: str) -> bool:
    """그 자체로 열 수 있는 스트림 주소인지(페이지 주소가 아닌지)."""
    v = (value or "").strip()
    s = _scheme(v)
    if not s:
        return False
    if s in DIRECT_SCHEMES:
        return True
    return Path(v.split("?", 1)[0]).suffix.lower() in MEDIA_EXTS


def yt_dlp_available() -> bool:
    try:
        import yt_dlp  # noqa: F401
        return True
    except Exception:
        return False


def resolve_page_url(url: str, timeout: int = 20) -> tuple[str, str]:
    """유튜브·페이지 주소 → (실제 스트림 URL, 제목).

    v1.1.16 — 해석 전에 certifi 인증서를 환경변수로 물린다. 맥 `.app`에서는 파이썬
    기본 인증서 경로가 없어 yt-dlp의 https 요청이 `CERTIFICATE_VERIFY_FAILED`로
    죽었고, 그 사정이 화면에 안 보인 채 "무신호"로만 남았다.
    """
    try:
        from .certs import configure as _configure_certs

        _configure_certs()
    except Exception:                                        # noqa: BLE001 — 아래 해석을 막지는 않는다
        pass
    try:
        import yt_dlp
    except Exception as exc:                     # pragma: no cover - 환경 의존
        raise ValueError(
            "유튜브·페이지 URL을 열려면 yt-dlp가 필요합니다 (pip install yt-dlp)"
        ) from exc
    opts = {
        "quiet": True, "no_warnings": True, "noplaylist": True,
        "skip_download": True, "cachedir": False, "socket_timeout": timeout,
        "retries": 2, "extractor_retries": 2, "fragment_retries": 2,
        # 영상+음성이 한 파일인 progressive 포맷을 우선한다(병합 없이 바로 재생).
        "format": "b[ext=mp4]/b",
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        # 원인을 그대로 보여 준다 — 예전에는 이 문장이 화면 어디에도 안 남았다.
        raise ValueError(f"URL을 해석하지 못했습니다: {explain_error(exc)}") from exc
    if not isinstance(info, dict):
        raise ValueError("이 주소에서 영상 정보를 찾지 못했습니다")
    if info.get("_type") == "playlist" and info.get("entries"):
        info = info["entries"][0] or {}
    direct = info.get("url")
    if not direct:
        for f in info.get("formats") or []:
            if f.get("url") and f.get("vcodec") not in (None, "none") \
                    and f.get("acodec") not in (None, "none"):
                direct = f["url"]
                break
    if not direct:
        raise ValueError("이 주소에서 바로 재생할 수 있는 스트림을 찾지 못했습니다")
    return direct, (info.get("title") or "")[:60]


def probe_stream(url: str, timeout: float = 8.0) -> dict:
    """주소가 실제로 재생되는지 앱 내장 FFmpeg로 짧게 확인한다(v1.1.16).

    소스를 넣은 직후 "왜 무신호인지"를 화면에 바로 보여 주기 위한 점검이다.
    첫 프레임 하나를 디코딩하면 성공. 어떤 경우에도 예외를 던지지 않는다.
    돌려주는 값: {"ok": bool, "detail": str, "hint": str}
    """
    v = (url or "").strip()
    if not is_remote(v):
        return {"ok": True, "detail": "로컬 파일", "hint": ""}          # 파일은 채널이 직접 연다
    try:
        from .certs import configure as _configure_certs
        from .sysenv import find_ffmpeg, spawn_kwargs

        _configure_certs()
        ffmpeg = find_ffmpeg()
    except Exception as exc:                                  # noqa: BLE001
        return {"ok": False, "detail": f"FFmpeg를 찾지 못했습니다: {exc}", "hint": ""}
    if not ffmpeg:
        return {"ok": False, "detail": "FFmpeg를 찾지 못해 주소를 확인하지 못했습니다", "hint": ""}
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
           "-rw_timeout", str(int(max(2.0, timeout) * 1000000)),
           "-i", v, "-frames:v", "1", "-f", "null", "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=max(4.0, timeout + 4.0), **spawn_kwargs())
    except subprocess.TimeoutExpired:
        return {"ok": False, "detail": "주소 응답이 없습니다(시간 초과)",
                "hint": "연결 시간 초과 — 주소와 네트워크(방화벽)를 확인하세요"}
    except Exception as exc:                                  # noqa: BLE001
        return {"ok": False, "detail": f"주소를 확인하지 못했습니다: {exc}", "hint": ""}
    if p.returncode == 0:
        return {"ok": True, "detail": "연결 확인됨 — 첫 프레임까지 받았습니다", "hint": ""}
    raw = " ".join(((p.stderr or "") + " " + (p.stdout or "")).split())
    detail = raw[-300:] or f"FFmpeg 종료 코드 {p.returncode}"
    return {"ok": False, "detail": detail, "hint": explain_error(detail)}



def resolve(value: str) -> tuple[str, str]:
    """입력값 → (채널에 저장할 소스, 안내문). 잘못된 값은 ValueError."""
    v = (value or "").strip().strip('"').strip("'")
    if not v:
        raise ValueError("주소나 경로가 비었습니다")
    if len(v) > MAX_LEN:
        raise ValueError("주소가 너무 깁니다")
    if not is_remote(v):
        p = Path(v).expanduser()
        if not p.exists():
            raise ValueError(f"파일이 없습니다: {v}")
        return str(p), ""
    if is_direct_stream(v):
        return v, "스트림 주소"
    direct, title = resolve_page_url(v)
    return direct, (f"유튜브/페이지 · {title}" if title else "유튜브/페이지")
