"""EPG(편성표) 연동 (v1.1.6) — 지금 프로그램 중인지 판단해 로고 검사를 게이팅한다.

로고는 프로그램 시간에만 나오므로, 편성표상 지금 프로그램이 아니면 로고 검사를
쉰다(광고 시간 오알람 방지). 편성표 소스 우선순위:

  1. 사내 플레이아웃·자동화 편성표(연결했을 때만) — 송출 기준이라 가장 정확하다.
  2. UBC 홈페이지 TV 편성표 자동 가져오기 — 주기적으로 홈페이지를 읽는다.
     홈페이지 구조가 바뀌면 가져오기가 실패할 수 있으니, 실패하면 로그를 남기고
     아래로 폴백한다. 가져오기 실패가 감시를 멈추게 하지는 않는다.
  3. XMLTV 파일(epg2xml 등으로 받은 xmltv.xml).
  4. 채널별 시간대 수동 설정(로고 검사 시간대) — EPG가 없어도 동작한다.

주의: 지역 방송 자체 편성은 인터넷 EPG에 없을 수 있다. UBC 홈페이지 편성표는
대체로 맞지만, 최종 송출 기준은 사내 플레이아웃 편성표가 가장 정확하다.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

KST = timezone(timedelta(hours=9))

# UBC 홈페이지 TV 편성표(온에어) 페이지 — 기본값. 홈페이지 구조가 바뀌면
# 설정에서 주소를 바꿀 수 있다. 라디오 온에어 주소(/onair/radio)와 같은 패턴이다.
UBC_SCHEDULE_URL_DEFAULT = "https://www.ubc.co.kr/onair/tv"

EPG_REFRESH_MINUTES_DEFAULT = 30
EPG_REFRESH_MIN = 5
EPG_REFRESH_MAX = 240


@dataclass
class Programme:
    channel_id: str
    title: str
    start: datetime
    stop: datetime

    def covers(self, dt: datetime) -> bool:
        return self.start <= dt < self.stop


@dataclass
class EpgData:
    """한 소스에서 가져온 편성표 — 채널별 프로그램 목록."""
    source: str
    channels: dict[str, str] = field(default_factory=dict)   # id → 표시 이름
    programmes: dict[str, list[Programme]] = field(default_factory=dict)
    fetched_at: Optional[datetime] = None
    error: str = ""

    def current(self, channel_id: str, dt: datetime) -> Optional[Programme]:
        for p in self.programmes.get(channel_id) or []:
            if p.covers(dt):
                return p
        return None

    def has_channel(self, channel_id: str) -> bool:
        return channel_id in self.programmes and bool(self.programmes[channel_id])


def _parse_xmltv_time(raw: str) -> Optional[datetime]:
    """XMLTV 시각 'YYYYMMDDHHMMSS +0900' → aware datetime. 시간대 없으면 KST로 본다."""
    raw = (raw or "").strip()
    m = re.match(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})?\s*([+-]\d{4})?$", raw)
    if not m:
        return None
    y, mo, d, h, mi, s = (int(m.group(i) or 0) for i in (1, 2, 3, 4, 5, 6))
    tz = m.group(7)
    if tz:
        sign = 1 if tz[0] == "+" else -1
        off = timedelta(hours=int(tz[1:3]), minutes=int(tz[3:5])) * sign
        zone = timezone(off)
    else:
        zone = KST
    try:
        return datetime(y, mo, d, h, mi, s, tzinfo=zone)
    except ValueError:
        return None


def parse_xmltv(text: str, source: str = "xmltv") -> EpgData:
    """XMLTV 문서 파싱 — epg2xml 등이 만든 xmltv.xml 형식."""
    data = EpgData(source=source, fetched_at=datetime.now(KST))
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        data.error = f"XMLTV 파싱 실패: {exc}"
        return data
    for ch in root.findall("channel"):
        cid = ch.get("id") or ""
        if not cid:
            continue
        name = ""
        for dn in ch.findall("display-name"):
            if dn.text and dn.text.strip():
                name = dn.text.strip()
                break
        data.channels[cid] = name or cid
    for pr in root.findall("programme"):
        cid = pr.get("channel") or ""
        start = _parse_xmltv_time(pr.get("start") or "")
        stop = _parse_xmltv_time(pr.get("stop") or "")
        if not cid or start is None or stop is None or stop <= start:
            continue
        title = ""
        for t in pr.findall("title"):
            if t.text and t.text.strip():
                title = t.text.strip()
                break
        data.programmes.setdefault(cid, []).append(
            Programme(cid, title or "(제목 없음)", start, stop))
    for lst in data.programmes.values():
        lst.sort(key=lambda p: p.start)
    return data


def parse_xmltv_file(path: Path) -> EpgData:
    p = Path(path)
    if not p.is_file():
        return EpgData(source="xmltv", error=f"XMLTV 파일이 없습니다: {path}")
    try:
        return parse_xmltv(p.read_text(encoding="utf-8"), source="xmltv")
    except OSError as exc:
        return EpgData(source="xmltv", error=f"XMLTV 파일을 읽지 못했습니다: {exc}")
    except Exception as exc:                                  # noqa: BLE001 — 파싱 실패는 상태로
        return EpgData(source="xmltv", error=f"XMLTV 파싱 실패: {exc}")


# ---------------------------------------------------------------- UBC 홈페이지
_TIME_LINE = re.compile(r"^(\d{1,2}):(\d{2})\s*[~\-–—]?\s*(.+)$")


def _norm_hour(hour: int, day: datetime) -> datetime:
    """24:50 같은 표기(자정 넘김)를 다음 날 00:50으로 바꾼다."""
    if hour >= 24:
        return day.replace(hour=hour - 24, minute=0, second=0) + timedelta(days=1)
    return day.replace(hour=hour, minute=0, second=0)


def parse_ubc_html(html: str, day: Optional[datetime] = None,
                   channel_id: str = "ubc-tv") -> list[Programme]:
    """UBC 홈페이지 편성표 HTML에서 오늘의 프로그램 시간대를 뽑는다.

    홈페이지 구조가 여러 가지일 수 있어, 태그를 벗긴 뒤 'HH:MM 제목' 형태의
    줄을 시간 순서대로 모아 프로그램으로 만든다(끝 시간은 다음 프로그램 시작).
    한 줄도 못 찾으면 빈 목록 — 부르는 쪽이 실패로 보고 폴백한다.
    """
    day = day or datetime.now(KST)
    base = day.replace(hour=0, minute=0, second=0, microsecond=0)
    text = re.sub(r"<script.*?</script>", " ", html or "", flags=re.S | re.I)
    text = re.sub(r"<style.*?</style>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", "\n", text)
    text = re.sub(r"&nbsp;?", " ", text)
    text = re.sub(r"&amp;", "&", text)
    rows: list[tuple[int, str]] = []
    for line in text.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        m = _TIME_LINE.match(line)
        if not m:
            continue
        hour, minute = int(m.group(1)), int(m.group(2))
        title = re.sub(r"\s+", " ", m.group(3)).strip(" -–—~")
        if hour > 28 or not title or len(title) > 120:
            continue
        # 시간만 있고 제목이 없는 칸(표 머리 등)은 건너뛴다.
        if re.fullmatch(r"[\d:~\-\s]*", title):
            continue
        rows.append((hour * 60 + minute, title))
    # 같은 시각이 여러 번 나오면(모바일·PC 중복) 처음 것만 쓴다.
    seen: dict[int, str] = {}
    for minute, title in rows:
        seen.setdefault(minute, title)
    ordered = sorted(seen.items())
    out: list[Programme] = []
    for i, (minute, title) in enumerate(ordered):
        start = base + timedelta(minutes=minute)
        if minute >= 24 * 60:      # 24:xx → 다음 날로
            start = base + timedelta(days=1, minutes=minute - 24 * 60)
        if i + 1 < len(ordered):
            nxt = ordered[i + 1][0]
            stop = base + timedelta(minutes=nxt)
            if nxt >= 24 * 60:
                stop = base + timedelta(days=1, minutes=nxt - 24 * 60)
        else:
            stop = start + timedelta(minutes=30)
        if stop > start:
            out.append(Programme(channel_id, title, start, stop))
    return out


def fetch_ubc_schedule(url: str, day: Optional[datetime] = None,
                       timeout: float = 15.0) -> EpgData:
    """UBC 홈페이지에서 오늘 편성표를 가져온다 — 실패하면 error에 사유를 남긴다."""
    day = day or datetime.now(KST)
    data = EpgData(source="ubc", fetched_at=datetime.now(KST))
    if not (url or "").strip():
        data.error = "UBC 편성표 주소가 비었습니다(설정 → EPG 연동)"
        return data
    try:
        req = urllib.request.Request(
            url.strip(),
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                                  "Chrome/120.0 Safari/537.36"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except Exception as exc:                                   # noqa: BLE001 — 실패는 상태로
        data.error = f"UBC 홈페이지 가져오기 실패: {exc}"[:200]
        return data
    try:
        html = raw.decode("utf-8", errors="replace")
    except Exception as exc:                                   # noqa: BLE001
        data.error = f"UBC 홈페이지 읽기 실패: {exc}"[:200]
        return data
    programmes = parse_ubc_html(html, day)
    if not programmes:
        data.error = ("UBC 홈페이지에서 편성표를 찾지 못했습니다 — "
                      "홈페이지 구조가 바뀌었을 수 있습니다(설정에서 주소 확인)")
        return data
    data.programmes = {"ubc-tv": programmes}
    data.channels = {"ubc-tv": "UBC TV"}
    return data


# ---------------------------------------------------------------- 플레이아웃(추후 연결)
def parse_playout_json(text: str) -> EpgData:
    """사내 플레이아웃·자동화 편성표 JSON — 나중에 그쪽 파일/API를 연결할 때 쓴다.

    형식: {"programmes": [{"channel": "ubc-tv", "title": "...",
    "start": "2026-12-12T06:00:00+09:00", "stop": "2026-12-12T07:00:00+09:00"}]}
    """
    data = EpgData(source="playout", fetched_at=datetime.now(KST))
    try:
        doc = json.loads(text)
    except Exception as exc:
        data.error = f"플레이아웃 편성표 JSON 파싱 실패: {exc}"
        return data
    items = doc.get("programmes") if isinstance(doc, dict) else None
    if not isinstance(items, list):
        data.error = "플레이아웃 편성표 형식이 잘못되었습니다(programmes 배열)"
        return data
    for item in items:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("channel") or "")
        try:
            start = datetime.fromisoformat(str(item.get("start") or ""))
            stop = datetime.fromisoformat(str(item.get("stop") or ""))
        except ValueError:
            continue
        if start.tzinfo is None:
            start = start.replace(tzinfo=KST)
        if stop.tzinfo is None:
            stop = stop.replace(tzinfo=KST)
        if not cid or stop <= start:
            continue
        title = str(item.get("title") or "(제목 없음)")
        data.programmes.setdefault(cid, []).append(Programme(cid, title, start, stop))
        data.channels.setdefault(cid, cid)
    for lst in data.programmes.values():
        lst.sort(key=lambda p: p.start)
    return data


class ScheduleSource:
    """편성표 소스 한 개 — 나중에 새 소스(플레이아웃 API 등)를 붙일 때 이 모양으로."""

    name = "base"

    def fetch(self) -> EpgData:
        raise NotImplementedError


class UbcWebSource(ScheduleSource):
    name = "ubc"

    def __init__(self, url: str) -> None:
        self.url = url

    def fetch(self) -> EpgData:
        return fetch_ubc_schedule(self.url)


class XmltvFileSource(ScheduleSource):
    name = "xmltv"

    def __init__(self, path: str) -> None:
        self.path = path

    def fetch(self) -> EpgData:
        return parse_xmltv_file(Path(self.path))


class PlayoutSource(ScheduleSource):
    """사내 플레이아웃·자동화 편성표 — 파일(JSON) 또는 URL을 나중에 연결한다.

    아직 연결하지 않았으면(경로·주소가 비었으면) 조용히 비어 있는 상태로 둔다.
    """

    name = "playout"

    def __init__(self, path: str = "", url: str = "") -> None:
        self.path = path
        self.url = url

    @property
    def configured(self) -> bool:
        return bool((self.path or "").strip() or (self.url or "").strip())

    def fetch(self) -> EpgData:
        if not self.configured:
            return EpgData(source="playout", error="플레이아웃 편성표가 연결되지 않았습니다")
        if (self.url or "").strip():
            try:
                req = urllib.request.Request(self.url.strip(),
                                             headers={"User-Agent": "SDI-Monitor/1.0"})
                with urllib.request.urlopen(req, timeout=15.0) as resp:
                    return parse_playout_json(resp.read().decode("utf-8", errors="replace"))
            except Exception as exc:                           # noqa: BLE001 — 실패는 상태로
                return EpgData(source="playout",
                               error=f"플레이아웃 편성표 가져오기 실패: {exc}"[:200])
        p = Path(self.path)
        if not p.is_file():
            return EpgData(source="playout", error=f"플레이아웃 편성표 파일이 없습니다: {self.path}")
        try:
            return parse_playout_json(p.read_text(encoding="utf-8"))
        except OSError as exc:
            return EpgData(source="playout", error=f"플레이아웃 편성표 읽기 실패: {exc}")


class EpgManager:
    """편성표 관리자 — 소스 우선순위로 '지금 프로그램 중인지'를 판단한다.

    우선순위: 플레이아웃(연결 시) > UBC 홈페이지 > XMLTV 파일 > 없음(수동 시간대로 폴백).
    가져오기는 주기적으로 새로 하고, 실패하면 직전 데이터를 유지한 채 로그만 남긴다.
    가져오기가 아예 안 된 채널은 알 수 없음(None)을 돌려줘, 부르는 쪽이
    채널별 시간대 수동 설정으로 폴백하게 한다.
    """

    def __init__(self, settings_getter, mapping_getter=None,
                 refresh_minutes: int = EPG_REFRESH_MINUTES_DEFAULT,
                 sources=None) -> None:
        # settings_getter: () -> epg 설정 dict. Config를 직접 물지 않아 시험이 쉽다.
        # sources: ScheduleSource 목록을 직접 주면(시험용 가짜 소스) 설정 대신 그걸 쓴다.
        self._settings = settings_getter
        self._mapping = mapping_getter or (lambda: {})
        self._data: dict[str, EpgData] = {}
        self._last_fetch: dict[str, float] = {}
        self._log: list[dict] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._refresh_minutes = refresh_minutes
        self._sources_override = sources
        self._refreshing = False

    # ---------------- 주기 갱신 ----------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="epg-refresh", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception:                                  # noqa: BLE001 — 스레드는 계속
                pass
            self._stop.wait(60.0)

    def refresh(self, force: bool = False) -> dict:
        """모든 소스를 새로 가져온다 — 실패한 소스는 직전 데이터를 유지한다."""
        cfg = self._settings() or {}
        interval = self._interval(cfg)
        now = time.time()
        out: dict[str, dict] = {}
        sources = self._sources(cfg)
        for src in sources:
            last = self._last_fetch.get(src.name, 0.0)
            if not force and now - last < interval:
                out[src.name] = self._status_of(src.name)
                continue
            data = src.fetch()
            with self._lock:
                self._last_fetch[src.name] = now
                if data.error:
                    self._log.append({"at": datetime.now(KST).isoformat(timespec="seconds"),
                                      "source": src.name, "error": data.error})
                    self._log = self._log[-20:]
                    # 직전 데이터가 있으면 유지하고, 없으면 빈 상태로 둔다.
                    if src.name not in self._data:
                        self._data[src.name] = data
                else:
                    self._data[src.name] = data
            out[src.name] = self._status_of(src.name)
        return out

    def refresh_async(self) -> bool:
        """갱신 주기가 지났으면 백그라운드에서 새로 가져온다 — 엔진 틱을 막지 않는다.

        홈페이지 가져오기는 몇 초가 걸릴 수 있어, 판정 루프(0.2초)에서 직접
        부르면 화면이 멈춘다. 새로고침 중에는 직전 데이터를 그대로 쓴다.
        """
        cfg = self._settings() or {}
        interval = self._interval(cfg)
        now = time.time()
        with self._lock:
            stale = any(now - self._last_fetch.get(s.name, 0.0) >= interval
                        for s in self._sources(cfg))
            if not stale or self._refreshing:
                return False
            self._refreshing = True

        def _run() -> None:
            try:
                self.refresh()
            except Exception:                                  # noqa: BLE001 — 스레드는 계속
                pass
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=_run, name="epg-refresh-once", daemon=True).start()
        return True

    def _interval(self, cfg: dict) -> float:
        try:
            minutes = float(cfg.get("refresh_minutes") or EPG_REFRESH_MINUTES_DEFAULT)
        except (TypeError, ValueError):
            minutes = EPG_REFRESH_MINUTES_DEFAULT
        minutes = max(EPG_REFRESH_MIN, min(EPG_REFRESH_MAX, minutes))
        return minutes * 60.0

    def _sources(self, cfg: dict) -> list[ScheduleSource]:
        if self._sources_override is not None:
            return list(self._sources_override)
        return [
            PlayoutSource(str(cfg.get("playout_path") or ""),
                          str(cfg.get("playout_url") or "")),
            UbcWebSource(str(cfg.get("ubc_url") or UBC_SCHEDULE_URL_DEFAULT)),
            XmltvFileSource(str(cfg.get("xmltv_path") or "")),
        ]

    def _status_of(self, name: str) -> dict:
        d = self._data.get(name)
        if d is None:
            return {"source": name, "ok": False, "programmes": 0, "error": "아직 가져오지 않음"}
        n = sum(len(v) for v in d.programmes.values())
        return {"source": name, "ok": not bool(d.error), "programmes": n,
                "fetched_at": d.fetched_at.isoformat(timespec="seconds") if d.fetched_at else "",
                "channels": sorted(d.channels),
                "error": d.error}

    def status(self) -> dict:
        with self._lock:
            return {"sources": [self._status_of(n) for n in ("playout", "ubc", "xmltv")],
                    "log": list(self._log[-10:])}

    # ---------------- 지금 프로그램 중인지 ----------------
    def channel_epg_id(self, ch: int) -> str:
        """우리 채널 번호 → EPG 채널 ID. 매핑이 없으면 UBC TV(ubc-tv)로 본다."""
        mapping = self._mapping() or {}
        raw = str(mapping.get(str(ch)) or mapping.get(ch) or "").strip()
        return raw or "ubc-tv"

    def program_now(self, ch: int, dt: Optional[datetime] = None
                    ) -> tuple[Optional[bool], str, str]:
        """(프로그램 중인지, 쓴 소스, 지금 프로그램 제목).

        True/False가 나오면 그 소스를 쓴 것이고, None이면 어떤 소스에도
        이 채널·이 시각의 편성표가 없어서 수동 시간대로 폴백해야 한다.
        """
        dt = dt or datetime.now(KST)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        # 갱신 주기가 지났으면 백그라운드에서 새로 가져온다(실패해도 직전 데이터로 판단).
        self.refresh_async()
        cid = self.channel_epg_id(ch)
        with self._lock:
            datas = dict(self._data)
        for name in ("playout", "ubc", "xmltv"):
            data = datas.get(name)
            if data is None or data.error and not data.programmes:
                continue
            if not data.has_channel(cid):
                continue
            prog = data.current(cid, dt)
            if prog is not None:
                return True, name, prog.title
            # 이 소스에 이 채널 편성표는 있는데 지금 프로그램이 없다 → 광고·쉬는 시간.
            return False, name, ""
        return None, "none", ""

    def current_programme(self, ch: int, dt: Optional[datetime] = None) -> dict:
        now, source, title = self.program_now(ch, dt)
        return {"ch": ch, "program_now": now, "source": source, "title": title}
