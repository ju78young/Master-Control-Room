"""v1.1.16 — 속도 개선(화면 전송·JPEG 타이밍·SDI 디인터레이스).

- 화면 전송 루프: 0.09초 대기를 0.03초로 줄이고, 전송이 밀리면 다음 틱에
  못 보낸 채널부터 이어서 보낸다(항상 CH1부터 보내 뒤 채널이 굶던 문제).
  화면이 붙은 뒤 추가한 채널도 last에 없어 끊기지 않게 get으로 읽는다.
- 프리뷰 JPEG: 간격을 딱 맞춰 비교하면 몇 ms 일찍 도착한 프레임이 통째로
  버려져 15fps 입력이 9~10fps가 됐다. 예정 시각 + 1/4 간격 여유로 잰다.
- SDI 인터레이스: yadif 전체 디인터레이스 대신 한쪽 필드만 뽑고(field),
  fps 필터를 scale 앞에 둬 버릴 프레임을 먼저 버린다.
- 브라우저: 채널마다 디코딩은 한 번에 하나, 밀리면 최신 프레임만 그린다.
"""
from __future__ import annotations

from sdi_monitor import decklink
from sdi_monitor.config import BASE_DIR, VERSION

STATIC = BASE_DIR / "static"
SRC = BASE_DIR / "sdi_monitor"


def _read(path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")


def test_version_1115():
    assert VERSION == "1.1.16"
    assert ">v1.1.16</span>" in _read(STATIC / "index.html")


def test_decklink_field_extract_and_fps_first():
    inter = " ".join(decklink.build_live_cmd("/usr/bin/ffmpeg", "DeckLink Quad (1)",
                                             "1080i59.94", 640, 360, 15))
    assert "field=type=top,fps=15" in inter
    assert "yadif" not in inter
    # fps가 scale보다 앞 — 버릴 프레임은 줄이기 전에 버린다
    assert inter.index("fps=") < inter.index("scale=")
    prog = " ".join(decklink.build_live_cmd("/usr/bin/ffmpeg", "DeckLink Quad (1)",
                                            "1080p30", 640, 360, 15))
    assert "field=" not in prog
    assert "fps=15,scale=640:360" in prog


def test_video_loop_round_robin_and_short_sleep():
    src = _read(SRC / "server.py")
    assert "await asyncio.sleep(0.03)" in src
    assert "await asyncio.sleep(0.09)" not in src
    assert "last.get(ch, 0.0)" in src          # 접속 중 추가한 채널도 끊기지 않음
    assert "start = (i + 1) % n" in src        # 못 보낸 채널부터 이어서 전송


def test_jpeg_due_time_scheduling():
    src = _read(SRC / "channel.py")
    assert "_jpeg_due" in src
    assert "ts >= self._jpeg_due - interval * 0.25" in src
    assert "_last_jpeg" not in src


def test_browser_paints_latest_only():
    js = _read(STATIC / "app.js")
    assert "paintLatest" in js
    assert "videoQ" in js
