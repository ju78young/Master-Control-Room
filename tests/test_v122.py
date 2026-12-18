"""v1.2.2 시험 — 화면 반응속도(체감 지연) 개선.

이번 판에서 바꾼 것 (`static/app.js`)

  1) **계통도 캔버스 복사 루프 적응형**(`dgVideoDraw`)
     · 1080p 8채널에서 한 바퀴가 60~100ms 걸리는데 33ms 고정 간격으로 돌려
       메인 스레드가 쉬지 못했다 → 점유율 50% 이하로 스스로 물러난다.
     · 한 바퀴가 45ms를 넘으면 채널을 절반(1/2·1/4)씩 나눠 라운드로빈으로 그린다.
     · 숨은 창(document.hidden)·화면 밖 네모칸은 건너뛴다.
     · 그리기 판(백킹 스토어)을 네모칸 실제 크기에 맞춘다 — 640×360 고정 복사 낭비 제거.
  2) **숨은 캔버스에 그리지 않는다**(`drawFrame`) — 멀티뷰어에서도 숨은 계통도 노드
     캔버스까지 매 프레임 덮어쓰던 것(8채널 × 15fps)을 없앴다.
  3) **장애 이력 화면은 내용이 그대로면 다시 그리지 않는다**(`renderHistory`).
  4) **진행 중 장애 원인 표를 스냅샷마다 한 번만 만든다**(`causeFor`/`openCauseMap`) —
     채널 × 이력 전수 조회(O(n²))를 없앴다.
  5) **감시 항목 칩은 바뀌었을 때만 다시 그린다**(`renderCell`).
"""
from __future__ import annotations

from pathlib import Path

from sdi_monitor.config import BASE_DIR, VERSION

STATIC = Path(__file__).resolve().parent.parent / "static"
APP_JS = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX_HTML = (STATIC / "index.html").read_text(encoding="utf-8")
README = (BASE_DIR / "README.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 0) 버전·릴리즈 노트
def test_version_bumped():
    assert VERSION == "1.2.2"
    assert ">v1.2.2</span>" in INDEX_HTML


def test_release_notes_exist():
    notes = (BASE_DIR / "RELEASE_NOTES_v1.2.2.md").read_text(encoding="utf-8")
    for token in ("반응속도", "적응형", "아이콘", "자동 업데이트"):
        assert token in notes, f"{token} 빠짐"


def test_readme_mentions_speed_and_icon():
    assert "v1.2.2" in README
    assert "반응속도" in README and "앱 아이콘" in README
    for name in ("SDI_Monitor-Setup-v1.2.2.exe",
                 "SDI_Monitor-v1.2.2-windows-portable.zip",
                 "SDI_Monitor-v1.2.2-macos-arm64.dmg"):
        assert name in README, name


# ---------------------------------------------------------------- 0-1) 아이콘 자산
def test_icon_assets_exist():
    icons = BASE_DIR / "packaging" / "icons"
    for rel in ("SDI_Monitor.ico", "SDI_Monitor.icns", "icon-1024.png"):
        assert (icons / rel).is_file(), rel
        assert (icons / rel).stat().st_size > 1000, rel
    for rel in ("favicon.ico", "favicon-192.png", "apple-touch-icon.png"):
        assert (STATIC / rel).is_file(), rel


def test_icons_wired_into_app_and_packaging():
    assert 'rel="icon" href="/static/favicon.ico"' in INDEX_HTML
    assert 'rel="apple-touch-icon" href="/static/apple-touch-icon.png"' in INDEX_HTML
    spec = (BASE_DIR / "SDI_Monitor.spec").read_text(encoding="utf-8")
    assert 'packaging" / "icons" / "SDI_Monitor.ico"' in spec
    assert 'packaging" / "icons" / "SDI_Monitor.icns"' in spec
    assert "icon=APP_ICON" in spec
    iss = (BASE_DIR / "packaging" / "windows" / "SDI_Monitor.iss").read_text(encoding="utf-8-sig")
    assert "SetupIconFile=" in iss and "SDI_Monitor.ico" in iss


# ---------------------------------------------------------------- 1) 계통도 복사 루프
def test_diagram_loop_adapts_to_cost():
    """간격은 '한 바퀴 비용 × 2' — 점유율 50% 이하, 최소 33ms(30fps 상한 유지)."""
    assert "DGV.cost = Math.max(0.1" in APP_JS
    assert "DGV.gap = Math.max(DGV_MIN_MS, Math.min(DGV_MAX_MS, Math.round(DGV.cost * 2)))" in APP_JS
    assert "const DGV_MAX_MS = 1000;" in APP_JS


def test_diagram_loop_splits_when_expensive():
    assert "const DGV_BUDGET_MS = 45;" in APP_JS
    assert "if (DGV.cost > DGV_BUDGET_MS && DGV.split < 4)" in APP_JS
    assert "const perPass = n ? Math.max(1, Math.ceil(n / Math.max(1, DGV.split))) : 0;" in APP_JS
    assert "if (n) DGV.cursor = (DGV.cursor + perPass) % n;" in APP_JS


def test_diagram_loop_skips_hidden_window_and_sizes_canvas():
    assert "if (S.view !== 'diagram' || document.hidden)" in APP_JS
    assert "if (!cv || !cv.clientWidth) continue;" in APP_JS
    assert "w = Math.max(160, Math.min(640, Math.round((cv.clientWidth || 320) * dpr)))" in APP_JS


def test_diagram_loop_keeps_learning_across_stop():
    """다시 열 때 첫 프레임부터 나눠 그리도록 split은 남긴다."""
    stop = APP_JS.split("function dgVideoStop()", 1)[1].split("\n}", 1)[0]
    assert "DGV.split" not in stop.split("// DGV.split은 그대로 둔다")[1]
    assert "DGV.cursor = 0;" in stop


# ---------------------------------------------------------------- 2) 숨은 캔버스
def test_draw_frame_skips_hidden_canvas():
    block = APP_JS.split("function drawFrame(ch, bmp)", 1)[1].split("\n}", 1)[0]
    assert "cv.offsetParent === null" in block
    assert "drawImage(bmp" in block


# ---------------------------------------------------------------- 3) 이력 화면
def test_history_skips_rebuild_when_unchanged():
    block = APP_JS.split("function renderHistory()", 1)[1].split("\n}", 1)[0]
    assert "p.dataset.sig === sig" in block
    assert "if (p.dataset.sig !== 'empty')" in block


def test_history_signature_uses_cheap_fields():
    """이력 서명은 가벼운 필드(id·상태·지속·원인)만 본다 — 매초 30건 파싱을 피한다."""
    block = APP_JS.split("function renderHistory()", 1)[1].split("\n}", 1)[0]
    assert "i.duration_sec" in block
    assert "i.verdict.cause" in block


# ---------------------------------------------------------------- 4) 판정 원인 캐시
def test_cause_map_is_cached_per_snapshot():
    assert "let _causeCache = { src: null, map: new Map() };" in APP_JS
    assert "if (_causeCache.src === list) return _causeCache.map;" in APP_JS
    # 채널마다 이력 전수를 다시 해석하던 옛 경로가 사라졌다
    assert "incidentList()\n    .map(incidentView)\n    .find(i => i.ch === ch" not in APP_JS


# ---------------------------------------------------------------- 5) 칩
def test_watch_chips_redrawn_only_on_change():
    assert "if (chipsEl._tx !== chipsTx)" in APP_JS


# ---------------------------------------------------------------- 6) 설정·이력 저장
def test_settings_clip_count_is_cached():
    server = (BASE_DIR / "sdi_monitor" / "server.py").read_text(encoding="utf-8")
    assert "def _count_clips()" in server
    assert "_CLIPS_CACHE" in server and "5.0" in server
    assert 'info["clips_count"] = _count_clips()' in server
    assert 'STORAGE.clips.glob("*.mp4")' not in server


def test_incident_save_does_not_hold_lock_while_writing():
    engine = (BASE_DIR / "sdi_monitor" / "engine.py").read_text(encoding="utf-8")
    block = engine.split("def _save_incidents", 1)[1].split("\n    def ", 1)[0]
    after_lock = block.split("try:", 1)[1]
    assert "text = json.dumps(data" in after_lock        # JSON 변환은 락을 놓은 뒤
    assert "tmp.write_text(json.dumps(" not in block     # 쓰기 안에서 다시 변환하지 않는다
