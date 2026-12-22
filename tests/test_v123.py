"""v1.2.3 시험 — 버전 표시·릴리즈 노트·README."""
from __future__ import annotations

from sdi_monitor.config import BASE_DIR, VERSION

STATIC = BASE_DIR / "static"
INDEX_HTML = (STATIC / "index.html").read_text(encoding="utf-8")
README = (BASE_DIR / "README.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 0) 버전·문서
def test_version_bumped():
    assert VERSION == "1.2.3"
    assert ">v1.2.3</span>" in INDEX_HTML


def test_release_notes_exist():
    notes = (BASE_DIR / "RELEASE_NOTES_v1.2.3.md").read_text(encoding="utf-8")
    for token in ("동시 저장", "캔버스 캐시", "분할", "이력", "화면 밖", "클립 개수"):
        assert token in notes, f"{token} 빠짐"


def test_readme_mentions_v123():
    assert "v1.2.3" in README
    for name in ("SDI_Monitor-Setup-v1.2.3.exe",
                 "SDI_Monitor-v1.2.3-windows-portable.zip",
                 "SDI_Monitor-v1.2.3-macos-arm64.dmg"):
        assert name in README, name

