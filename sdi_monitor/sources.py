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

from pathlib import Path

MEDIA_EXTS = {".mp4", ".mov", ".mkv", ".ts", ".m4v", ".avi", ".webm", ".flv", ".mpd",
              ".m3u8", ".m3u", ".mp3", ".aac", ".flac"}
DIRECT_SCHEMES = ("rtsp://", "rtmp://", "rtmps://", "udp://", "srt://", "rtp://")
HTTP_SCHEMES = ("http://", "https://")
MAX_LEN = 2000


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
    """유튜브·페이지 주소 → (실제 스트림 URL, 제목)."""
    try:
        import yt_dlp
    except Exception as exc:                     # pragma: no cover - 환경 의존
        raise ValueError(
            "유튜브·페이지 URL을 열려면 yt-dlp가 필요합니다 (pip install yt-dlp)"
        ) from exc
    opts = {
        "quiet": True, "no_warnings": True, "noplaylist": True,
        "skip_download": True, "cachedir": False, "socket_timeout": timeout,
        # 영상+음성이 한 파일인 progressive 포맷을 우선한다(병합 없이 바로 재생).
        "format": "b[ext=mp4]/b",
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        raise ValueError(f"URL을 해석하지 못했습니다: {exc}") from exc
    if info.get("_type") == "playlist" and info.get("entries"):
        info = info["entries"][0]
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
