"""GPU 하드웨어 가속 자동 감지 — 있으면 쓰고, 없으면 조용히 CPU로 돌아간다 (v1.1.17).

왜 필요한가

  8채널을 CPU로만 디코딩하면 코어가 꽉 차고 팬이 돌아간다. 맥미니(M 시리즈)에는
  VideoToolbox가, 윈도우 PC에는 NVIDIA CUDA·Intel QSV·D3D11VA가 늘 들어 있는데도
  지금까지는 그 사실을 확인하지 않고 CPU로만 디코딩했다.

어떻게 감지하나 (쇼츠메이커와 같은 방식)

  1. 앱 내장/시스템 `ffmpeg -hwaccels`로 이 빌드가 아는 가속 목록을 읽는다.
  2. 운영체제에 맞는 후보를 **우선순위대로** 고른다
     (macOS: videotoolbox / Windows: cuda → d3d11va → qsv → dxva2 / Linux: cuda → vaapi).
  3. 목록에 있다고 믿지 않고 **실제로 한 번 디코딩해 본다** — 시험 영상(샘플 mp4 또는
     lavfi 테스트 패턴)을 `-hwaccel <후보> -f null -`로 풀어 보고, 종료 코드가 0일 때만
     '검증됨'으로 인정한다. (드라이버는 있는데 실제로는 실패하는 경우가 흔하다.)
  4. 실패하면 그 후보는 버리고 다음 후보로, 전부 실패하면 **CPU**로 조용히 돌아간다.

  감지 결과는 프로세스 안에서 캐시하고, 앱 데이터 폴더의 `gpu.json`에도 남겨
  다음 실행 때 프로브(수백 ms~2초)를 다시 하지 않는다.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

IS_WINDOWS = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

PLATFORM = "windows" if IS_WINDOWS else ("macos" if IS_MAC else "linux")

# 후보 이름 → 화면에 보여 줄 이름, ffmpeg 입력 인자, 이 OS에서 쓸지
BACKENDS: dict[str, dict] = {
    "videotoolbox": {"label": "VideoToolbox", "args": ["-hwaccel", "videotoolbox"],
                     "platforms": ("macos",)},
    "cuda": {"label": "CUDA (NVIDIA)", "args": ["-hwaccel", "cuda"],
             "platforms": ("windows", "linux")},
    "d3d11va": {"label": "D3D11VA", "args": ["-hwaccel", "d3d11va"],
                "platforms": ("windows",)},
    "qsv": {"label": "Intel QSV", "args": ["-hwaccel", "qsv"],
            "platforms": ("windows", "linux")},
    "dxva2": {"label": "DXVA2", "args": ["-hwaccel", "dxva2"],
              "platforms": ("windows",)},
    "vaapi": {"label": "VAAPI", "args": ["-hwaccel", "vaapi"],
              "platforms": ("linux",)},
}

# OS별 우선순위 — 윈도우는 외장 GPU(NVIDIA)를 가장 먼저 본다.
PRIORITY = {
    "macos": ["videotoolbox"],
    "windows": ["cuda", "d3d11va", "qsv", "dxva2"],
    "linux": ["cuda", "vaapi", "qsv"],
}

CPU_LABEL = "CPU"
CACHE_TTL = 6 * 3600.0            # 프로세스 캐시(초)
DISK_TTL = 7 * 24 * 3600.0        # gpu.json 유효 기간(초)

_CACHE: dict[str, tuple[float, dict]] = {}


# ---------------------------------------------------------------- 순수 함수
def parse_hwaccels(text: str) -> list[str]:
    """`ffmpeg -hwaccels` 출력 → 가속 이름 목록.

    출력은 보통 `Hardware acceleration methods:` 다음 줄부터 한 줄에 하나씩 온다.
    버전·빌드에 따라 앞머리에 다른 안내가 붙기도 하므로, 아는 이름만 골라 낸다.
    """
    known = set(BACKENDS) | {"vulkan", "opencl", "drm", "mediacodec", "amf",
                             "cuvid", "nvdec", "v4l2m2m", "rkmpp"}
    out: list[str] = []
    for raw in (text or "").splitlines():
        name = raw.strip().lower()
        if not name or " " in name:
            continue
        if name in known and name not in out:
            out.append(name)
    return out


def choose_backend(available: list[str], platform: str = PLATFORM,
                   nvidia: bool = False) -> Optional[str]:
    """쓸 수 있는 가속 목록 → 이 OS에서 가장 먼저 쓸 후보(없으면 None).

    윈도우에서 NVIDIA 카드가 확인되면 `cuda`를 먼저 쓴다(외장 GPU 우선).
    `nvidia=False`여도 cuda가 실제 디코딩에 성공하면 그대로 쓴다 — 확인은 프로브가 한다.
    """
    have = {str(a).lower() for a in (available or [])}
    order = list(PRIORITY.get(platform, []))
    if platform == "windows" and nvidia and "cuda" in order:
        order = ["cuda"] + [b for b in order if b != "cuda"]
    # 이 OS용이 아닌 후보는 쓰지 않는다(예: 맥에서 cuvid).
    for name in order:
        meta = BACKENDS.get(name) or {}
        if platform not in (meta.get("platforms") or ()):
            continue
        if name in have:
            return name
    return None


def label_for(backend: Optional[str]) -> str:
    """화면·점검에 쓰는 한 줄 — `GPU 자동 (VideoToolbox)` / `CPU`."""
    if not backend:
        return CPU_LABEL
    name = (BACKENDS.get(backend) or {}).get("label") or backend
    return f"GPU 자동 ({name})"


def input_args(backend: Optional[str]) -> list[str]:
    """ffmpeg 입력 앞에 끼울 인자 — CPU면 빈 목록."""
    if not backend:
        return []
    return list((BACKENDS.get(backend) or {}).get("args") or [])


def empty_result(detail: str = "") -> dict:
    """CPU로 확정한 결과 — 모든 열쇠말이 늘 같은 모양이어야 화면이 안 깨진다."""
    return {"backend": "", "decoder": "", "label": CPU_LABEL, "verified": False,
            "hwaccels": [], "encoders": [], "platform": PLATFORM,
            "ffmpeg": "", "nvidia": False, "detail": detail, "probed_ms": 0}


# ---------------------------------------------------------------- 프로브
def _run(cmd: list[str], timeout: float = 20.0) -> tuple[int, str, str]:
    from .sysenv import spawn_kwargs

    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           **spawn_kwargs())
    except Exception as exc:                                   # noqa: BLE001
        return 127, "", str(exc)[:200]
    return p.returncode, p.stdout or "", p.stderr or ""


def nvidia_present(timeout: float = 4.0) -> bool:
    """NVIDIA 카드가 있는지 — `nvidia-smi -L`이 목록을 내놓으면 있다.

    윈도우·리눅스에서 외장 GPU를 먼저 고르는 데 쓴다. 없으면 조용히 False.
    """
    if not (IS_WINDOWS or IS_LINUX):
        return False
    exe = shutil.which("nvidia-smi")
    if not exe:
        return False
    try:
        rc, out, _err = _run([exe, "-L"], timeout=timeout)
    except Exception:                                          # noqa: BLE001
        return False
    return rc == 0 and "GPU" in out.upper()


def _sample_video(ffmpeg: str) -> tuple[Optional[str], Optional[str]]:
    """프로브용 짧은 영상 — (경로, 임시 폴더). 샘플이 있으면 그대로 쓴다.

    샘플 mp4(앱에 늘 들어 있다)가 H.264라 실제 감시 소스와 가장 비슷하다.
    없으면 lavfi 테스트 패턴을 0.5초 만든다(이미지 없는 빌드 대비).
    """
    try:
        from .config import SAMPLES_DIR

        for cand in sorted(SAMPLES_DIR.glob("*.mp4")):
            return str(cand), None
    except Exception:                                          # noqa: BLE001
        pass
    tmpdir = tempfile.mkdtemp(prefix="sdi-gpu-")
    out = os.path.join(tmpdir, "probe.mp4")
    rc, _o, _e = _run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                       "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=10",
                       "-frames:v", "10", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                       out], timeout=25.0)
    if rc == 0 and os.path.isfile(out) and os.path.getsize(out) > 0:
        return out, tmpdir
    shutil.rmtree(tmpdir, ignore_errors=True)
    return None, None


def probe_decode(ffmpeg: str, backend: str, sample: str) -> tuple[bool, str]:
    """후보 가속으로 실제 디코딩을 한 번 해 본다 — (성공, 이유).

    `-f null -`은 결과를 버리므로 디코딩만 확인한다(가장 싸고 확실한 방법).
    """
    args = input_args(backend)
    rc, _out, err = _run([ffmpeg, "-hide_banner", "-loglevel", "error", *args,
                          "-i", sample, "-frames:v", "5", "-f", "null", "-"],
                         timeout=30.0)
    if rc == 0:
        return True, ""
    line = (err or "").strip().splitlines()
    return False, (line[-1] if line else f"ffmpeg 종료 코드 {rc}")[:200]


def _encoders(ffmpeg: str) -> list[str]:
    """이 빌드가 가진 하드웨어 인코더 이름 — 화면 안내용(없어도 동작에 지장 없음)."""
    rc, out, _err = _run([ffmpeg, "-hide_banner", "-loglevel", "quiet", "-encoders"],
                         timeout=15.0)
    if rc != 0:
        return []
    found = []
    for line in out.splitlines():
        for key in ("videotoolbox", "nvenc", "qsv", "amf", "vaapi", "mediafoundation"):
            if key in line and "h264" in line:
                parts = line.split()
                if len(parts) > 1 and parts[1] not in found:
                    found.append(parts[1])
    return found[:6]


def _cache_file() -> Optional[Path]:
    try:
        from .config import STORAGE

        return Path(STORAGE.root) / "gpu.json"
    except Exception:                                          # noqa: BLE001
        return None


def _read_disk(path: str) -> Optional[dict]:
    f = _cache_file()
    if f is None or not f.is_file():
        return None
    try:
        data = json.loads(f.read_text("utf-8"))
    except Exception:                                          # noqa: BLE001
        return None
    if not isinstance(data, dict):
        return None
    if data.get("ffmpeg") != path or data.get("platform") != PLATFORM:
        return None
    if time.time() - float(data.get("ts") or 0) > DISK_TTL:
        return None
    res = data.get("result")
    return res if isinstance(res, dict) else None


def _write_disk(path: str, result: dict) -> None:
    f = _cache_file()
    if f is None:
        return
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"ffmpeg": path, "platform": PLATFORM,
                                 "ts": time.time(), "result": result},
                                ensure_ascii=False), "utf-8")
    except Exception:                                          # noqa: BLE001
        pass


def detect(ffmpeg: Optional[str] = None, refresh: bool = False,
           probe: bool = True) -> dict:
    """GPU 가속 감지 — 검증된 후보 하나를 고르고, 없으면 CPU.

    `probe=False`면 `-hwaccels` 목록만 보고 고른다(시험이 느려질 때).
    결과는 프로세스 캐시 → 디스크 캐시 → 실제 프로브 순으로 빠르게 돌려준다.
    """
    if not ffmpeg:
        try:
            from .sysenv import find_ffmpeg

            ffmpeg = find_ffmpeg()
        except Exception:                                      # noqa: BLE001
            ffmpeg = None
    if not ffmpeg:
        return empty_result("FFmpeg를 찾지 못해 가속을 확인할 수 없습니다")

    key = f"{ffmpeg}|{int(probe)}"
    if not refresh:
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return dict(hit[1])
        disk = _read_disk(ffmpeg)
        if disk is not None:
            _CACHE[key] = (time.time(), disk)
            return dict(disk)

    started = time.time()
    rc, out, _err = _run([ffmpeg, "-hide_banner", "-hwaccels"], timeout=15.0)
    if rc != 0:
        res = empty_result("이 FFmpeg는 가속 목록(-hwaccels)을 알려 주지 않습니다")
        res["ffmpeg"] = ffmpeg
        _CACHE[key] = (time.time(), res)
        return dict(res)

    hwaccels = parse_hwaccels(out)
    nv = nvidia_present() if PLATFORM in ("windows", "linux") else False
    backend = choose_backend(hwaccels, PLATFORM, nvidia=nv)

    detail = ""
    verified = False
    if backend and probe:
        sample, tmpdir = _sample_video(ffmpeg)
        try:
            if sample:
                verified, why = probe_decode(ffmpeg, backend, sample)
                if not verified:
                    detail = f"{label_for(backend)} 디코딩 시험 실패 — CPU로 돕니다 ({why})"
                    backend = ""
        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)
    elif backend and not probe:
        # 프로브를 건너뛰는 경우(시험)는 '목록에 있음'까지만 인정한다.
        verified = True

    if backend:
        res = {"backend": backend, "decoder": "", "label": label_for(backend),
               "verified": bool(verified), "hwaccels": hwaccels,
               "encoders": _encoders(ffmpeg), "platform": PLATFORM,
               "ffmpeg": ffmpeg, "nvidia": nv, "detail": detail,
               "probed_ms": int((time.time() - started) * 1000)}
    else:
        res = empty_result(detail or ("이 컴퓨터에서 쓸 수 있는 가속을 찾지 못했습니다"
                                      if not hwaccels else ""))
        res.update({"hwaccels": hwaccels, "encoders": [], "ffmpeg": ffmpeg,
                    "nvidia": nv, "probed_ms": int((time.time() - started) * 1000)})
    _CACHE[key] = (time.time(), res)
    _write_disk(ffmpeg, res)
    return dict(res)


def summary(ffmpeg: Optional[str] = None) -> dict:
    """화면·점검용 요약 — 감지 결과에서 필요한 것만."""
    r = detect(ffmpeg)
    return {"backend": r.get("backend", ""), "label": r.get("label", CPU_LABEL),
            "verified": bool(r.get("verified")), "hwaccels": list(r.get("hwaccels") or []),
            "encoders": list(r.get("encoders") or []), "platform": r.get("platform", PLATFORM),
            "nvidia": bool(r.get("nvidia")), "detail": r.get("detail", ""),
            "ffmpeg": r.get("ffmpeg", "")}


def clear_cache() -> None:
    """캐시 비우기 — 화면의 [다시 확인]이나 시험이 쓴다."""
    _CACHE.clear()
    f = _cache_file()
    try:
        if f and f.is_file():
            f.unlink()
    except Exception:                                          # noqa: BLE001
        pass
