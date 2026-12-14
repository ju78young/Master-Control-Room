"""설정·채널 정의·경로.

감시 입력 8개는 사용자가 지정한 실제 구성이다.

  CH1 SBS NET main   CH2 Master SW 출력   CH3 EMER OUT(예비)   CH4 VANC MAIN
  CH5 VANC SUB       CH6 라우드니스 main   CH7 라우드니스 SUB    CH8 MUX OUT

채널 제목·부제·설명은 설정 화면에서 고칠 수 있고(runtime/channels.json), 멀티뷰어·
계통도·알림·리포트가 모두 같은 값을 읽으므로 수정 즉시 함께 반영된다.
포트 배정과 감시 항목은 계획서 표 2·표 3, 판정 임계값은 표 9·10을 기준으로 한다.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from .epg import EPG_REFRESH_MINUTES_DEFAULT, UBC_SCHEDULE_URL_DEFAULT, EpgManager
from .logo import LOGO_DEFAULT, normalize_logo_config
from .sources import is_remote

VERSION = "1.1.18"

# 멀티뷰어 레이아웃 템플릿(v1.1.16) — 정의는 sdi_monitor/layouts.py 한 곳에 있다.
#   균등 2×2·3×2·4×2·3×3·4×3·4×4 · 대형 강조(듀얼·1+3·1+4·1+5·1+7·2+8) · PGM 3종
# 화면(app.js)도 이 표를 /api/settings로 받아 쓰므로 목록이 어긋나지 않는다.
from . import layouts as _layouts

LAYOUT_TEMPLATES = {k: {"label": v["label"], "desc": v["desc"]}
                    for k, v in _layouts.LAYOUTS.items()}
LAYOUT_ORDER = list(_layouts.LAYOUT_ORDER)
DEFAULT_LAYOUT = _layouts.DEFAULT_LAYOUT
DISPLAY_MENU_SIDES = ("top", "right")            # 메뉴(설정창) 위치 — 상단(기본) · 오른쪽
DISPLAY_ALARM_POSITIONS = ("right", "left", "top", "bottom")   # 상태창(알람 카드) 위치
APP_TITLE = "SDI 주조정실 출력 감시"

# 입력 종류 — 화면에서 한 곳(입력 종류)만 고르고, 종류에 맞는 칸만 보여 준다.
INPUT_KINDS = {
    "sample": "테스트 영상",
    "file": "로컬 파일",
    "url": "유튜브·스트림 URL",
    "decklink": "SDI 보드",
}
BOARD_PORTS = 8

_IS_MAC = sys.platform == "darwin"
_IS_WINDOWS = sys.platform.startswith("win")


def _bundle_dir() -> Path:
    """PyInstaller로 묶은 실행 파일 안에서 자원(static·samples)이 놓인 폴더.

    onefile은 임시 압축 해제 폴더, onedir·.app 은 실행 파일 옆 `_internal`이 된다.
    """
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


BASE_DIR = _bundle_dir()
SAMPLES_DIR = BASE_DIR / "samples"
STATIC_DIR = BASE_DIR / "static"


def _writable(p: Path) -> bool:
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def pointer_path() -> Path:
    """저장 폴더 지정(포인터) 파일 — 어느 runtime 폴더에서든 같은 값을 읽는다.

    SDI_MONITOR_HOME을 주면 그 아래 `.sdi_monitor/data_dir.json`을 쓴다(시험·여러 계정).
    """
    home = Path(os.environ.get("SDI_MONITOR_HOME") or Path.home())
    return home / ".sdi_monitor" / "data_dir.json"


def load_data_dir_pointer() -> Path | None:
    """사용자가 설정 화면에서 고른 저장 폴더 — 없거나 쓸 수 없으면 None."""
    try:
        data = json.loads(pointer_path().read_text(encoding="utf-8"))
    except Exception:
        return None
    raw = str((data or {}).get("data_dir") or "").strip()
    if not raw:
        return None
    p = Path(raw).expanduser()
    return p if _writable(p) else None


def runtime_candidates() -> list[Path]:
    """설정·클립·이력(runtime)을 둘 수 있는 폴더 후보 — 앞에서부터 쓴다.

    설치형 실행 파일(Program Files·/Applications)은 번들 내부가 읽기 전용이라
    실행 옆 폴더 → 사용자 홈 → 임시 폴더 순으로 쓰기 가능한 곳을 고른다.
    SDI_MONITOR_RUNTIME 환경변수를 주면 그 폴더를 가장 먼저 쓰고,
    설정 화면에서 고른 저장 폴더(포인터)가 있으면 그다음으로 쓴다.
    """
    cands: list[Path] = []
    env = os.environ.get("SDI_MONITOR_RUNTIME")
    if env:
        cands.append(Path(env).expanduser())
    picked = load_data_dir_pointer()
    if picked is not None:
        cands.append(picked)
    if getattr(sys, "frozen", False):
        if not _IS_MAC:      # 윈도우 포터블: 실행 파일 옆에 데이터를 둔다
            cands.append(Path(sys.executable).resolve().parent / "SDI_Monitor_Data")
        cands.append(Path.home() / "SDI_Monitor_Data")
        cands.append(Path(tempfile.gettempdir()) / "SDI_Monitor_Data")
    else:
        cands.append(BASE_DIR / "runtime")
    return cands


def _pick_runtime_dir() -> Path:
    cands = runtime_candidates()
    for cand in cands:
        if _writable(cand):
            return cand
    return cands[-1]


class Storage:
    """데이터 폴더 묶음 — 설정 화면에서 폴더를 바꾸면 즉시 새 경로로 다시 잡는다.

    엔진·서버는 이 객체를 통해서만 클립·스냅샷·이력 경로를 읽으므로, 폴더를 바꾸면
    재시작 없이 다음 저장부터 새 폴더에 쌓인다(서버의 /media 도 같은 객체를 본다).
    """

    SUBDIRS = ("clips", "snapshots", "graphs", "logs", "incidents", "reports", "updates",
               "logos", "models")   # v1.1.6 — 참조 로고·YOLO 모델 파일

    def __init__(self, root: Path) -> None:
        self.root: Path = Path(root)
        self.set_root(root)

    def set_root(self, root: Path) -> None:
        self.root = Path(root)
        for name in self.SUBDIRS:
            folder = self.root / name
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            setattr(self, name, folder)

    @property
    def runtime(self) -> Path:
        return self.root

    def as_dict(self) -> dict:
        return {"data_dir": str(self.root), "clips": str(self.clips),
                "snapshots": str(self.snapshots), "graphs": str(self.graphs),
                "incidents": str(self.incidents), "reports": str(self.reports)}


RUNTIME_DIR = _pick_runtime_dir()
STORAGE = Storage(RUNTIME_DIR)
CLIP_DIR = STORAGE.clips
SNAP_DIR = STORAGE.snapshots
GRAPH_DIR = STORAGE.graphs
LOG_DIR = STORAGE.logs
INCIDENT_DIR = STORAGE.incidents
REPORT_DIR = STORAGE.reports


def set_data_dir(path: str) -> dict:
    """저장 폴더 변경 — 쓰기 검증 → 기존 설정 복사 → 포인터 저장 → 즉시 적용.

    돌려주는 값: {ok, data_dir, previous, copied[], pointer_saved, message}
    """
    raw = str(path or "").strip()
    if not raw:
        raise ValueError("저장 폴더 경로가 비었습니다")
    target = Path(raw).expanduser()
    if target.exists() and not target.is_dir():
        raise ValueError(f"폴더가 아니라 파일입니다: {target}")
    if not _writable(target):
        raise ValueError(f"이 폴더에 쓸 수 없습니다: {target}")
    target = target.resolve()
    old = STORAGE.root
    copied: list[str] = []
    if target != old.resolve():
        for name in ("settings.json", "channels.json", "diagram.json"):
            src, dst = old / name, target / name
            if src.exists() and not dst.exists():
                try:
                    shutil.copy2(src, dst)
                    copied.append(name)
                except OSError:
                    pass
    STORAGE.set_root(target)
    saved = True
    try:
        p = pointer_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        save_json(p, {"data_dir": str(target),
                      "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    except Exception:
        saved = False
    return {"ok": True, "data_dir": str(target), "previous": str(old),
            "copied": copied, "pointer_saved": saved,
            "message": ("저장 폴더를 바꿨습니다 — 다음 저장부터 이 폴더에 쌓입니다."
                        if saved else
                        "지금은 바꿨지만 위치 저장에 실패해 다음 실행 때 원래 폴더로 돌아갑니다.")}


def open_folder(path: str | Path) -> tuple[bool, str]:
    """파일 관리자에서 폴더 열기 — 화면의 [폴더 열기] 버튼이 쓴다."""
    import subprocess

    target = Path(path).expanduser()
    if not target.exists():
        return False, f"폴더가 없습니다: {target}"
    try:
        if _IS_MAC:
            subprocess.Popen(["open", str(target)])
        elif _IS_WINDOWS:
            os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(target)])
    except Exception as exc:                                  # noqa: BLE001 — 화면에 사유만
        return False, f"폴더를 열지 못했습니다: {exc}"
    return True, str(target)

CHANNELS = [
    {
        "ch": 1, "badge": "CH1", "title": "SBS NET main",
        "node": "SBS NET 수신 MAIN", "sub": "수신 MAIN · SBS NET → 조정실", "port": "SDI 1",
        "role": "주", "desc": "프로그램의 출발점. 여기서 끊기면 뒤 전 단이 무의미해진다.",
        "watch": ["무신호", "블랙", "프리즈"],
        "audio": {"silence": True, "loudness": False, "clip": False},
        "subtitle_region": None,
    },
    {
        "ch": 2, "badge": "CH2", "title": "Master SW 출력",
        "node": "HD MASTER SWITCHER (MAESTRO HD)", "sub": "PGM W/MONITOR · DSK-2 OUT", "port": "SDI 2",
        "role": "주", "desc": "주 스위처 출력. 예비 계통(EMER OUT)과 대조한다.",
        "watch": ["블랙", "프리즈", "포맷 변경"],
        "audio": {"silence": True, "loudness": False, "clip": False},
        "subtitle_region": None,
    },
    {
        "ch": 3, "badge": "CH3", "title": "EMER OUT",
        "node": "EMG SWITCHER → HD F/S-9", "sub": "예비 계통 · EMG PGM 1:2 · F/S-9 OUT", "port": "SDI 3",
        "role": "예비", "desc": "주 스위처 장애 시 대체 경로. 평소 정상인지 늘 확인한다.",
        "watch": ["무신호", "프리즈", "포맷 변경"],
        "audio": {"silence": True, "loudness": False, "clip": False},
        "subtitle_region": None,
    },
    {
        "ch": 4, "badge": "CH4", "title": "VANC MAIN",
        "node": "VANC Ins 1:2 (CAPTION INSERT)", "sub": "자막 MAIN · VANC Ins 1:2 OUT", "port": "SDI 4",
        "role": "주", "desc": "자막 데이터가 영상에 실리는 주 계통. 빠지면 온에어 사고다.",
        "watch": ["자막 데이터", "프리즈", "무신호"],
        "audio": {"silence": True, "loudness": False, "clip": False},
        "subtitle_region": [0.0, 0.80, 1.0, 0.18],
    },
    {
        "ch": 5, "badge": "CH5", "title": "VANC SUB",
        "node": "VANC Ins 2 (예비)", "sub": "자막 SUB · 예비 인서터 · W/MONITOR", "port": "SDI 5",
        "role": "예비", "desc": "자막 예비 계통. MAIN 장애 시 대체 가능 여부를 판단한다.",
        "watch": ["자막 데이터", "프리즈", "무신호"],
        "audio": {"silence": True, "loudness": False, "clip": False},
        "subtitle_region": [0.55, 0.55, 0.42, 0.35],
    },
    {
        "ch": 6, "badge": "CH6", "title": "라우드니스 main",
        "node": "ACO 2X1 · 라우드니스 측정 MAIN", "sub": "오디오 MAIN · ACO OUT 1 · LUFS 감시", "port": "SDI 6",
        "role": "주", "desc": "주·예비 절체가 끝난 최종 PGM의 오디오 기준.",
        "watch": ["무음", "클리핑", "라우드니스"],
        "audio": {"silence": True, "loudness": True, "clip": True},
        "subtitle_region": None,
    },
    {
        "ch": 7, "badge": "CH7", "title": "라우드니스 SUB",
        "node": "라우드니스 측정 SUB (예비)", "sub": "오디오 SUB · 예비 계통 · LUFS 감시", "port": "SDI 7",
        "role": "예비", "desc": "오디오 예비 계통. MAIN과 같은 시각 기준으로 대조한다.",
        "watch": ["무음", "라우드니스"],
        "audio": {"silence": True, "loudness": True, "clip": False},
        "subtitle_region": None,
    },
    {
        "ch": 8, "badge": "CH8", "title": "MUX OUT",
        "node": "DMUX-1:2 (HDX6801-D)", "sub": "최종 출력 · HD-SDI OUT · 인코더 입력", "port": "SDI 8",
        "role": "출력", "desc": "시청자에게 나가기 직전 최종 출력. 온에어 영향의 기준점.",
        "watch": ["무신호", "프리즈", "블랙"],
        "audio": {"silence": True, "loudness": False, "clip": False},
        "subtitle_region": None,
    },
]

CHANNEL_BY_NO = {c["ch"]: c for c in CHANNELS}

# --- 보조 소스(CH9~CH16) — SDI 8채널은 그대로 두고 유튜브·RTMP·RTSP·HLS·로컬 파일을 덧붙인다.
EXTRA_START = 9
MAX_CHANNELS = 16

# v1.1.17 — 자주 쓰는 인터넷 주소 저장 목록의 기본값.
# 전국 지역민영방송 실시간 온에어(집에서도 사내 채널을 바로 띄워 보려고).
# 화면에서 이름·주소를 고치고 지우고 추가할 수 있고, 고친 내용은 settings.json에 남는다.
DEFAULT_PRESETS = [
    {"id": "ubc-tv", "name": "UBC 울산방송", "tag": "TV",
     "url": "https://stream.ubc.co.kr/hls/ubctvstream/index.m3u8", "builtin": True},
    {"id": "tbc-tv", "name": "대구방송 TBC", "tag": "TV",
     "url": "http://tbcstream.tbc.co.kr:1935/live/tv_500.stream/playlist.m3u8", "builtin": True},
    {"id": "knn-tv", "name": "KNN 부산경남", "tag": "TV",
     "url": "https://vod.knn.co.kr/knntv/tv/playlist.m3u8", "builtin": True},
    {"id": "kbs-news24", "name": "KBS 뉴스 24", "tag": "TV",
     "url": "https://www.youtube.com/watch?v=1bXy_2v4y9w", "builtin": True},
    {"id": "jcn-ulsan", "name": "JCN 울산중앙방송", "tag": "TV",
     "url": "https://jcntv.co.kr/onair.html", "builtin": True},
    {"id": "kbc-tv", "name": "KBC 광주방송", "tag": "TV",
     "url": "https://vod.ikbc.co.kr/KBCTV/tv/playlist.m3u8", "builtin": True},
    {"id": "g1-tv", "name": "G1 강원민방", "tag": "TV",
     "url": "https://media.g1tv.co.kr/live/_definst_/tv.stream/playlist.m3u8", "builtin": True},
    {"id": "ulsanmbc-stdfm", "name": "울산MBC 표준FM", "tag": "라디오",
     "url": "https://5ddfd163bd00d.streamlock.net/STDFM/STDFM/playlist.m3u8", "builtin": True},
    {"id": "ulsanmbc-fm4u", "name": "울산MBC FM4U", "tag": "라디오",
     "url": "https://5ddfd163bd00d.streamlock.net/FM4U/FM4U/playlist.m3u8", "builtin": True},
    {"id": "ubc-greenfm", "name": "UBC GreenFM", "tag": "라디오",
     "url": "http://stream.ubc.co.kr:1935/live/greenfmstream/playlist.m3u8", "builtin": True},
    {"id": "webradio", "name": "웹라디오 포털", "tag": "통합",
     "url": "https://radio.bsod.kr", "builtin": True},
]


def _preset_id(url: str) -> str:
    """주소 → 짧은 고유 id(같은 주소는 늘 같은 id)."""
    return hashlib.sha1(str(url).strip().encode("utf-8")).hexdigest()[:10]



def extra_channel_template(ch: int, title: str, kind: str, source: str,
                           node: str = "", sub: str = "", desc: str = "") -> dict:
    """보조 소스 한 채널의 기본 모양 — 기본 8채널과 같은 키를 갖춰 나머지 코드가 그대로 쓴다."""
    kind_label = {"url": "스트림 URL", "file": "로컬 파일"}.get(kind, "보조")
    name = Path(source).name if source and kind == "file" else ""
    return {
        "ch": ch, "badge": f"CH{ch}", "title": title,
        "node": node or (name or f"보조 입력 {ch}"),
        "sub": sub or f"보조 소스 · {kind_label}",
        "port": "", "role": "보조",
        "desc": desc or "주 계통 밖에서 따로 확인하려고 붙인 소스입니다.",
        "watch": ["무신호", "프리즈"],
        "audio": {"silence": False, "loudness": False, "clip": False},
        "subtitle_region": None,
        "extra": True,
    }


# ---------------------------------------------------------------- 장애 기준(v1.1.2)
# 화면 ‘장애 기준’ 표가 이 순서와 이름을 그대로 쓴다. 항목별로 사용 여부·지속 시간(초)·
# 등급(1·2·경고)·알림 여부·세부 임계값을 사용자가 직접 정한다.
ISSUE_ORDER = ["nosignal", "black", "freeze", "artifact", "silence",
               "subtitle", "clip", "loudness", "format", "logo"]

ISSUE_LABELS = {
    "nosignal": "무신호", "black": "블랙", "freeze": "프리즈",
    "artifact": "화면깨짐", "silence": "무음", "subtitle": "자막 정지",
    "clip": "클리핑", "loudness": "라우드니스 이탈", "format": "포맷 변경",
    "logo": "로고 없음",
}
ISSUE_HELP = {
    "nosignal": "프레임이 들어오지 않는 상태",
    "black": "화면 전체가 검정에 가까움",
    "freeze": "화면이 거의 변하지 않음(정지)",
    "artifact": "블록 노이즈·깨진 화면",
    "silence": "오디오 레벨이 기준 아래",
    "subtitle": "자막 영역이 오래 멈춤",
    "clip": "소리가 찢어질 만큼 과입력(횟수 기준)",
    "loudness": "LUFS가 목표에서 허용 편차를 넘음",
    "format": "해상도·프레임레이트가 바뀜",
    # v1.1.6 — 로고는 프로그램 시간에만 나온다. 광고 시간 오알람을 막으려면
    # 로고 탭에서 검사 시간대(편성표 기준)나 프로그램 모드를 정한다. 시간대 밖에는
    # 검사를 끄거나 경고만 띄운다.
    "logo": "프로그램 시간에 로고가 안 보임(광고 시간에는 검사 안 함)",
}
# ---------------------------------------------------------------- 감시 화질·부하 모드(v1.1.3)
# 일반 PC에서 8채널에 1080p 로컬 소스를 넣으면 디코딩·JPEG 전송이 버티지 못해 화면이 끊긴다.
# 그래서 '감시 화면(프리뷰)'의 최대 높이와 초당 프레임을 모드로 정한다. 원본 규격(포맷 변경
# 감지 기준)과 분석은 건드리지 않으므로, 480p로 줄여 보여도 입력 포맷이 바뀐 것으로 보지 않는다.
PREVIEW_PROFILES = {
    "low": {
        "key": "low", "label": "저부하 · 권장", "short": "480p",
        "height": 480, "width": 854, "fps": 15, "quality": 65,
        "desc": "480p · 15fps — 일반 PC, 8채널 상시 감시에 권장",
    },
    "medium": {
        "key": "medium", "label": "보통", "short": "720p",
        "height": 720, "width": 1280, "fps": 20, "quality": 72,
        "desc": "720p · 20fps — 화질과 부하의 균형",
    },
    "high": {
        "key": "high", "label": "고화질 원본", "short": "1080p",
        "height": 1080, "width": 1920, "fps": 30, "quality": 78,
        "desc": "1080p · 30fps — 고성능 PC, 정밀 확인용",
    },
}
PREVIEW_PROFILE_ORDER = ["low", "medium", "high"]
PREVIEW_PROFILE_DEFAULT = "low"


# 세부 임계값 입력칸 — 화면이 이 정의로 그대로 그린다.
ISSUE_FIELDS = {
    "black": [{"k": "luma", "label": "밝기 기준", "unit": "0~255", "min": 0, "max": 120, "step": 1}],
    "freeze": [{"k": "pct", "label": "화면 변화", "unit": "% 미만", "min": 0, "max": 20, "step": 0.1}],
    "artifact": [{"k": "ratio", "label": "블록 경계", "unit": "배", "min": 1.05, "max": 30.0, "step": 0.1},
                 {"k": "spike", "label": "평소 대비", "unit": "배", "min": 1.0, "max": 5.0, "step": 0.1}],
    "silence": [{"k": "dbfs", "label": "무음 기준", "unit": "dBFS", "min": -90, "max": -10, "step": 1}],
    "clip": [{"k": "dbfs", "label": "클립 기준", "unit": "dBFS", "min": -6, "max": 0, "step": 0.1},
             {"k": "events", "label": "60초 내", "unit": "회", "min": 1, "max": 20, "step": 1}],
    "loudness": [{"k": "target", "label": "목표", "unit": "LUFS", "min": -40, "max": -10, "step": 0.5},
                 {"k": "tol", "label": "허용 편차", "unit": "±LU", "min": 0.5, "max": 10, "step": 0.5}],
}
# 지속 시간(초) 입력이 의미 없는 항목 — 화면은 ‘—’로 두고 설명을 붙인다.
ISSUE_NO_SEC = ("clip",)

ISSUE_DEFAULTS = {
    "nosignal": {"enabled": True, "grade": 1, "sec": 1.0, "alarm": True},
    "black": {"enabled": True, "grade": 1, "sec": 3.0, "alarm": True, "luma": 16.0},
    "freeze": {"enabled": True, "grade": 1, "sec": 2.0, "alarm": True, "pct": 0.5},
    "artifact": {"enabled": True, "grade": 2, "sec": 1.5, "alarm": True,
                 "ratio": 4.0, "spike": 1.8},
    "silence": {"enabled": True, "grade": 2, "sec": 2.0, "alarm": True, "dbfs": -50.0},
    "subtitle": {"enabled": True, "grade": 2, "sec": 60.0, "alarm": True},
    "clip": {"enabled": True, "grade": 0, "sec": 0.0, "alarm": True,
             "dbfs": -0.5, "events": 3},
    "loudness": {"enabled": True, "grade": 0, "sec": 10.0, "alarm": True,
                 "target": -24.0, "tol": 2.0},
    "format": {"enabled": True, "grade": 1, "sec": 0.5, "alarm": True},
    # v1.1.6 — 로고 없음: 기본 2등급. 1등급으로 올리는 건 장애 기준 표에서 고른다.
    # 채널별 로고 검출 자체는 기본 꺼짐(logo 설정 enabled=False)이라, 켜기 전에는
    # 이 항목이 있어도 판정하지 않는다.
    "logo": {"enabled": True, "grade": 2, "sec": 10.0, "alarm": True},
}

# 제외(예외) 규칙 — 그레이 화면 + 지속 톤은 정상 테스트 패턴으로 본다.
EXCLUSION_DEFAULTS = {
    "ignore_gray_tone": True,
    "gray_luma_min": 40.0, "gray_luma_max": 215.0,
    "gray_std": 8.0, "gray_saturation": 14.0,
    "tone_dbfs_min": -30.0, "tone_dbfs_max": -4.0,
    "tone_flat_db": 1.5, "tone_lr_db": 3.0, "tone_purity": 0.7,
    "tone_freq_min": 100.0, "tone_freq_max": 12000.0,
}
EXCLUSION_FIELDS = [
    {"k": "gray_luma_min", "label": "그레이 밝기 하한", "unit": "0~255", "min": 0, "max": 255, "step": 1},
    {"k": "gray_luma_max", "label": "그레이 밝기 상한", "unit": "0~255", "min": 0, "max": 255, "step": 1},
    {"k": "gray_std", "label": "밝기 편차 한계", "unit": "표준편차", "min": 1, "max": 40, "step": 0.5},
    {"k": "gray_saturation", "label": "채도 한계", "unit": "0~255", "min": 0, "max": 80, "step": 1},
    {"k": "tone_dbfs_min", "label": "톤 레벨 하한", "unit": "dBFS", "min": -60, "max": 0, "step": 1},
    {"k": "tone_dbfs_max", "label": "톤 레벨 상한", "unit": "dBFS", "min": -60, "max": 0, "step": 1},
    {"k": "tone_flat_db", "label": "톤 레벨 변동", "unit": "dB 이내", "min": 0.2, "max": 12, "step": 0.1},
    {"k": "tone_lr_db", "label": "좌우 차이", "unit": "dB 이내", "min": 0.5, "max": 20, "step": 0.5},
]

# v1.1.6 — 텔레그램 알림 봇 주소. QR 코드는 이 주소를 찍으면 봇으로 들어간다.
# 봇 초대 링크(t.me/...)만 쓴다 — 드라이브에 있던 텔레그램 로그인용 QR은 쓰지 않는다.
TELEGRAM_BOT_URL_DEFAULT = "https://t.me/UBC_master_bot"

DEFAULT_SETTINGS = {
    "telegram": {
        "enabled": True,
        "bot_token": "",
        "chat_id": "",
        "bot_username": "",     # [🔍 토큰으로 자동 연결]이 getMe로 확인해 저장
        "bot_name": "",
        "bot_url": TELEGRAM_BOT_URL_DEFAULT,   # 알림 봇 주소 — QR 코드용, 설정에서 변경
        "min_grade": 2,          # 1: 1등급만, 2: 1·2등급, 3: 경고까지
        "send_photo": True,
        "send_video": True,
        "api_base": "https://api.telegram.org",
        "mock": False,
    },
    # web.internal_url — 사내 접속 주소 직접 입력. 비워 두면 설치 후 실행 중인 PC의
    # 사내 IP로 자동 생성한다(고정 주소를 하드코딩하지 않는다 — 아직 정해지지 않음).
    "web": {"host": "0.0.0.0", "port": 8080, "allow_remote_control": False,
            "internal_url": ""},
    # alarm_on: 알람 켜기/끄기(v1.1.14) — 끄면 텔레그램·팝업만 멈추고
    # 장애 판정·클립 저장은 그대로 계속된다. settings.json에 저장돼 유지된다.
    "alerts": {"clip_pre": 10.0, "clip_post": 10.0, "dedupe_seconds": 300,
               "video_fps": 7, "jpeg_quality": 70, "alarm_on": True},
    # v1.1.3 — 감시 화면 화질·부하 모드(low · medium · high). 기본은 저부하(480p/15fps).
    "preview": {"profile": PREVIEW_PROFILE_DEFAULT},
    # v1.1.5 — 화면 표시 설정. 레이아웃·PGM 채널·메뉴 위치·알람창 위치.
    # 설정 화면에서 바꾸면 settings.json에 저장돼 다음 실행에도 유지된다.
    "display": {"dual_monitor": False, "layout": "even-2x4",
                "pgm_channel": 1, "pvw_channel": 2,
                "menu": "top", "alarm_position": "right"},
    # v1.1.6 — 프로그램 모드(로고 검사): 운영자가 지금 프로그램 중이라고 표시하면
    # 검사 시간대 방식이 "program"인 채널의 로고 검사가 동작한다. 광고·쉬는 시간에는 끈다.
    "logo": {"program_mode": False},
    # v1.1.6 — EPG(편성표) 연동. 우선순위: 플레이아웃(연결 시) > UBC 홈페이지 >
    # XMLTV 파일 > 없음(채널별 시간대 수동 설정으로 폴백). mapping은 우리 채널 번호 →
    # EPG 채널 ID(비우면 UBC TV "ubc-tv"로 본다).
    "epg": {"enabled": True, "ubc_url": UBC_SCHEDULE_URL_DEFAULT, "xmltv_path": "",
            "playout_path": "", "playout_url": "",
            "refresh_minutes": EPG_REFRESH_MINUTES_DEFAULT, "mapping": {}},
    "rules": {
        "black_luma": 16.0, "black_sec": 3.0,
        "freeze_pct": 0.5, "freeze_sec": 2.0,
        "nosignal_sec": 1.0,
        "silence_dbfs": -50.0, "silence_sec": 2.0,
        "clip_dbfs": -0.5, "clip_runs": 5, "clip_events": 3, "clip_window": 60.0,
        "loud_target": -24.0, "loud_tol": 2.0, "loud_sec": 10.0,
        "subtitle_sec": 60.0,
    },
    # v1.1.2 — 항목별 장애 기준·등급/알림과 제외 규칙 (사용자가 화면에서 고친다)
    "issues": copy.deepcopy(ISSUE_DEFAULTS),
    "exclusions": dict(EXCLUSION_DEFAULTS),
    "channel_rules": {},         # { "5": {"exclude": ["silence"], "alarm_mute": true} }
    # v1.1.17 — 자주 쓰는 인터넷 주소 저장 목록(프리셋). 설정 파일에 남는다.
    # None = 아직 한 번도 저장한 적 없음 → 기본 목록(DEFAULT_PRESETS)을 보여 준다.
    # [] = 사용자가 전부 지움 → 빈 목록 그대로(기본값은 [복원]으로 되살린다).
    "presets": None,
    "retention_days": 30,
    "view": "multiview",        # multiview | diagram
    "decklink": {"ffmpeg_path": "", "width": 640, "height": 360, "fps": 15,
                 "default_format": "Hi59"},
    "require_login": False,
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _clean_http_url(value, label: str, default: str = "", allow_empty: bool = False) -> str:
    """http(s) 주소 정리 — 끝 슬래시는 뺀다. 잘못된 값은 ValueError.

    allow_empty면 빈 값(자동 생성)을 그대로 두고, 아니면 빈 값일 때 기본값을 쓴다.
    """
    text = str(value or "").strip()
    if not text:
        if allow_empty:
            return ""
        return default
    scheme = ("https://" if text.startswith("https://")
              else "http://" if text.startswith("http://") else "")
    if not scheme or " " in text or len(text) <= len(scheme):
        raise ValueError(f"{label}는 http:// 또는 https://로 시작하는 주소여야 합니다")
    if len(text) > 200:
        raise ValueError(f"{label}가 너무 깁니다(200자 이하)")
    return text.rstrip("/")


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return copy.deepcopy(default)


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


SETTINGS_PATH = STORAGE.runtime / "settings.json"
CHANNELS_PATH = STORAGE.runtime / "channels.json"


class Config:
    """설정 + 채널 소스·제목. 스레드에서 읽고 API에서 쓴다."""

    def __init__(self) -> None:
        self.settings_file = STORAGE.runtime / "settings.json"
        self.channels_file = STORAGE.runtime / "channels.json"
        self.settings = self._load_settings()
        self._sync_rules()
        self.sources = self._default_sources()
        self.meta = {c["ch"]: {"title": c["title"], "sub": c["sub"], "desc": c["desc"]}
                     for c in CHANNELS}
        self.inputs = {c["ch"]: {"kind": "sample", "mode": "file", "device": "",
                                  "format_code": "", "origin": "", "port_no": c["ch"]}
                       for c in CHANNELS}
        # 보조 소스(CH9~) — 기본 8채널 정의는 그대로 두고 여기에만 더한다.
        self.extras: dict[int, dict] = {}
        saved = load_json(self.channels_file, {})
        # 이전 형식({ "1": "/path" })도 받아 준다.
        src = saved.get("sources") if isinstance(saved.get("sources"), dict) else saved
        for k, v in (src or {}).items():
            if str(k).isdigit() and 1 <= int(k) <= 8 and isinstance(v, str):
                self.sources[int(k)] = v
        for k, v in (saved.get("meta") or {}).items():
            if str(k).isdigit() and 1 <= int(k) <= 8 and isinstance(v, dict):
                self.meta[int(k)].update({kk: vv for kk, vv in v.items()
                                          if kk in ("title", "sub", "desc")})
        for k, v in (saved.get("inputs") or {}).items():
            if str(k).isdigit() and 1 <= int(k) <= 8 and isinstance(v, dict):
                self.inputs[int(k)].update({kk: vv for kk, vv in v.items()
                                            if kk in ("kind", "mode", "device", "format_code",
                                                      "origin", "port_no")})
        # 예전 파일(v1.0.2 이하)에는 kind가 없다 — 저장된 모드·소스로 되살린다.
        for ch in range(1, 9):
            inp = self.inputs[ch]
            if not inp.get("kind"):
                inp["kind"] = self._derive_kind(ch, inp.get("mode", "file"),
                                                inp.get("origin", ""), self.sources.get(ch, ""))
            if inp.get("kind") not in INPUT_KINDS:
                inp["kind"] = "sample"
            try:
                inp["port_no"] = int(inp.get("port_no") if inp.get("port_no") is not None else ch)
            except (TypeError, ValueError):
                inp["port_no"] = ch
            if not (1 <= inp["port_no"] <= BOARD_PORTS):
                inp["port_no"] = ch
        self._load_extras(saved.get("extra") or [])
        # v1.1.6 — 채널별 로고 검출 설정(channels.json "logo"). 없으면 기본값(꺼짐).
        self.logo_cfg: dict[int, dict] = {}
        for k, v in (saved.get("logo") or {}).items():
            if str(k).isdigit() and 1 <= int(k) <= MAX_CHANNELS and isinstance(v, dict):
                try:
                    self.logo_cfg[int(k)] = normalize_logo_config(v)
                except ValueError:
                    self.logo_cfg[int(k)] = normalize_logo_config(None)
        # v1.1.6 — EPG(편성표) 관리자. 설정 getter를 넘겨 시험에서 갈아 끼우기 쉽게 한다.
        self.epg = EpgManager(lambda: self.epg_settings(),
                              lambda: (self.settings.get("epg") or {}).get("mapping") or {})

    # --- 보조 소스 ---
    def _load_extras(self, items) -> None:
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            try:
                ch = int(item.get("ch"))
            except (TypeError, ValueError):
                continue
            if not (EXTRA_START <= ch <= MAX_CHANNELS) or ch in self.extras:
                continue
            kind = item.get("kind") if item.get("kind") in ("url", "file") else "url"
            source = str(item.get("source") or "")
            title = str(item.get("title") or "").strip()[:40] or f"보조 소스 {ch}"
            base = extra_channel_template(
                ch, title, kind, source,
                node=str(item.get("node") or ""), sub=str(item.get("sub") or ""),
                desc=str(item.get("desc") or ""))
            self.extras[ch] = base
            self.meta[ch] = {"title": base["title"], "sub": base["sub"], "desc": base["desc"]}
            self.sources[ch] = source
            self.inputs[ch] = {"kind": kind, "mode": "file", "device": "",
                               "format_code": "", "origin": str(item.get("origin") or ""),
                               "port_no": 0}

    def has_channel(self, ch) -> bool:
        try:
            n = int(ch)
        except (TypeError, ValueError):
            return False
        return n in CHANNEL_BY_NO or n in self.extras

    def is_extra(self, ch) -> bool:
        try:
            return int(ch) in self.extras
        except (TypeError, ValueError):
            return False

    def all_channel_nos(self) -> list[int]:
        return list(range(1, len(CHANNELS) + 1)) + sorted(self.extras)

    def add_extra(self, kind: str, title: str = "", source: str = "", origin: str = "") -> dict:
        """보조 소스 추가 — 첫 빈 번호(CH9~CH16)에 붙이고 channels.json에 저장한다."""
        kind = str(kind or "url").strip()
        if kind not in ("url", "file"):
            raise ValueError("보조 소스는 유튜브·스트림 URL 또는 로컬 파일만 붙일 수 있습니다")
        raw = str(source or "").strip()
        if not raw:
            raise ValueError("주소나 파일 경로가 비었습니다")
        if kind == "url":
            if not is_remote(raw):
                raise ValueError("http·https·rtsp·rtmp·udp·srt 주소가 아닙니다")
            new_source = raw
        else:
            p = Path(raw).expanduser()
            if is_remote(str(p)):
                raise ValueError("URL은 '유튜브·스트림 URL' 종류로 넣으세요")
            if not p.exists():
                raise ValueError(f"파일이 없습니다: {raw}")
            new_source = str(p)
        free = next((n for n in range(EXTRA_START, MAX_CHANNELS + 1)
                     if n not in self.extras), None)
        if free is None:
            raise ValueError(f"보조 소스는 CH{MAX_CHANNELS}까지 붙일 수 있습니다")
        name = (str(title or "").strip()[:40] or f"보조 소스 {free}")
        base = extra_channel_template(free, name, kind, new_source)
        self.extras[free] = base
        self.meta[free] = {"title": base["title"], "sub": base["sub"], "desc": base["desc"]}
        self.sources[free] = new_source
        self.inputs[free] = {"kind": kind, "mode": "file", "device": "",
                             "format_code": "", "origin": str(origin or ""), "port_no": 0}
        try:
            self._save_channels()
        except Exception:
            for d in (self.extras, self.meta, self.sources, self.inputs):
                d.pop(free, None)
            raise
        return self.channel(free)

    def remove_extra(self, ch: int) -> int:
        n = int(ch)
        if n not in self.extras:
            raise ValueError("기본 8채널은 지울 수 없습니다(보조 소스만 삭제)")
        for d in (self.extras, self.meta, self.sources, self.inputs):
            d.pop(n, None)
        self._save_channels()
        return n

    def on_storage_changed(self) -> None:
        """저장 폴더가 바뀐 뒤 — 새 폴더에 지금 설정을 그대로 쓴다."""
        self.settings_file = STORAGE.runtime / "settings.json"
        self.channels_file = STORAGE.runtime / "channels.json"
        save_json(self.settings_file, self.settings)
        self._save_channels()

    @staticmethod
    def _default_sources() -> dict:
        out = {}
        for c in CHANNELS:
            out[c["ch"]] = Config.default_source(c["ch"])
        return out

    @staticmethod
    def default_source(ch: int) -> str:
        """기본 테스트 영상(samples/chN.mp4). 없으면 빈 문자열."""
        p = SAMPLES_DIR / f"ch{ch}.mp4"
        return str(p) if p.exists() else ""

    @staticmethod
    def _derive_kind(ch: int, mode: str, origin: str, source: str) -> str:
        if mode == "decklink":
            return "decklink"
        if origin or is_remote(source or ""):
            return "url"
        if source and source == Config.default_source(ch):
            return "sample"
        return "file"

    # --- settings ---
    def update_settings(self, patch: dict) -> dict:
        self.settings = _deep_merge(self.settings, patch)
        save_json(self.settings_file, self.settings)
        return self.settings

    def set_telegram(self, patch: dict) -> dict:
        if isinstance(patch, dict) and "bot_url" in patch:
            patch = dict(patch)
            patch["bot_url"] = _clean_http_url(patch.get("bot_url"),
                                              "텔레그램 봇 주소",
                                              default=TELEGRAM_BOT_URL_DEFAULT)
        self.settings["telegram"] = _deep_merge(self.settings["telegram"], patch)
        save_json(self.settings_file, self.settings)
        return self.settings["telegram"]

    def telegram_bot_url(self) -> str:
        """지금 알림 봇 주소 — 옛 설정 파일에는 없으면 기본 봇 주소를 쓴다."""
        url = str((self.settings.get("telegram") or {}).get("bot_url") or "").strip()
        return url or TELEGRAM_BOT_URL_DEFAULT

    # --- 사내 접속 주소(v1.1.6) ---
    def web_settings(self) -> dict:
        """지금 웹 설정 — 옛 설정 파일에는 internal_url이 없으면 자동(빈 값)이다."""
        cur = self.settings.get("web") or {}
        out = copy.deepcopy(DEFAULT_SETTINGS["web"])
        if isinstance(cur, dict):
            out.update({k: v for k, v in cur.items() if k in out})
        return out

    def set_web_settings(self, patch: dict) -> dict:
        """사내 접속 주소 저장 — 잘못된 값은 받지 않는다(400).

        internal_url이 비어 있으면 설치 후 실행 중인 PC의 사내 IP로 자동 생성한다.
        직접 넣을 때는 http:// 또는 https://로 시작하는 주소여야 한다.
        """
        if not isinstance(patch, dict):
            raise ValueError("web은 {\"internal_url\": ...} 형식입니다")
        cur = self.web_settings()
        for key, val in patch.items():
            if key == "internal_url":
                cur["internal_url"] = _clean_http_url(val, "사내 접속 주소",
                                                     allow_empty=True)
            elif key == "port":
                try:
                    port = int(val)
                except (TypeError, ValueError):
                    raise ValueError("웹 포트는 1~65535 사이 숫자여야 합니다")
                if not 1 <= port <= 65535:
                    raise ValueError("웹 포트는 1~65535 사이여야 합니다")
                cur["port"] = port
            elif key == "allow_remote_control":
                cur["allow_remote_control"] = bool(val)
            elif key == "host":
                cur["host"] = str(val or "0.0.0.0").strip() or "0.0.0.0"
            else:
                raise ValueError(f"알 수 없는 웹 설정: {key!r}")
        self.settings["web"] = cur
        save_json(self.settings_file, self.settings)
        return copy.deepcopy(cur)

    # --- 감시 화면 화질·부하 모드(v1.1.3) ---
    def preview_profile(self) -> str:
        """지금 고른 감시 화질·부하 모드 키(low·medium·high)."""
        key = str((self.settings.get("preview") or {}).get("profile") or "").strip().lower()
        return key if key in PREVIEW_PROFILES else PREVIEW_PROFILE_DEFAULT

    def preview_profile_spec(self, key: str | None = None) -> dict:
        """모드 한 벌(최대 높이·목표 fps·JPEG 품질·설명) — 워커가 그대로 읽는다."""
        k = (key or self.preview_profile() or "").strip().lower()
        return copy.deepcopy(PREVIEW_PROFILES.get(k) or PREVIEW_PROFILES[PREVIEW_PROFILE_DEFAULT])

    def set_preview_profile(self, key: str) -> dict:
        """모드 저장 — 모르는 값은 받지 않는다(400). 저장 파일에 바로 쓴다."""
        k = str(key or "").strip().lower()
        if k not in PREVIEW_PROFILES:
            raise ValueError(f"알 수 없는 화질 모드: {key!r} (low·medium·high)")
        self.settings.setdefault("preview", {})["profile"] = k
        save_json(self.settings_file, self.settings)
        return self.preview_profile_spec(k)

    @staticmethod
    def preview_meta() -> list[dict]:
        """설정 화면이 그릴 모드 목록 — 순서·이름·스펙·용도 한 줄."""
        return [copy.deepcopy(PREVIEW_PROFILES[k]) for k in PREVIEW_PROFILE_ORDER]

    # --- 화면 표시 설정(v1.1.5: 레이아웃 템플릿·듀얼 모니터·메뉴/알람 위치) ---
    def display_settings(self) -> dict:
        """지금 화면 표시 설정 — 저장값이 없으면 기본값(옛 settings.json도 자동)."""
        cur = self.settings.get("display") or {}
        base = copy.deepcopy(DEFAULT_SETTINGS["display"])
        out = _deep_merge(base, cur if isinstance(cur, dict) else {})
        # 옛 키·흔한 표기(even-4x2, 4x4 …)는 지금 키로 옮겨 준다 — 저장값을 잃지 않게.
        out["layout"] = _layouts.normalize_key(out.get("layout"))
        if out.get("menu") not in DISPLAY_MENU_SIDES:
            out["menu"] = "top"
        if out.get("alarm_position") not in DISPLAY_ALARM_POSITIONS:
            out["alarm_position"] = "right"
        for key in ("pgm_channel", "pvw_channel"):
            try:
                v = int(out.get(key))
            except (TypeError, ValueError):
                v = 1 if key == "pgm_channel" else 2
            out[key] = max(1, min(MAX_CHANNELS, v))
        out["dual_monitor"] = bool(out.get("dual_monitor"))
        return out

    def set_display_settings(self, patch: dict) -> dict:
        """화면 표시 설정 저장 — 모르는 값은 받지 않는다(400). 저장 파일에 바로 쓴다."""
        if not isinstance(patch, dict):
            raise ValueError("display는 {\"layout\": ...} 형식입니다")
        cur = self.display_settings()
        for key, val in patch.items():
            if key == "layout":
                v = str(val or "").strip()
                if not _layouts.is_valid_key(v) and v not in _layouts.LAYOUT_ALIASES:
                    raise ValueError(f"알 수 없는 레이아웃: {val!r} ({'·'.join(LAYOUT_ORDER)})")
                cur["layout"] = _layouts.normalize_key(v)
            elif key == "menu":
                v = str(val or "").strip()
                if v not in DISPLAY_MENU_SIDES:
                    raise ValueError(f"알 수 없는 메뉴 위치: {val!r} (top·right)")
                cur["menu"] = v
            elif key == "alarm_position":
                v = str(val or "").strip()
                if v not in DISPLAY_ALARM_POSITIONS:
                    raise ValueError(f"알 수 없는 알람창 위치: {val!r} (right·left·top·bottom)")
                cur["alarm_position"] = v
            elif key in ("pgm_channel", "pvw_channel"):
                try:
                    v = int(val)
                except (TypeError, ValueError):
                    raise ValueError(f"{key}는 1~{MAX_CHANNELS} 채널 번호입니다") from None
                if not 1 <= v <= MAX_CHANNELS:
                    raise ValueError(f"{key}는 1~{MAX_CHANNELS} 채널 번호입니다")
                cur[key] = v
            elif key == "dual_monitor":
                cur["dual_monitor"] = bool(val)
            else:
                raise ValueError(f"알 수 없는 표시 설정: {key!r}")
        self.settings["display"] = cur
        save_json(self.settings_file, self.settings)
        return copy.deepcopy(cur)

    @staticmethod
    def layout_meta() -> list[dict]:
        """설정 화면·상단 선택이 그릴 레이아웃 템플릿 목록(격자·타일 사각형 포함)."""
        return _layouts.meta()

    # --- channels ---
    def channel(self, ch: int) -> dict:
        if ch in CHANNEL_BY_NO:
            base = copy.deepcopy(CHANNEL_BY_NO[ch])
        elif ch in self.extras:
            base = copy.deepcopy(self.extras[ch])
        else:
            raise ValueError("없는 채널입니다")
        base.update(self.meta.get(ch, {}))
        base["source"] = self.sources.get(ch, "")
        inp = self._current_input(ch)
        base["kind"] = inp["kind"]
        base["mode"] = inp["mode"]
        base["device"] = inp["device"]
        base["origin"] = inp["origin"]
        base["port_no"] = inp["port_no"]
        base["format_code"] = (inp.get("format_code")
                               or self.settings["decklink"].get("default_format", "Hi59"))
        base["logo"] = self.logo_config(ch)
        return base

    def _current_input(self, ch: int) -> dict:
        cur = self.inputs.get(ch) or {}
        try:
            port_no = int(cur.get("port_no") if cur.get("port_no") is not None else 0)
        except (TypeError, ValueError):
            port_no = 0
        return {"kind": cur.get("kind") or "sample",
                "mode": cur.get("mode", "file"),
                "device": cur.get("device", "") or "",
                "format_code": cur.get("format_code", "") or "",
                "origin": cur.get("origin", "") or "",
                "port_no": port_no}

    def channels(self) -> list[dict]:
        return [self.channel(ch) for ch in self.all_channel_nos()]

    def set_meta(self, ch: int, patch: dict) -> dict:
        if not self.has_channel(ch):
            raise ValueError("없는 채널입니다")
        cur = self.meta.setdefault(ch, {})
        defaults = CHANNEL_BY_NO.get(ch) or self.extras.get(ch) or {}
        for k in ("title", "sub", "desc"):
            if k in patch and isinstance(patch[k], str):
                cur[k] = patch[k].strip()[:60] or defaults.get(k, "")
        self._save_channels()
        return self.channel(ch)

    def reset_meta(self, ch: int) -> dict:
        if ch in self.extras:
            d = extra_channel_template(ch, f"보조 소스 {ch}", self.inputs.get(ch, {}).get("kind", "url"),
                                       self.sources.get(ch, ""))
        elif ch in CHANNEL_BY_NO:
            d = CHANNEL_BY_NO[ch]
        else:
            raise ValueError("없는 채널입니다")
        self.meta[ch] = {"title": d["title"], "sub": d["sub"], "desc": d["desc"]}
        self._save_channels()
        return self.channel(ch)

    def set_source(self, ch: int, path: str, origin: str = "") -> dict:
        """소스만 바꿈 — 입력 종류(로컬 파일·URL·테스트 영상)도 함께 맞춘다."""
        if not self.has_channel(ch):
            raise ValueError("없는 채널입니다")
        value = (path or "").strip()
        if not value:
            raise ValueError("경로나 URL이 비었습니다")
        cur = self._current_input(ch)
        kind = self._derive_kind(ch, "file", origin, value)
        new = {**cur, "kind": kind, "mode": "file", "origin": origin or ""}
        self._commit(inputs={ch: new}, sources={ch: value})
        return self.channel(ch)

    def _check_port(self, port_no) -> int:
        try:
            n = int(port_no)
        except (TypeError, ValueError):
            raise ValueError("보드 포트는 1~8 사이 숫자여야 합니다")
        if not (1 <= n <= BOARD_PORTS):
            raise ValueError("보드 포트는 1~8 사이 숫자여야 합니다")
        return n

    def _build_input(self, ch: int, kind: str, device: str, format_code: str,
                     source, origin: str, port_no) -> tuple[dict, str | None]:
        """검증만 하고 (새 입력 설정, 새 소스)를 돌려준다 — 이 함수는 상태를 바꾸지 않는다."""
        cur = self._current_input(ch)
        if kind not in INPUT_KINDS:
            raise ValueError("입력 종류는 테스트 영상·로컬 파일·유튜브·스트림 URL·SDI 보드 중 하나입니다")
        new_source: str | None = None
        if kind == "decklink":
            dev = (device if device is not None else cur["device"]).strip()
            if not dev:
                raise ValueError("DeckLink 장치를 선택하세요(장치명 직접 입력 가능)")
            new = {**cur, "kind": "decklink", "mode": "decklink", "device": dev,
                   "format_code": format_code or cur["format_code"], "origin": ""}
        elif kind == "sample":
            new_source = self.default_source(ch)
            if not new_source:
                raise ValueError(f"기본 테스트 영상이 없습니다(samples/ch{ch}.mp4)")
            new = {**cur, "kind": "sample", "mode": "file", "origin": ""}
        elif kind == "file":
            raw = str(source or "").strip()
            if not raw:
                raise ValueError("파일 경로가 비었습니다")
            p = Path(raw).expanduser()
            if is_remote(str(p)):
                raise ValueError("URL은 '유튜브·스트림 URL' 종류로 넣으세요")
            if not p.exists():
                raise ValueError(f"파일이 없습니다: {raw}")
            new_source = str(p)
            new = {**cur, "kind": "file", "mode": "file", "origin": ""}
        else:                       # url
            raw = str(source or "").strip()
            if not raw:
                raise ValueError("URL이 비었습니다")
            if not is_remote(raw):
                raise ValueError("http·https·rtsp·rtmp·udp·srt 주소가 아닙니다")
            new_source = raw
            new = {**cur, "kind": "url", "mode": "file", "origin": origin or ""}
        if port_no is not None:
            new["port_no"] = self._check_port(port_no)
        return new, new_source

    def set_input(self, ch: int, mode: str = "file", device: str = "", format_code: str = "",
                  *, kind: str = "", source=None, origin: str = "", port_no=None) -> dict:
        """채널 입력 설정 변경 — 검증·저장이 모두 끝나야 값이 바뀐다(원자적).

        kind를 주면 새 방식(테스트 영상/로컬 파일/URL/SDI 보드)이고, mode만 주면
        v1.0.2까지의 호출 방식을 그대로 받아 준다.
        """
        if not self.has_channel(ch):
            raise ValueError("없는 채널입니다")
        if self.is_extra(ch) and kind not in ("", "file", "url"):
            raise ValueError("보조 소스는 로컬 파일 또는 URL만 쓸 수 있습니다")
        if not kind:
            if mode not in ("file", "decklink"):
                raise ValueError("mode는 file 또는 decklink")
            cur = self._current_input(ch)
            if mode == "decklink":
                new = {**cur, "mode": "decklink", "kind": "decklink", "origin": ""}
                if device:
                    new["device"] = device.strip()
                if format_code:
                    new["format_code"] = format_code
                if port_no is not None:
                    new["port_no"] = self._check_port(port_no)
                new_source = None
            else:
                # 레거시: 모드만 파일로 되돌린다(소스는 그대로 둔다).
                kind = cur["kind"] if cur["kind"] in ("sample", "file") else "file"
                new = {**cur, "mode": "file", "kind": kind}
                if port_no is not None:
                    new["port_no"] = self._check_port(port_no)
                new_source = None
        else:
            new, new_source = self._build_input(ch, kind, device, format_code,
                                                source, origin, port_no)
        self._commit(inputs={ch: new}, sources=({ch: new_source} if new_source else None))
        return self.channel(ch)

    def set_port(self, ch: int, port_no) -> dict:
        if not self.has_channel(ch):
            raise ValueError("없는 채널입니다")
        if self.is_extra(ch):
            raise ValueError("보조 소스에는 SDI 보드 포트를 배정하지 않습니다")
        cur = self._current_input(ch)
        self._commit(inputs={ch: {**cur, "port_no": self._check_port(port_no)}})
        return self.channel(ch)

    def port_warnings(self) -> list[dict]:
        """같은 보드 포트를 두 채널에 배정한 경우의 경고 목록."""
        by_port: dict[int, list[int]] = {}
        for ch in range(1, 9):
            by_port.setdefault(self._current_input(ch)["port_no"], []).append(ch)
        return [{"port": port, "channels": chs}
                for port, chs in sorted(by_port.items()) if len(chs) > 1]

    def port_warnings_text(self) -> str:
        return " · ".join(f"경고: SDI 보드 포트 {w['port']}에 "
                          f"CH{', CH'.join(str(c) for c in w['channels'])}이 함께 배정됨"
                          for w in self.port_warnings())

    def map_folder(self, folder: str) -> dict:
        p = Path(folder).expanduser()
        if not p.is_dir():
            raise ValueError(f"폴더가 없습니다: {folder}")
        exts = {".mp4", ".mov", ".mkv", ".ts", ".m4v", ".avi"}
        files = sorted([f for f in p.iterdir() if f.suffix.lower() in exts],
                       key=lambda f: f.name.lower())
        if not files:
            raise ValueError("폴더에 영상 파일이 없습니다")
        mapped = {}
        inputs = {}
        for ch, f in zip(range(1, 9), files):
            mapped[ch] = str(f)
            inputs[ch] = {**self._current_input(ch), "kind": "file", "mode": "file",
                          "origin": ""}
        self._commit(inputs=inputs, sources=mapped)
        return mapped

    def _commit(self, *, inputs: dict | None = None,
                sources: dict | None = None) -> None:
        """상태를 바꾸고 저장한다 — 저장이 실패하면 이전 상태로 되돌린다(원자적)."""
        old_sources, old_inputs = self.sources, self.inputs
        if sources:
            self.sources = {**self.sources, **sources}
        if inputs:
            self.inputs = {**self.inputs, **inputs}
        try:
            self._save_channels()
        except Exception:
            self.sources, self.inputs = old_sources, old_inputs
            raise

    def _save_channels(self) -> None:
        extra = []
        for ch in sorted(self.extras):
            base, meta, inp = self.extras[ch], self.meta.get(ch, {}), self.inputs.get(ch, {})
            extra.append({"ch": ch, "kind": inp.get("kind", "url"),
                          "source": self.sources.get(ch, ""),
                          "origin": inp.get("origin", ""),
                          "title": meta.get("title", base["title"]),
                          "node": base.get("node", ""), "sub": meta.get("sub", base["sub"]),
                          "desc": meta.get("desc", base["desc"])})
        save_json(self.channels_file, {
            "sources": {str(k): v for k, v in self.sources.items()},
            "meta": {str(k): v for k, v in self.meta.items()},
            "inputs": {str(k): v for k, v in self.inputs.items()},
            "extra": extra,
            "logo": {str(k): v for k, v in self.logo_cfg.items()},
        })

    # --- 로고 검출 (v1.1.6) ---
    def logo_config(self, ch: int) -> dict:
        """채널별 로고 설정 — 없으면 기본값(꺼짐, 검사 시간대 미지정)."""
        cur = self.logo_cfg.get(int(ch)) if isinstance(ch, int) or str(ch).isdigit() else None
        return normalize_logo_config(cur)

    def set_logo_config(self, ch: int, patch: dict) -> dict:
        """채널별 로고 설정 저장 — 검증에 실패하면 기존 값을 그대로 둔다(원자적)."""
        if not self.has_channel(ch):
            raise ValueError("없는 채널입니다")
        cur = self.logo_config(ch)
        merged_patch = dict(patch or {})
        if isinstance(merged_patch.get("schedule"), dict):
            # schedule은 부분만 와도 나머지를 잃지 않게 안쪽까지 합친다.
            merged_patch["schedule"] = {**cur["schedule"], **merged_patch["schedule"]}
        merged = normalize_logo_config({**cur, **merged_patch})
        old = self.logo_cfg.get(int(ch))
        self.logo_cfg[int(ch)] = merged
        try:
            self._save_channels()
        except Exception:
            if old is None:
                self.logo_cfg.pop(int(ch), None)
            else:
                self.logo_cfg[int(ch)] = old
            raise
        return copy.deepcopy(merged)

    def set_logo_reference(self, ch: int, present: bool) -> dict:
        """참조 로고 등록 여부만 바꾼다 — 이미지 파일 저장은 로고 검출기가 한다."""
        if not self.has_channel(ch):
            raise ValueError("없는 채널입니다")
        cfg = self.logo_config(ch)
        cfg["reference"] = f"ch{int(ch)}.png" if present else ""
        self.logo_cfg[int(ch)] = cfg
        self._save_channels()
        return copy.deepcopy(cfg)

    def alarm_on(self) -> bool:
        """알람 켜짐 여부 — 끄면 텔레그램 알림·알람 팝업만 멈춘다."""
        return bool((self.settings.get("alerts") or {}).get("alarm_on", True))

    def set_alarm_on(self, on: bool) -> bool:
        """알람 켜기/끄기 — settings.json에 저장돼 다시 켜도 유지된다."""
        self.settings.setdefault("alerts", {})["alarm_on"] = bool(on)
        save_json(self.settings_file, self.settings)
        return self.alarm_on()

    def program_mode(self) -> bool:
        """지금 프로그램 중인지(운영자 표시) — 로고 검사 시간대 방식 "program"이 본다."""
        return bool((self.settings.get("logo") or {}).get("program_mode", False))

    def set_program_mode(self, on: bool) -> bool:
        """프로그램 모드 켜기/끄기 — 광고·쉬는 시간에는 끄면 로고 검사가 멈춘다."""
        self.settings.setdefault("logo", {})["program_mode"] = bool(on)
        save_json(self.settings_file, self.settings)
        return self.program_mode()

    # --- EPG(편성표) 연동 (v1.1.6) ---
    def epg_settings(self) -> dict:
        """지금 EPG 설정 — 저장값이 없으면 기본값(옛 settings.json도 자동)."""
        cur = self.settings.get("epg") or {}
        base = copy.deepcopy(DEFAULT_SETTINGS["epg"])
        out = _deep_merge(base, cur if isinstance(cur, dict) else {})
        try:
            out["refresh_minutes"] = int(out.get("refresh_minutes") or
                                         EPG_REFRESH_MINUTES_DEFAULT)
        except (TypeError, ValueError):
            out["refresh_minutes"] = EPG_REFRESH_MINUTES_DEFAULT
        out["refresh_minutes"] = max(5, min(240, out["refresh_minutes"]))
        if not isinstance(out.get("mapping"), dict):
            out["mapping"] = {}
        return out

    def set_epg_settings(self, patch: dict) -> dict:
        """EPG 설정 저장 — 잘못된 값은 받지 않는다(400). 저장 파일에 바로 쓴다."""
        if not isinstance(patch, dict):
            raise ValueError("epg는 {\"ubc_url\": ...} 형식입니다")
        cur = self.epg_settings()
        for key, val in patch.items():
            if key in ("ubc_url", "xmltv_path", "playout_path", "playout_url"):
                cur[key] = str(val or "").strip()
            elif key == "enabled":
                cur["enabled"] = bool(val)
            elif key == "refresh_minutes":
                try:
                    minutes = int(val)
                except (TypeError, ValueError):
                    raise ValueError("EPG 갱신 간격은 5~240분 사이 숫자여야 합니다")
                if not 5 <= minutes <= 240:
                    raise ValueError("EPG 갱신 간격은 5~240분 사이여야 합니다")
                cur["refresh_minutes"] = minutes
            elif key == "mapping":
                if not isinstance(val, dict):
                    raise ValueError("EPG 채널 매핑(mapping)은 객체 형식입니다")
                mapping = {}
                for ch, epg_id in val.items():
                    try:
                        n = int(ch)
                    except (TypeError, ValueError):
                        continue
                    if not 1 <= n <= MAX_CHANNELS:
                        continue
                    text = str(epg_id or "").strip()
                    if text:
                        mapping[str(n)] = text[:80]
                cur["mapping"] = mapping
            else:
                raise ValueError(f"알 수 없는 EPG 설정: {key!r}")
        self.settings["epg"] = cur
        save_json(self.settings_file, self.settings)
        return copy.deepcopy(cur)

    def rules(self) -> dict:
        return self.settings["rules"]

    # ------------------------------------------------------------ 장애 기준(v1.1.2)
    def _load_settings(self) -> dict:
        """저장된 설정을 읽어 지금 형식으로 맞춘다.

        v1.1.1 이하 파일에는 항목별 기준(`issues`)이 없으므로 쓰던 `rules` 값을
        항목별 기준으로 옮겨 사용자의 조정값을 잃지 않는다.
        """
        raw = load_json(self.settings_file, {})
        if not isinstance(raw, dict):
            raw = {}
        if not isinstance(raw.get("issues"), dict):
            raw["issues"] = self._issues_from_rules(raw.get("rules") or {})
        merged = _deep_merge(DEFAULT_SETTINGS, raw)
        issues = {}
        for key in ISSUE_ORDER:
            base = copy.deepcopy(ISSUE_DEFAULTS[key])
            cur = (merged.get("issues") or {}).get(key)
            if isinstance(cur, dict):
                base.update({k: v for k, v in cur.items() if k in base})
            try:
                base["grade"] = int(base["grade"])
            except (TypeError, ValueError):
                base["grade"] = ISSUE_DEFAULTS[key]["grade"]
            if base["grade"] not in (0, 1, 2):
                base["grade"] = ISSUE_DEFAULTS[key]["grade"]
            issues[key] = base
        merged["issues"] = issues
        merged["exclusions"] = {**EXCLUSION_DEFAULTS,
                                **(merged.get("exclusions") if isinstance(merged.get("exclusions"), dict) else {})}
        if not isinstance(merged.get("channel_rules"), dict):
            merged["channel_rules"] = {}
        # v1.1.3 — 화질·부하 모드: 모르는 값이면 기본(저부하)으로 맞춘다.
        prof = merged.get("preview")
        key = str((prof or {}).get("profile") if isinstance(prof, dict) else prof or "").strip().lower()
        merged["preview"] = {"profile": key if key in PREVIEW_PROFILES else PREVIEW_PROFILE_DEFAULT}
        return merged

    @staticmethod
    def _issues_from_rules(rules: dict) -> dict:
        """예전 `rules`(초 단위 임계값 한 벌) → 항목별 기준."""
        out = copy.deepcopy(ISSUE_DEFAULTS)
        pairs = {
            ("black", "sec"): "black_sec", ("black", "luma"): "black_luma",
            ("freeze", "sec"): "freeze_sec", ("freeze", "pct"): "freeze_pct",
            ("nosignal", "sec"): "nosignal_sec",
            ("silence", "sec"): "silence_sec", ("silence", "dbfs"): "silence_dbfs",
            ("loudness", "sec"): "loud_sec", ("loudness", "target"): "loud_target",
            ("loudness", "tol"): "loud_tol", ("subtitle", "sec"): "subtitle_sec",
            ("clip", "dbfs"): "clip_dbfs", ("clip", "events"): "clip_events",
            ("artifact", "sec"): "artifact_sec", ("artifact", "ratio"): "artifact_ratio",
            ("artifact", "spike"): "artifact_spike",
        }
        for (item, field), key in pairs.items():
            if key in (rules or {}):
                try:
                    out[item][field] = float(rules[key])
                except (TypeError, ValueError):
                    pass
        try:
            out["clip"]["events"] = int(out["clip"].get("events") or 3)
        except (TypeError, ValueError):
            out["clip"]["events"] = 3
        return out

    def _sync_rules(self) -> None:
        """항목별 기준 → 분석기용 rules. 한 곳(issues)만 고치면 둘이 어긋나지 않는다."""
        iss = self.settings.get("issues") or {}
        r = self.settings.setdefault("rules", {})

        def val(key: str, field: str, default: float) -> float:
            try:
                return float((iss.get(key) or {})[field])
            except (KeyError, TypeError, ValueError):
                return float(default)

        r["black_sec"] = val("black", "sec", 3.0)
        r["black_luma"] = val("black", "luma", 16.0)
        r["freeze_sec"] = val("freeze", "sec", 2.0)
        r["freeze_pct"] = val("freeze", "pct", 0.5)
        r["nosignal_sec"] = val("nosignal", "sec", 1.0)
        r["silence_sec"] = val("silence", "sec", 2.0)
        r["silence_dbfs"] = val("silence", "dbfs", -50.0)
        r["subtitle_sec"] = val("subtitle", "sec", 60.0)
        r["loud_sec"] = val("loudness", "sec", 10.0)
        r["loud_target"] = val("loudness", "target", -24.0)
        r["loud_tol"] = val("loudness", "tol", 2.0)
        r["clip_dbfs"] = val("clip", "dbfs", -0.5)
        try:
            r["clip_events"] = int(val("clip", "events", 3))
        except (TypeError, ValueError):
            r["clip_events"] = 3
        r["artifact_sec"] = val("artifact", "sec", 1.5)
        r["artifact_ratio"] = val("artifact", "ratio", 4.0)
        r["artifact_spike"] = val("artifact", "spike", 1.8)
        r["logo_sec"] = val("logo", "sec", 10.0)

    def issue_items(self) -> dict:
        """항목별 기준(워커가 판정에 쓰는 값)."""
        iss = self.settings.get("issues") or {}
        return {k: dict(iss.get(k) or ISSUE_DEFAULTS[k]) for k in ISSUE_ORDER}

    @staticmethod
    def issue_meta() -> list[dict]:
        """화면이 표를 그릴 때 쓰는 정의(이름·설명·입력칸·기본값)."""
        return [{"key": k, "label": ISSUE_LABELS[k], "help": ISSUE_HELP[k],
                 "fields": ISSUE_FIELDS.get(k, []), "no_sec": k in ISSUE_NO_SEC,
                 "default": copy.deepcopy(ISSUE_DEFAULTS[k])} for k in ISSUE_ORDER]

    def exclusions(self) -> dict:
        cur = self.settings.get("exclusions") or {}
        out = dict(EXCLUSION_DEFAULTS)
        out.update({k: v for k, v in cur.items() if k in EXCLUSION_DEFAULTS})
        return out

    def channel_rules(self, ch) -> dict:
        """채널별 제외 — {"exclude": [항목], "alarm_mute": 알림만 끄기}."""
        try:
            key = str(int(ch))
        except (TypeError, ValueError):
            return {"exclude": [], "alarm_mute": False}
        cur = (self.settings.get("channel_rules") or {}).get(key) or {}
        excl = [t for t in (cur.get("exclude") or []) if t in ISSUE_ORDER]
        return {"exclude": excl, "alarm_mute": bool(cur.get("alarm_mute"))}

    def set_channel_alarm_mute(self, ch: int, mute: bool) -> dict:
        """멀티뷰어 토글 — 그 채널의 알림만 끄거나 켜다(v1.1.17).

        감시·판정·클립은 그대로 두고 텔레그램 알람만 막는다(설정 화면의 '알림 끄기'와 같음).
        """
        try:
            n = int(ch)
        except (TypeError, ValueError):
            raise ValueError("알 수 없는 채널입니다") from None
        if not (1 <= n <= MAX_CHANNELS):
            raise ValueError("알 수 없는 채널입니다")
        cur = self.channel_rules(n)
        rules = {k: dict(v) for k, v in (self.settings.get("channel_rules") or {}).items()
                 if isinstance(v, dict)}
        entry = {"exclude": list(cur["exclude"]), "alarm_mute": bool(mute)}
        if entry["exclude"] or entry["alarm_mute"]:
            rules[str(n)] = entry
        else:
            rules.pop(str(n), None)
        self.settings["channel_rules"] = rules
        self._sync_rules()
        save_json(self.settings_file, self.settings)
        return {"ch": n, **self.channel_rules(n)}

    # ---------- 인터넷 주소 저장 목록(프리셋) ----------
    def stream_presets(self) -> list[dict]:
        """저장된 주소 목록 — 저장값이 없으면 기본 목록(지역민영방송 온에어 등).

        항목: {"id", "name", "url", "tag", "builtin"} — `tag`는 TV/라디오 같은 표시용.
        """
        cur = self.settings.get("presets")
        if cur is None:
            return copy.deepcopy(DEFAULT_PRESETS)
        if not isinstance(cur, list):
            return copy.deepcopy(DEFAULT_PRESETS)
        out = []
        for item in cur:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            out.append({"id": str(item.get("id") or _preset_id(url)),
                        "name": str(item.get("name") or url)[:80],
                        "url": url[:1000],
                        "tag": str(item.get("tag") or "")[:12],
                        "builtin": bool(item.get("builtin"))})
        return out

    def add_preset(self, name: str, url: str, tag: str = "") -> dict:
        """주소 하나 저장 — 같은 주소가 있으면 이름만 고친다.

        http(s)·rtsp·rtmp 같은 재생 주소만 받는다(파일 경로는 채널 입력이 이미 처리).
        """
        url = str(url or "").strip()
        if not url:
            raise ValueError("주소가 비었습니다")
        if not re.match(r"^(https?|rtsp|rtmps?|udp|srt|rtp)://", url, re.I):
            raise ValueError("http(s)://·rtsp://·rtmp:// 같은 재생 주소만 저장할 수 있습니다")
        if len(url) > 1000:
            raise ValueError("주소가 너무 깁니다")
        name = str(name or "").strip()[:80] or url.rsplit("/", 1)[-1][:60] or url[:60]
        items = [dict(p) for p in self.stream_presets()]
        for p in items:
            if p["url"] == url:
                p["name"] = name
                if tag:
                    p["tag"] = str(tag)[:12]
                self.settings["presets"] = items
                save_json(self.settings_file, self.settings)
                return p
        entry = {"id": _preset_id(url), "name": name, "url": url,
                 "tag": str(tag or "")[:12], "builtin": False}
        items.append(entry)
        self.settings["presets"] = items
        save_json(self.settings_file, self.settings)
        return entry

    def update_preset(self, pid: str, name: str = "", url: str = "",
                      tag: str = "") -> dict:
        """저장 주소 고치기 — 주소가 바뀌어도 [수정]으로 바로 고쳐 쓴다(v1.1.17).

        빈 값은 그대로 둔다. 주소 형식이 틀리면 ValueError(화면 400)로 돌려준다.
        """
        pid = str(pid or "")
        items = [dict(p) for p in self.stream_presets()]
        target = next((p for p in items if p.get("id") == pid), None)
        if target is None:
            raise KeyError("그 주소를 찾지 못했습니다")
        if url:
            url = str(url).strip()
            if not re.match(r"^(https?|rtsp|rtmps?|udp|srt|rtp)://", url, re.I):
                raise ValueError("http(s)://·rtsp://·rtmp:// 같은 재생 주소만 저장할 수 있습니다")
            if len(url) > 1000:
                raise ValueError("주소가 너무 깁니다")
            target["url"] = url
        if name:
            target["name"] = str(name).strip()[:80]
        if tag:
            target["tag"] = str(tag).strip()[:12]
        target["builtin"] = bool(target.get("builtin"))
        self.settings["presets"] = items
        save_json(self.settings_file, self.settings)
        return target

    def remove_preset(self, pid: str) -> list[dict]:
        """저장 주소 지우기 — 기본 목록도 지을 수 있다(복원 버튼이 있다)."""
        pid = str(pid or "")
        items = [dict(p) for p in self.stream_presets() if p.get("id") != pid]
        self.settings["presets"] = items
        save_json(self.settings_file, self.settings)
        return self.stream_presets()

    def reset_presets(self) -> list[dict]:
        """저장 주소를 기본 목록으로 돌리기(사용자가 지운 것도 함께 복원)."""
        self.settings["presets"] = copy.deepcopy(DEFAULT_PRESETS)
        save_json(self.settings_file, self.settings)
        return self.stream_presets()

    @staticmethod
    def _clamp(value, f: dict):
        num = float(value)
        lo, hi = float(f.get("min", -1e9)), float(f.get("max", 1e9))
        if num != num:                            # NaN
            raise ValueError(f"{f.get('label')} 값이 올바르지 않습니다")
        num = max(lo, min(hi, num))
        step = float(f.get("step", 0.0) or 0.0)
        if step >= 1.0 and abs(step - round(step)) < 1e-9:
            return int(round(num))
        return round(num, 2)

    def _clean_issues(self, patch: dict) -> dict:
        cur = self.issue_items()
        for key, val in (patch or {}).items():
            if key not in ISSUE_ORDER or not isinstance(val, dict):
                continue
            item = cur[key]
            if "enabled" in val:
                item["enabled"] = bool(val["enabled"])
            if "alarm" in val:
                item["alarm"] = bool(val["alarm"])
            if "grade" in val:
                try:
                    grade = int(val["grade"])
                except (TypeError, ValueError):
                    raise ValueError("등급은 1등급·2등급·경고(0) 중 하나여야 합니다")
                if grade not in (0, 1, 2):
                    raise ValueError("등급은 1등급·2등급·경고(0) 중 하나여야 합니다")
                item["grade"] = grade
            if "sec" in val and key not in ISSUE_NO_SEC:
                try:
                    sec = float(val["sec"])
                except (TypeError, ValueError):
                    raise ValueError(f"{ISSUE_LABELS[key]} 지속 시간은 숫자(초)여야 합니다")
                if not (0.0 <= sec <= 3600.0):
                    raise ValueError(f"{ISSUE_LABELS[key]} 지속 시간은 0~3600초 사이여야 합니다")
                item["sec"] = round(sec, 2)
            for f in ISSUE_FIELDS.get(key, []):
                k = f["k"]
                if k in val:
                    try:
                        item[k] = self._clamp(val[k], f)
                    except (TypeError, ValueError):
                        raise ValueError(f"{ISSUE_LABELS[key]} {f['label']} 값이 올바르지 않습니다")
        return cur

    def _clean_exclusions(self, patch: dict) -> dict:
        cur = self.exclusions()
        for key, val in (patch or {}).items():
            if key == "ignore_gray_tone":
                cur[key] = bool(val)
                continue
            f = next((x for x in EXCLUSION_FIELDS if x["k"] == key), None)
            if f is None or isinstance(val, bool):
                continue
            try:
                cur[key] = self._clamp(val, f)
            except (TypeError, ValueError):
                raise ValueError(f"{f['label']} 값이 올바르지 않습니다")
        if float(cur.get("gray_luma_min", 0)) > float(cur.get("gray_luma_max", 255)):
            raise ValueError("그레이 밝기 하한이 상한보다 큽니다")
        return cur

    def _clean_channel_rules(self, patch: dict) -> dict:
        cur = {k: dict(v) for k, v in (self.settings.get("channel_rules") or {}).items()
               if isinstance(v, dict)}
        for key, val in (patch or {}).items():
            try:
                ch = int(key)
            except (TypeError, ValueError):
                continue
            if not (1 <= ch <= MAX_CHANNELS) or not isinstance(val, dict):
                continue
            excl = [t for t in (val.get("exclude") or []) if t in ISSUE_ORDER]
            cur[str(ch)] = {"exclude": sorted(set(excl)),
                            "alarm_mute": bool(val.get("alarm_mute"))}
        return cur

    def set_issue_settings(self, patch: dict) -> dict:
        """장애 기준·제외 규칙 저장 — 검증 → rules 동기 → 파일 저장(실패하면 되돌림)."""
        patch = patch or {}
        old = copy.deepcopy({k: self.settings.get(k)
                             for k in ("issues", "exclusions", "channel_rules", "rules")})
        if isinstance(patch.get("issues"), dict):
            self.settings["issues"] = self._clean_issues(patch["issues"])
        if isinstance(patch.get("exclusions"), dict):
            self.settings["exclusions"] = self._clean_exclusions(patch["exclusions"])
        if isinstance(patch.get("channel_rules"), dict):
            self.settings["channel_rules"] = self._clean_channel_rules(patch["channel_rules"])
        self._sync_rules()
        try:
            save_json(self.settings_file, self.settings)
        except Exception:
            self.settings.update(old)
            raise
        return {"issues": self.issue_items(), "exclusions": self.exclusions(),
                "channel_rules": self.settings["channel_rules"]}

    def reset_issue_settings(self) -> dict:
        """기본값 복원 — 항목 기준·제외 규칙을 처음 배포 상태로 되돌린다."""
        self.settings["issues"] = copy.deepcopy(ISSUE_DEFAULTS)
        self.settings["exclusions"] = dict(EXCLUSION_DEFAULTS)
        self.settings["channel_rules"] = {}
        self._sync_rules()
        save_json(self.settings_file, self.settings)
        return {"issues": self.issue_items(), "exclusions": self.exclusions(),
                "channel_rules": {}}

