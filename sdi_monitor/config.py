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
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from .sources import is_remote

VERSION = "1.1.1"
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

    SUBDIRS = ("clips", "snapshots", "graphs", "logs", "incidents", "reports", "updates")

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


DEFAULT_SETTINGS = {
    "telegram": {
        "enabled": True,
        "bot_token": "",
        "chat_id": "",
        "bot_username": "",     # [🔍 토큰으로 자동 연결]이 getMe로 확인해 저장
        "bot_name": "",
        "min_grade": 2,          # 1: 1등급만, 2: 1·2등급, 3: 경고까지
        "send_photo": True,
        "send_video": True,
        "api_base": "https://api.telegram.org",
        "mock": False,
    },
    "web": {"host": "0.0.0.0", "port": 8080, "allow_remote_control": False},
    "alerts": {"clip_pre": 10.0, "clip_post": 10.0, "dedupe_seconds": 300,
               "video_fps": 7, "jpeg_quality": 70},
    "rules": {
        "black_luma": 16.0, "black_sec": 3.0,
        "freeze_pct": 0.5, "freeze_sec": 2.0,
        "nosignal_sec": 1.0,
        "silence_dbfs": -50.0, "silence_sec": 2.0,
        "clip_dbfs": -0.5, "clip_runs": 5, "clip_events": 3, "clip_window": 60.0,
        "loud_target": -24.0, "loud_tol": 2.0, "loud_sec": 10.0,
        "subtitle_sec": 60.0,
    },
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
        self.settings = _deep_merge(DEFAULT_SETTINGS, load_json(self.settings_file, {}))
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
        self.settings["telegram"] = _deep_merge(self.settings["telegram"], patch)
        save_json(self.settings_file, self.settings)
        return self.settings["telegram"]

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
        })

    def rules(self) -> dict:
        return self.settings["rules"]
