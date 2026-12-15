"""브라우저 `<video>` 직접 재생으로 넘기기 위한 판단·프록시 (v1.1.17).

왜 필요한가

  지금까지 화면은 **서버가 디코딩한 JPEG**를 WebSocket으로 받아 canvas에 그렸다.
  8채널을 초당 15~30장 인코딩·전송하면 CPU가 꽉 차고, 소리는 영상과 **다른 연결**로
  따로 받아 립싱크가 1~3초씩 어긋났다.

  브라우저의 `<video>`는 영상과 소리를 한 스트림으로 받아 **GPU로 디코딩·합성**하고,
  화면에 그리는 일도 GPU가 한다(CCTV 웹 뷰어가 부드러운 이유가 이것이다).
  여기서는 "이 채널을 `<video>`로 재생할 수 있는가"를 판단하고,
  HLS·로컬 파일을 브라우저가 읽을 수 있게 **가벼운 프록시**를 제공한다.

  · 로컬 파일 → `/api/ch/{ch}/media`  (Range 요청 지원, 무한 반복은 화면이 `loop`로)
  · HLS(.m3u8) → `/api/ch/{ch}/stream` (플레이리스트의 주소를 프록시 주소로 바꿔 준다)
  · 그 밖(DeckLink·RTSP·RTMP·페이지 주소 등) → 기존 MJPEG 경로 그대로(완전 호환)
"""
from __future__ import annotations

import mimetypes
import os
import re
import threading
import time
from collections import OrderedDict
from typing import Optional
from urllib.parse import quote, unquote, urljoin, urlparse

# 브라우저 `<video>`가 그냥 재생하는 확장자 — H.264/VP8/VP9/AV1 컨테이너.
BROWSER_VIDEO_EXT = {".mp4", ".m4v", ".mov", ".webm", ".ogv", ".ogg"}
HLS_EXT = {".m3u8", ".m3u"}
NOT_BROWSER = {".ts", ".mkv", ".avi", ".flv", ".mpg", ".mpeg", ".m2ts", ".mts"}

# v1.2.0 — 세그먼트 짧은 캐시(서버 메모리). 여러 기기가 같은 세그먼트를 동시에 받아도
#   외부 스트림은 한 번만 받는다(사옥 간·VPN 트래픽이 기기 수만큼 늘지 않게).
#   TTL 5초: 방송사 세그먼트 길이(4~6초) 안에서만 유효하고, 주소가 바뀌면 새로 받는다.
SEG_CACHE_TTL = 5.0
SEG_CACHE_MAX_BYTES = 48 * 1024 * 1024     # 메모리 상한(약 48MB)
SEG_CACHE_ITEM_MAX = 12 * 1024 * 1024      # 12MB가 넘는 큰 세그먼트는 캐시하지 않는다
SEG_STREAM_LIMIT = 64 * 1024 * 1024        # 이보다 큰 응답은 예전처럼 그대로 흘려보낸다
UA = "SDI-Monitor/1.2 (+master-control-room)"

_REASON_DECKLINK = "DeckLink SDI 입력 — 서버가 받아 JPEG로 보냅니다"
_REASON_NONE = "소스가 없습니다"
_REASON_PAGE = "페이지 주소(유튜브 등) — 영상 주소를 풀어야 해서 MJPEG로 보냅니다"
_REASON_RTSP = "RTSP/RTMP/RTSP 계열 주소는 브라우저가 직접 열 수 없습니다"
_REASON_EXT = "브라우저가 직접 재생하지 못하는 형식입니다"


def ext_of(value: str) -> str:
    """주소나 경로의 확장자(소문자, 쿼리 제외)."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw) if "://" in raw else None
    path = parsed.path if parsed else raw
    return os.path.splitext(path)[1].lower()


def content_type_for(path: str) -> str:
    """확장자 → 브라우저가 바로 알아듣는 MIME."""
    ext = ext_of(path)
    fixed = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
             ".webm": "video/webm", ".ogv": "video/ogg", ".ogg": "video/ogg",
             ".m3u8": "application/vnd.apple.mpegurl", ".m3u": "application/vnd.apple.mpegurl",
             ".ts": "video/mp2t", ".m4s": "video/iso.segment", ".aac": "audio/aac",
             ".mp3": "audio/mpeg"}
    if ext in fixed:
        return fixed[ext]
    guess, _enc = mimetypes.guess_type(path)
    return guess or "application/octet-stream"


def plan(ch: int, cfg: Optional[dict], worker=None) -> dict:
    """이 채널을 `<video>`로 재생할 수 있는지 판단한다(순수 함수, 시험 대상).

    돌려주는 모양
      {"mode": "video"|"mjpeg", "kind": "file"|"hls"|"http", "src": "...",
       "loop": bool, "reason": "..."}
    """
    cfg = cfg or {}
    mode = cfg.get("mode", "file")
    path = str(cfg.get("source") or (getattr(worker, "path", "") if worker else "") or "").strip()
    kind = cfg.get("kind") or ""
    base = {"mode": "mjpeg", "kind": "", "src": "", "loop": False, "reason": ""}

    if mode == "decklink":
        return {**base, "reason": _REASON_DECKLINK}
    if not path:
        return {**base, "reason": _REASON_NONE}

    remote = "://" in path
    ext = ext_of(path)

    if not remote:
        if not os.path.isfile(path):
            return {**base, "reason": "파일을 찾지 못했습니다"}
        if ext in NOT_BROWSER:
            return {**base, "reason": f"{ext} 파일은 브라우저가 직접 재생하지 못합니다"}
        if ext in BROWSER_VIDEO_EXT or not ext:
            return {"mode": "video", "kind": "file", "src": f"/api/ch/{ch}/media",
                    "loop": True, "reason": ""}
        return {**base, "reason": _REASON_EXT}

    scheme = path.split("://", 1)[0].lower()
    if scheme in ("rtsp", "rtmp", "rtmps", "udp", "srt", "rtp"):
        return {**base, "reason": _REASON_RTSP}
    if kind == "page" or is_page(path):
        return {**base, "reason": _REASON_PAGE}
    if ext in HLS_EXT:
        return {"mode": "video", "kind": "hls", "src": f"/api/ch/{ch}/stream",
                "loop": False, "reason": ""}
    if ext in NOT_BROWSER:
        return {**base, "reason": f"{ext} 주소는 브라우저가 직접 재생하지 못합니다"}
    if ext in BROWSER_VIDEO_EXT:
        # 진행형(mp4·webm)은 브라우저가 그 주소를 직접 읽는다 — 서버를 거치지 않아
        # CPU도 대역폭도 들지 않고, GPU가 바로 디코딩한다.
        return {"mode": "video", "kind": "http", "src": path, "loop": False, "reason": ""}
    return {**base, "reason": _REASON_EXT}


def is_page(url: str) -> bool:
    """유튜브 같은 '페이지' 주소인지(확장자가 없고 잘 알려진 호스트)."""
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:                                          # noqa: BLE001
        return False
    if not host:
        return False
    return any(host == h or host.endswith("." + h) for h in (
        "youtube.com", "youtu.be", "vimeo.com", "twitch.tv", "chzzk.naver.com"))


_PLAYLIST_EXT = (".m3u8", ".m3u")
_URI_ATTR = re.compile(r'URI="([^"]+)"')


def rewrite_playlist(text: str, base_url: str, prefix: str,
                    sub_prefix: Optional[str] = None) -> str:
    """HLS 플레이리스트의 주소를 우리 프록시 주소로 바꾼다(순수 함수).

    · 줄 하나가 주소인 경우 → `prefix + 절대주소`
    · `#EXT-X-KEY:URI="..."`, `#EXT-X-MEDIA:URI="..."` 같은 속성도 함께 바꾼다
    · 상대 주소는 base_url 기준으로 절대 주소로 만든 뒤 바꾼다

    v1.1.18 — **하위 플레이리스트는 `sub_prefix`로 보낸다.**
      대부분의 방송사 주소는 마스터 플레이리스트(`index.m3u8`)가 화질별 하위
      플레이리스트(`1_2/index.m3u8?tkn=…`)를 가리키는 2단 구조다. 하위
      플레이리스트까지 세그먼트 주소(`/seg`)로 보내면 hls.js가 그것을 그냥
      미디어 파일로 읽어 버려 안쪽 `.ts` 주소를 풀지 못한다(→ 'HLS 재생 실패').
      하위 플레이리스트는 다시 `/stream`으로 보내 내부 주소를 한 번 더 바꿔 준다.
    """
    sub = sub_prefix or prefix

    def _url(line: str) -> str:
        absolute = urljoin(base_url, line)
        head = sub if ext_of(absolute) in _PLAYLIST_EXT else prefix
        return head + quote(absolute, safe="")

    out_lines: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            out_lines.append(raw)
            continue
        if line.startswith("#"):
            def _sub(m: re.Match) -> str:
                return 'URI="' + _url(m.group(1)) + '"'

            out_lines.append(_URI_ATTR.sub(_sub, raw))
            continue
        out_lines.append(_url(line))
    text_out = "\n".join(out_lines)
    if (text or "").endswith("\n") and not text_out.endswith("\n"):
        text_out += "\n"
    return text_out


class AllowList:
    """HLS 프록시가 열어도 되는 주소 — 소스 호스트와, 플레이리스트에서 본 호스트만.

    열린 프록시(아무 주소나 대신 받아 주는 것)가 되지 않게 하기 위한 최소 장치다.
    채널마다 최근에 본 주소를 조금만 기억한다(세그먼트 수백 개 → 상한).
    """

    def __init__(self, limit: int = 400) -> None:
        self.limit = limit
        self._hosts: dict[int, set[str]] = {}
        self._urls: dict[int, OrderedDict[str, float]] = {}
        self._lock = threading.Lock()

    def reset(self, ch: int) -> None:
        with self._lock:
            self._hosts.pop(ch, None)
            self._urls.pop(ch, None)

    def allow_source(self, ch: int, url: str) -> None:
        host = (urlparse(url).hostname or "").lower()
        if not host:
            return
        with self._lock:
            self._hosts.setdefault(ch, set()).add(host)
            self._urls.setdefault(ch, OrderedDict())[url] = time.time()

    def allow(self, ch: int, url: str) -> bool:
        with self._lock:
            host = (urlparse(url).hostname or "").lower()
            if host and host in self._hosts.get(ch, set()):
                return True
            urls = self._urls.get(ch)
            if urls and url in urls:
                return True
        return False

    def remember(self, ch: int, url: str, host_url: str = "") -> None:
        """플러그인이 가리킨 주소를 기억한다 — 같은 호스트는 통째로 허용."""
        host = (urlparse(url).hostname or "").lower()
        with self._lock:
            if host:
                self._hosts.setdefault(ch, set()).add(host)
            urls = self._urls.setdefault(ch, OrderedDict())
            urls[url] = time.time()
            while len(urls) > self.limit:
                urls.popitem(last=False)

    def hosts(self, ch: int) -> list[str]:
        with self._lock:
            return sorted(self._hosts.get(ch, set()))


def open_stream(url: str, range_header: str = "", timeout: float = 20.0):
    """주소를 열어 스트림 응답을 돌려준다 — 인증서는 앱과 같은 묶음을 쓴다.

    v1.2.0 — **연결 풀(Keep-Alive)을 재사용**한다. 플레이리스트·세그먼트를 기기 수만큼,
    채널 수만큼 받을 때 매번 TCP·TLS를 새로 열면 지연과 끊김이 생긴다. 세션 하나를
    계속 쓰면 같은 방송사 서버와의 연결을 그대로 다시 쓴다.

    `requests`가 없으면 urllib로 물러난다(둘 다 실패하면 예외를 그대로 올린다).
    """
    try:
        from .certs import configure

        configure()
    except Exception:                                          # noqa: BLE001
        pass
    headers = {"User-Agent": UA, "Accept": "*/*"}
    if range_header:
        headers["Range"] = range_header
    return session().get(url, headers=headers, stream=True, timeout=timeout,
                         verify=_verify())


_SESSION = None
_SESSION_LOCK = threading.Lock()


def session():
    """HLS·플레이리스트용 하나뿐인 연결 풀 세션(v1.2.0).

    연결을 닫지 않고 돌려주므로 같은 호스트로 이어지는 요청이 Keep-Alive로 재사용된다.
    """
    global _SESSION
    if _SESSION is not None:
        return _SESSION
    with _SESSION_LOCK:
        if _SESSION is None:
            import requests
            from requests.adapters import HTTPAdapter

            s = requests.Session()
            # 채널·기기 수만큼 동시에 열려도 끊기지 않게 풀을 넉넉히 둔다.
            adapter = HTTPAdapter(pool_connections=16, pool_maxsize=32, max_retries=0,
                                  pool_block=False)
            s.mount("http://", adapter)
            s.mount("https://", adapter)
            s.headers.update({"User-Agent": UA, "Accept": "*/*",
                              "Accept-Encoding": "identity"})
            _SESSION = s
        return _SESSION


def reset_session() -> None:
    """세션을 닫아 버린다(시험·종료용) — 다음 요청이 새 풀을 만든다."""
    global _SESSION
    with _SESSION_LOCK:
        s, _SESSION = _SESSION, None
    try:
        if s is not None:
            s.close()
    except Exception:                                          # noqa: BLE001
        pass


class SegmentCache:
    """HLS 세그먼트 짧은 TTL 메모리 캐시 (v1.2.0).

    같은 세그먼트를 여러 기기(사옥 A·B, VPN 접속 폰)가 거의 동시에 달라고 해도
    외부 스트림은 한 번만 받는다. 용량 상한을 두어 메모리가 고정된다.
    """

    def __init__(self, ttl: float = SEG_CACHE_TTL,
                 max_bytes: int = SEG_CACHE_MAX_BYTES) -> None:
        self.ttl = float(ttl)
        self.max_bytes = max(1, int(max_bytes))
        self._items: "OrderedDict[str, tuple[float, bytes, dict]]" = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    @property
    def bytes_used(self) -> int:
        return self._bytes

    def get(self, key: str) -> Optional[tuple[bytes, dict]]:
        with self._lock:
            item = self._items.get(key)
            if item is None:
                self.misses += 1
                return None
            ts, body, headers = item
            if time.time() - ts > self.ttl:
                self._items.pop(key, None)
                self._bytes = max(0, self._bytes - len(body))
                self.misses += 1
                return None
            self._items.move_to_end(key)
            self.hits += 1
            return body, dict(headers)

    def put(self, key: str, body: bytes, headers: Optional[dict] = None) -> bool:
        size = len(body or b"")
        if size <= 0 or size > SEG_CACHE_ITEM_MAX:
            return False
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._bytes = max(0, self._bytes - len(old[1]))
            self._items[key] = (time.time(), bytes(body), dict(headers or {}))
            self._bytes += size
            while self._bytes > self.max_bytes and self._items:
                _k, (_t, old_body, _h) = self._items.popitem(last=False)
                self._bytes = max(0, self._bytes - len(old_body))
        return True

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0

    def stats(self) -> dict:
        with self._lock:
            return {"items": len(self._items), "bytes": self._bytes,
                    "hits": self.hits, "misses": self.misses, "ttl": self.ttl}


def _verify():
    """인증서 검증에 쓸 파일 — certifi가 있으면 그 묶음(맥 .app 대비)."""
    try:
        from .certs import ca_bundle

        path = ca_bundle()
        return path or True
    except Exception:                                          # noqa: BLE001
        return True


def fetch_text(url: str, timeout: float = 15.0) -> tuple[int, str, dict]:
    """플레이리스트 본문 받기 — (상태코드, 본문, 필요한 헤더)."""
    r = open_stream(url, timeout=timeout)
    try:
        code = int(getattr(r, "status_code", 200))
        text = r.text if hasattr(r, "text") else ""
        headers = {k: v for k, v in dict(getattr(r, "headers", {}) or {}).items()
                   if k.lower() in ("content-type", "content-length", "last-modified")}
        return code, text, headers
    finally:
        try:
            r.close()
        except Exception:                                      # noqa: BLE001
            pass


_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def parse_range(header: str, size: int) -> Optional[tuple[int, int]]:
    """`Range: bytes=a-b` → (시작, 끝) 포함 범위. 지원하지 않는 형식이면 None.

    끝을 넘는 요청은 파일 크기로 잘라 준다(브라우저가 늘 이렇게 요청한다).
    """
    if not header or size <= 0:
        return None
    m = _RANGE_RE.match(header.strip())
    if not m:
        return None
    a, b = m.group(1), m.group(2)
    if not a and not b:
        return None
    if not a:                                              # bytes=-500 (끝에서 500바이트)
        n = int(b or 0)
        if n <= 0:
            return None
        start = max(0, size - n)
        return start, size - 1
    start = int(a)
    if start >= size:
        return None
    end = int(b) if b else size - 1
    return start, min(end, size - 1)


def iter_file(path: str, start: int, end: int, chunk: int = 256 * 1024):
    """파일의 한 구간을 조각내어 읽는다(Range 응답용)."""
    remaining = end - start + 1
    with open(path, "rb") as f:
        f.seek(start)
        while remaining > 0:
            data = f.read(min(chunk, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


def safe_local(path: str) -> bool:
    """로컬 파일 경로가 실제 파일인지(디렉터리·빈 경로 거르기)."""
    try:
        return bool(path) and os.path.isfile(path)
    except OSError:
        return False


def unquote_url(value: str) -> str:
    return unquote(str(value or "")).strip()
