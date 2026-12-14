"""Blackmagic DeckLink SDI 입력 — 장치 검색·포맷 확인·실시간 수신.

맥미니 + DeckLink Quad 2를 연결하면 설정에서 입력 모드만 `decklink`로 바꾸면
코드 수정 없이 실신호 8채널 감시로 넘어간다. FFmpeg의 decklink 입력은 SDI를
NUT 파이프(rawvideo + PCM)로 내보내고, PyAV가 그 파이프를 읽어 영상·오디오를
동시에 우리 분석기로 넘긴다(채널당 ffmpeg 1개).

FFmpeg는 `--enable-decklink`로 빌드되어 있어야 하며, macOS에서는 Blackmagic
Desktop Video 드라이버가 설치되어 있어야 한다(README 참고).
"""
from __future__ import annotations

import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from .sysenv import find_ffmpeg, spawn_kwargs

# FFmpeg -format_code 값과 방송 표기의 대응(장치별 지원은 -list_formats로 확인)
FORMAT_CHOICES = [
    {"code": "Hi59", "label": "1080i59.94"},
    {"code": "Hp59", "label": "1080p59.94"},
    {"code": "Hi50", "label": "1080i50"},
    {"code": "Hp50", "label": "1080p50"},
    {"code": "Hp30", "label": "1080p30"},
    {"code": "Hp25", "label": "1080p25"},
    {"code": "Hp24", "label": "1080p24"},
    {"code": "Hi60", "label": "1080i60"},
    {"code": "Hp60", "label": "1080p60"},
    {"code": "ntsc", "label": "525i59.94 (NTSC)"},
    {"code": "pal", "label": "625i50 (PAL)"},
]

_LABEL_BY_CODE = {f["code"]: f["label"] for f in FORMAT_CHOICES}
_FORMAT_CODE_RE = re.compile(r"^[A-Za-z]{1,3}\d{2,3}$")
_DEVICE_HINT = ("decklink", "intensity", "ultrastudio")
_HEADER_RE = re.compile(
    r"(blackmagic\s+decklink\s+devices|auto-detected\s+sources|supported\s+formats|"
    r"decklink-format|available\s+formats|device\s+list)", re.I)


def _looks_like_format(name: str) -> bool:
    """'Hi59'·'Hp50' 같은 포맷 코드는 장치 이름이 아니다."""
    return bool(_FORMAT_CODE_RE.match(name.strip()))


def _device_name(raw: str) -> str:
    """장치 줄에서 이름만 뽑는다.

    - `[decklink @ 0x..]  'DeckLink SDI Micro'` → `DeckLink SDI Micro` (ffmpeg 로그 접두사·따옴표 제거)
    - `46:00000000:002e0a00 [DeckLink SDI (1)]` → `DeckLink SDI (1)` (앞의 hex ID는 이름이 아니다)
    - 괄호 번호는 Blackmagic 장치 이름의 일부("DeckLink Quad (1)")이므로 남기고,
      `[1/8]` 같은 포트 꼬리표만 떼어 낸다.
    """
    name = raw.strip()
    # ffmpeg 로그 접두사 [decklink @ 0x55d0…]
    name = re.sub(r"^\[[^\]]*@\s*0x[0-9a-fA-F]+\]\s*", "", name).strip()
    name = name.strip("'").strip()
    # 앞의 hex ID(46:00000000:002e0a00) 뒤 대괄호 이름
    m = re.match(r"^(?:[0-9A-Fa-f]{2,}:)+[0-9A-Fa-f]{2,}\s+\[([^\]]+)\]\s*$", name)
    if m:
        name = m.group(1).strip().strip("'").strip()
    # 전체가 대괄호([DeckLink SDI (1)]) — 단 포트 꼬리표([1/8])는 이름이 아니다
    m = re.match(r"^\[([^\]]+)\]$", name)
    if m and not re.match(r"^\d+\s*/\s*\d+$", m.group(1).strip()):
        name = m.group(1).strip().strip("'").strip()
    name = re.sub(r"\s*\[\s*\d+\s*/\s*\d+\s*\]\s*$", "", name).strip()
    return name.strip()


def code_for(label_or_code: str) -> str:
    """'1080i59.94' 또는 'Hi59' → ffmpeg 코드."""
    for f in FORMAT_CHOICES:
        if label_or_code in (f["code"], f["label"]):
            return f["code"]
    return label_or_code or "Hi59"


def label_for(code: str) -> str:
    return _LABEL_BY_CODE.get(code, code)


def parse_devices(text: str) -> list[dict]:
    """ffmpeg 장치 출력에서 장치 목록 추출 — 두 가지 형식을 모두 받는다.

    (1) `ffmpeg -f decklink -list_devices true -i dummy`
        [decklink @ 0x..] Blackmagic DeckLink devices:
        [decklink @ 0x..]   1) DeckLink Quad (1)
    (2) `ffmpeg -sources decklink`
        Auto-detected sources for decklink:
        'DeckLink SDI Micro' [1/8] (0)
        DeckLink SDI Micro [1/8] (0)
    """
    out: list[dict] = []
    seen: set[str] = set()
    auto_block = False

    def add(idx: int, name: str) -> None:
        name = _device_name(name)
        if not name or _looks_like_format(name):
            return
        key = name.lower()
        if key in seen:
            return
        seen.add(key)
        out.append({"index": int(idx), "name": name})

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        # ffmpeg 로그 접두사([decklink @ 0x..])를 떼고 본다.
        line = re.sub(r"^\[[^\]]*@\s*0x[0-9a-fA-F]+\]\s*", "", line).strip()
        if not line:
            continue
        if _HEADER_RE.search(line):
            auto_block = bool(re.search(r"auto-detected\s+sources|device\s+list", line, re.I))
            continue
        # (1) "[decklink @ 0x..] 2) DeckLink Quad (2)" / "2) DeckLink Quad (2)"
        m = re.match(r"(?:.*?\]\s*)?(\d+)\)\s*(.+?)\s*$", line)
        if m and not _looks_like_format(m.group(2)):
            add(int(m.group(1)), m.group(2))
            continue
        # (2) "'DeckLink SDI Micro' [1/8] (0)" — 따옴표로 감싼 이름
        m = re.match(r"^'([^']+)'\s*(?:\[\s*(\d+)\s*/\s*\d+\s*\])?\s*(?:\(\s*(\d+)\s*\))?\s*$", line)
        if m:
            name = m.group(1)
            if _looks_like_format(name) or " fps" in line or "interlaced" in line:
                continue
            idx = m.group(3) or m.group(2) or str(len(out))
            add(int(idx), name)
            continue
        # (4) "46:00000000:002e0a00 [DeckLink SDI (1)]" — 앞의 hex ID는 장치 이름이 아니다.
        m = re.match(r"^(?:[0-9A-Fa-f]{2,}:)+[0-9A-Fa-f]{2,}\s*\[([^\]]+)\]\s*"
                     r"(?:(?:\(\s*(\d+)\s*\))|(?:\[\s*(\d+)\s*/\s*\d+\s*\]))?\s*$", line)
        if m and not re.match(r"^\d+\s*/\s*\d+$", m.group(1).strip()):
            idx = m.group(2) or m.group(3) or str(len(out))
            add(int(idx), m.group(1))
            continue
        # (3) `-sources` 목록의 따옴표 없는 줄 "DeckLink SDI Micro [1/8] (0)"
        if auto_block and any(h in line.lower() for h in _DEVICE_HINT):
            if " fps" in line or "interlaced" in line:
                continue
            m = re.match(r"^(.+?)\s*(?:\[\s*(\d+)\s*/\s*\d+\s*\])?\s*(?:\(\s*(\d+)\s*\))?\s*$", line)
            if m:
                idx = m.group(3) or m.group(2) or str(len(out))
                add(int(idx), m.group(1))
    return out


def parse_formats(text: str) -> list[dict]:
    """-list_formats 출력에서 지원 포맷 코드 추출."""
    seen, out = set(), []
    for line in text.splitlines():
        for code in re.findall(r"'([A-Za-z0-9_]+)'", line):
            if code in seen:
                continue
            seen.add(code)
            out.append({"code": code, "label": label_for(code)})
    return out


def run_ffmpeg_probe(args: list[str], ffmpeg: str, timeout: float = 12.0) -> tuple[int, str]:
    cmd = [ffmpeg, "-hide_banner", "-nostdin", *args]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           **spawn_kwargs())
        return p.returncode, (p.stderr or "") + (p.stdout or "")
    except FileNotFoundError:
        return 127, "ffmpeg를 찾지 못했습니다. 설정에서 FFmpeg 경로를 지정하세요."
    except subprocess.TimeoutExpired as exc:
        return 124, f"장치 응답 시간 초과(12초): {exc}"
    except Exception as exc:  # noqa: BLE001
        return 1, str(exc)


def _is_bundled(exe: str) -> bool:
    """앱에 묶여 온 FFmpeg인가(imageio-ffmpeg 정적 빌드 — DeckLink 입력이 없다)."""
    try:
        from .sysenv import SOURCE_BUNDLED, find_ffmpeg_source

        path, source = find_ffmpeg_source()
        return path == exe and source == SOURCE_BUNDLED
    except Exception:                                        # noqa: BLE001
        return False


def list_devices(ffmpeg: Optional[str] = None, configured_path: str = "") -> dict:
    exe = find_ffmpeg(configured_path or ffmpeg)
    if not exe:
        return {"ok": False, "ffmpeg": None, "devices": [],
                "error": "FFmpeg를 찾지 못했습니다 — 설정에서 FFmpeg 경로를 지정하거나 PATH에 추가하세요 "
                         "(macOS: brew install ffmpeg, Windows: ffmpeg.org 빌드). "
                         "앱에 묶인 FFmpeg도 보이지 않는 환경입니다."}
    # ffmpeg 버전에 따라 장치 목록 출력이 다르므로 두 방식을 모두 시도한다.
    probes = (["-sources", "decklink"],
              ["-f", "decklink", "-list_devices", "true", "-i", "dummy"])
    texts: list[str] = []
    devices: list[dict] = []
    for args in probes:
        rc, text = run_ffmpeg_probe(args, exe)
        texts.append(text)
        found = parse_devices(text)
        if found:
            devices = found
            break
    text = "\n".join(texts)
    if devices:
        return {"ok": True, "ffmpeg": exe, "devices": devices, "raw": text[-1500:]}
    err = "DeckLink 장치를 찾지 못했습니다."
    if "decklink" in text and ("Unknown input format" in text or "Requested output format" in text):
        if _is_bundled(exe):
            # 앱에 묶인 FFmpeg은 SDI 보드 이야기가 나오기 전까지는 정상 동작한다.
            # 보드를 쓰는 PC에서만 DeckLink 지원 FFmpeg를 따로 지정하면 된다.
            err = ("앱에 함께 들어 있는 FFmpeg(간이 빌드)에는 DeckLink 입력이 없습니다."
                   " 로컬 파일·유튜브·RTMP 감시는 이 FFmpeg로 그대로 됩니다. "
                   "SDI 보드를 감시하려면 --enable-decklink로 빌드된 FFmpeg를 설치하고 "
                   "위 FFmpeg 경로 칸에 지정하세요(macOS: Blackmagic Desktop Video 설치 후 소스 빌드).")
        else:
            err = ("이 FFmpeg 빌드에 decklink 입력이 없습니다. --enable-decklink로 빌드된 FFmpeg가 필요합니다"
                   "(macOS: Blackmagic Desktop Video 설치 후 소스 빌드).")
    elif "No such file" in text or rc == 127:
        err = "ffmpeg 실행 실패: " + text.strip().splitlines()[-1] if text.strip() else err
    return {"ok": False, "ffmpeg": exe, "devices": [], "error": err, "raw": text[-1500:]}


def list_formats(device: str, ffmpeg_path: str = "") -> dict:
    exe = find_ffmpeg(ffmpeg_path)
    if not exe:
        return {"ok": False, "formats": [], "error": "FFmpeg 없음"}
    rc, text = run_ffmpeg_probe(["-f", "decklink", "-list_formats", "all", "-i", device], exe)
    formats = parse_formats(text)
    return {"ok": bool(formats), "formats": formats or FORMAT_CHOICES,
            "error": "" if formats else "장치 포맷 목록을 읽지 못해 기본 목록을 표시합니다.",
            "raw": text[-1200:]}


def _is_interlaced(format_code: str) -> bool:
    """1080i·525i·625i 같은 인터레이스 포맷인지 — 라벨에 'i'가 붙는다."""
    import re
    return bool(re.search(r"\di\d", label_for(code_for(format_code or ""))))


def build_live_cmd(ffmpeg: str, device: str, format_code: str, width: int, height: int,
                   fps: float) -> list[str]:
    """SDI → NUT 파이프(rawvideo bgr24 + PCM 48k stereo).

    인터레이스 입력(1080i·525i·625i)은 한쪽 필드만 뽑는다(field). 빗살무늬
    (combing)가 생기지 않고, yadif와 달리 픽셀 계산이 없다. 감시 화면은 360p라
    한 필드(1080i면 540줄)로 충분하다.

    fps 필터를 scale보다 앞에 둔다 — 버릴 프레임은 줄이기 전에 버린다.
    """
    code = code_for(format_code)
    vf = f"fps={fps},scale={width}:{height}:flags=fast_bilinear"
    if _is_interlaced(code):
        vf = f"field=type=top,{vf}"
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-f", "decklink", "-format_code", code,
        # 신호가 끊겼을 때 ffmpeg이 컬러바를 만들어 내면 블랙/프리즈로 오인되므로
        # 컬러바 자동 출력을 끄고 무신호로 잡히게 한다.
        "-draw_bars", "0", "-i", device,
        "-map", "0:v:0", "-vf", vf, "-r", str(fps),
        "-pix_fmt", "bgr24", "-c:v", "rawvideo",
        "-map", "0:a:0?", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2",
        "-f", "nut", "pipe:1",
    ]


class DeckLinkLive:
    """채널 1개 = ffmpeg 1개. NUT 파이프를 PyAV로 읽어 영상/오디오 콜백을 부른다."""

    def __init__(self, device: str, format_code: str, on_video: Callable[[np.ndarray], None],
                 on_audio: Callable[[np.ndarray], None], width: int = 640, height: int = 360,
                 fps: float = 15.0, ffmpeg_path: str = "") -> None:
        self.device = device
        self.format_code = format_code
        self.on_video = on_video
        self.on_audio = on_audio
        self.width = width
        self.height = height
        self.fps = fps
        self.ffmpeg = find_ffmpeg(ffmpeg_path)
        self.proc: Optional[subprocess.Popen] = None
        self.error = ""
        self.started = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> bool:
        if not self.ffmpeg:
            self.error = "FFmpeg 없음 — 설정에서 경로를 지정하세요"
            return False
        if not self.device:
            self.error = "DeckLink 장치 이름이 지정되지 않았습니다"
            return False
        cmd = build_live_cmd(self.ffmpeg, self.device, self.format_code,
                             self.width, self.height, self.fps)
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         bufsize=0, **spawn_kwargs())
        except Exception as exc:  # noqa: BLE001
            self.error = f"ffmpeg 실행 실패: {exc}"
            return False
        self.started = True
        self._thread = threading.Thread(target=self._run, name="decklink-reader", daemon=True)
        self._thread.start()
        threading.Thread(target=self._drain_stderr, daemon=True).start()
        return True

    def _drain_stderr(self) -> None:
        if not self.proc or not self.proc.stderr:
            return
        try:
            for raw in iter(self.proc.stderr.readline, b""):
                line = raw.decode("utf-8", "ignore").strip()
                if line:
                    self.error = line[:200]
        except Exception:
            pass

    def _run(self) -> None:
        try:
            import av
        except Exception as exc:  # noqa: BLE001
            self.error = f"PyAV 없음: {exc}"
            return
        try:
            with av.open(self.proc.stdout, format="nut") as container:
                for packet in container.demux():
                    if self._stop.is_set():
                        break
                    if packet.stream.type == "video":
                        for frame in packet.decode():
                            img = frame.to_ndarray(format="bgr24")
                            self.on_video(np.ascontiguousarray(img))
                    elif packet.stream.type == "audio":
                        for frame in packet.decode():
                            arr = frame.to_ndarray()
                            if arr.ndim == 1:
                                arr = np.stack([arr, arr], axis=0)
                            block = np.ascontiguousarray(arr.T.astype(np.float32) / 32768.0)
                            self.on_audio(block)
        except Exception as exc:  # noqa: BLE001
            if not self._stop.is_set():
                self.error = f"수신 중단: {exc}"[:200]
        finally:
            self.started = False

    def stop(self) -> None:
        self._stop.set()
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        except Exception:
            pass
        self.started = False

    def alive(self) -> bool:
        return self.started and self.proc is not None and self.proc.poll() is None


def console_probe() -> int:
    """`python -m sdi_monitor.decklink` — 장치·포맷을 콘솔에서 확인."""
    info = list_devices()
    print("FFmpeg:", info.get("ffmpeg") or "없음")
    if not info["ok"]:
        print("장치 검색 실패:", info.get("error"))
        return 1
    for d in info["devices"]:
        print(f"  {d['index']}) {d['name']}")
        fmts = list_formats(d["name"])["formats"]
        print("     포맷:", ", ".join(f["label"] for f in fmts[:8]))
    return 0


if __name__ == "__main__":
    sys.exit(console_probe())
