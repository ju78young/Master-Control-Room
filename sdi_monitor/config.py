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
import sys
import tempfile
from pathlib import Path

from .sources import is_remote

VERSION = "1.0.3"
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


def runtime_candidates() -> list[Path]:
    """설정·클립·이력(runtime)을 둘 수 있는 폴더 후보 — 앞에서부터 쓴다.

    설치형 실행 파일(Program Files·/Applications)은 번들 내부가 읽기 전용이라
    실행 옆 폴더 → 사용자 홈 → 임시 폴더 순으로 쓰기 가능한 곳을 고른다.
    SDI_MONITOR_RUNTIME 환경변수를 주면 그 폴더를 가장 먼저 쓴다.
    """
    cands: list[Path] = []
    env = os.environ.get("SDI_MONITOR_RUNTIME")
    if env:
        cands.append(Path(env).expanduser())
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


RUNTIME_DIR = _pick_runtime_dir()
CLIP_DIR = RUNTIME_DIR / "clips"
SNAP_DIR = RUNTIME_DIR / "snapshots"
GRAPH_DIR = RUNTIME_DIR / "graphs"
LOG_DIR = RUNTIME_DIR / "logs"
INCIDENT_DIR = RUNTIME_DIR / "incidents"
REPORT_DIR = RUNTIME_DIR / "reports"

for _d in (RUNTIME_DIR, CLIP_DIR, SNAP_DIR, GRAPH_DIR, LOG_DIR, INCIDENT_DIR, REPORT_DIR):
    _d.mkdir(parents=True, exist_ok=True)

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

DEFAULT_SETTINGS = {
    "telegram": {
        "enabled": True,
        "bot_token": "",
        "chat_id": "",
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


SETTINGS_PATH = RUNTIME_DIR / "settings.json"
CHANNELS_PATH = RUNTIME_DIR / "channels.json"


class Config:
    """설정 + 채널 소스·제목. 스레드에서 읽고 API에서 쓴다."""

    def __init__(self) -> None:
        self.settings = _deep_merge(DEFAULT_SETTINGS, load_json(SETTINGS_PATH, {}))
        self.sources = self._default_sources()
        self.meta = {c["ch"]: {"title": c["title"], "sub": c["sub"], "desc": c["desc"]}
                     for c in CHANNELS}
        self.inputs = {c["ch"]: {"kind": "sample", "mode": "file", "device": "",
                                  "format_code": "", "origin": "", "port_no": c["ch"]}
                       for c in CHANNELS}
        saved = load_json(CHANNELS_PATH, {})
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
                inp["port_no"] = int(inp.get("port_no") or ch)
            except (TypeError, ValueError):
                inp["port_no"] = ch
            if not (1 <= inp["port_no"] <= BOARD_PORTS):
                inp["port_no"] = ch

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
        save_json(SETTINGS_PATH, self.settings)
        return self.settings

    def set_telegram(self, patch: dict) -> dict:
        self.settings["telegram"] = _deep_merge(self.settings["telegram"], patch)
        save_json(SETTINGS_PATH, self.settings)
        return self.settings["telegram"]

    # --- channels ---
    def channel(self, ch: int) -> dict:
        base = copy.deepcopy(CHANNEL_BY_NO[ch])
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
        return {"kind": cur.get("kind") or "sample",
                "mode": cur.get("mode", "file"),
                "device": cur.get("device", "") or "",
                "format_code": cur.get("format_code", "") or "",
                "origin": cur.get("origin", "") or "",
                "port_no": int(cur.get("port_no") or ch)}

    def channels(self) -> list[dict]:
        return [self.channel(c["ch"]) for c in CHANNELS]

    def set_meta(self, ch: int, patch: dict) -> dict:
        if ch not in CHANNEL_BY_NO:
            raise ValueError("없는 채널입니다")
        cur = self.meta.setdefault(ch, {})
        for k in ("title", "sub", "desc"):
            if k in patch and isinstance(patch[k], str):
                cur[k] = patch[k].strip()[:60] or CHANNEL_BY_NO[ch][k]
        self._save_channels()
        return self.channel(ch)

    def reset_meta(self, ch: int) -> dict:
        d = CHANNEL_BY_NO[ch]
        self.meta[ch] = {"title": d["title"], "sub": d["sub"], "desc": d["desc"]}
        self._save_channels()
        return self.channel(ch)

    def set_source(self, ch: int, path: str, origin: str = "") -> dict:
        """소스만 바꿈 — 입력 종류(로컬 파일·URL·테스트 영상)도 함께 맞춘다."""
        if ch not in CHANNEL_BY_NO:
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
        if ch not in CHANNEL_BY_NO:
            raise ValueError("없는 채널입니다")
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
        if ch not in CHANNEL_BY_NO:
            raise ValueError("없는 채널입니다")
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
        save_json(CHANNELS_PATH, {
            "sources": {str(k): v for k, v in self.sources.items()},
            "meta": {str(k): v for k, v in self.meta.items()},
            "inputs": {str(k): v for k, v in self.inputs.items()},
        })

    def rules(self) -> dict:
        return self.settings["rules"]
