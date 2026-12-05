"""DeckLink 입력 계층 시험 — 장치/포맷 파싱, ffmpeg 명령 구성, 오류 안내."""
import os
import stat
import sys
from pathlib import Path

from sdi_monitor import decklink

DEVICE_OUT = """
[decklink @ 0x55d0] Blackmagic DeckLink devices:
[decklink @ 0x55d0] \t1) DeckLink Quad (1)
[decklink @ 0x55d0] \t2) DeckLink Quad (2)
[decklink @ 0x55d0] \t3) DeckLink Quad (3)
"""

FORMAT_OUT = """
[decklink @ 0x55d0] Supported formats:
[decklink @ 0x55d0]   'Hp59'  1920x1080 59.94 fps
[decklink @ 0x55d0]   'Hi59'  1920x1080 59.94 fps interlaced
[decklink @ 0x55d0]   'Hp50'  1920x1080 50 fps
"""


def test_parse_devices():
    devices = decklink.parse_devices(DEVICE_OUT)
    assert [d["name"] for d in devices] == ["DeckLink Quad (1)", "DeckLink Quad (2)", "DeckLink Quad (3)"]
    assert devices[1]["index"] == 2


def test_parse_formats_dedup():
    fmts = decklink.parse_formats(FORMAT_OUT)
    assert [f["code"] for f in fmts] == ["Hp59", "Hi59", "Hp50"]
    assert fmts[1]["label"] == "1080i59.94"


def test_code_label_roundtrip():
    assert decklink.code_for("1080i59.94") == "Hi59"
    assert decklink.code_for("Hi59") == "Hi59"
    assert decklink.label_for("Hi59") == "1080i59.94"
    assert decklink.code_for("unknown") == "unknown"


def test_build_live_cmd():
    cmd = decklink.build_live_cmd("/usr/bin/ffmpeg", "DeckLink Quad (1)", "1080i59.94", 640, 360, 15)
    s = " ".join(cmd)
    assert "-f decklink" in s and "-format_code Hi59" in s
    assert "DeckLink Quad (1)" in s
    assert "-f nut pipe:1" in s
    assert "pcm_s16le" in s and "rawvideo" in s


def test_list_devices_without_ffmpeg():
    info = decklink.list_devices(configured_path="/nonexistent/ffmpeg")
    if info["ffmpeg"] is None:
        assert info["ok"] is False and "FFmpeg" in info["error"]


def test_list_devices_with_fake_ffmpeg(tmp_path):
    """ffmpeg -list_devices 출력 파싱을 실제 프로세스로 확인."""
    if os.name == "nt":
        return
    fake = tmp_path / "ffmpeg"
    fake.write_text("#!/bin/sh\ncat >&2 <<'EOF'\n" + DEVICE_OUT + "\nEOF\nexit 1\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    info = decklink.list_devices(configured_path=str(fake))
    assert info["ok"] is True
    assert len(info["devices"]) == 3
    assert info["devices"][0]["name"] == "DeckLink Quad (1)"
