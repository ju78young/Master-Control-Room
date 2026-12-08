"""v1.1.3 부하 실측 — 화질·부하 모드(low/medium/high)에서 프레임당 처리·전송 비용을 잰다.

    python3 tools/bench_v113.py [--video 경로]

1080p 60fps 원본을 8채널에 넣는 조건을 기준으로 잰다. 측정 항목

  · 디코딩: cap.read()(색변환·복사 포함) / cap.grab()(디코딩만)
  · 프레임 처리: 프리뷰 축소 + JPEG 인코딩 + 화면 분석(블록 깨짐 포함)
  · 채널당·8채널 초당 CPU 추정과 JPEG 전송량

결과는 표로 출력한다(릴리즈 노트·보고서에 쓰는 수치).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("SDI_MONITOR_HOME", tempfile.mkdtemp(prefix="bench113_home_"))
os.environ.setdefault("SDI_MONITOR_RUNTIME", tempfile.mkdtemp(prefix="bench113_rt_"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from sdi_monitor.channel import ChannelWorker  # noqa: E402
from sdi_monitor.config import PREVIEW_PROFILE_ORDER, Config  # noqa: E402


def make_1080p60(path: Path, sec: float = 5.0) -> bool:
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return False
    cmd = [exe, "-y", "-f", "lavfi", "-i", f"testsrc2=size=1920x1080:rate=60:duration={sec}",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)]
    try:
        subprocess.run(cmd, capture_output=True, timeout=600, check=True)
    except Exception:
        return False
    return path.exists()


def time_reads(path: Path, n: int = 60, skip: int = 0) -> dict:
    """decode(색변환 포함) / grab(디코딩만) 실측."""
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return {}
    out = {}
    t0 = time.process_time()
    ok = 0
    for _ in range(n):
        if cap.read()[0]:
            ok += 1
    t_read = (time.process_time() - t0) / max(ok, 1)
    out["read_ms"] = t_read * 1000
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    t0 = time.process_time()
    g = 0
    for _ in range(n):
        if cap.grab():
            g += 1
    t_grab = (time.process_time() - t0) / max(g, 1)
    out["grab_ms"] = t_grab * 1000
    out["fps_read"] = 1.0 / t_read if t_read else 0.0
    cap.release()
    return out


def time_process(cfg: Config, profile: str, frame: np.ndarray, n: int = 40) -> dict:
    """프리뷰 축소 + JPEG + 분석의 프레임당 비용(CPU 시간)."""
    cfg.set_preview_profile(profile)
    w = ChannelWorker(cfg.channel(1), cfg)
    w.fps = 60.0
    ts = time.time()
    w._process(frame, ts)                      # 워밍업(링버퍼·분석기 초기화)
    t0 = time.process_time()
    enc = 0
    for i in range(n):
        ts += 0.05
        w._process(frame, ts)
        enc = len(w.jpeg or b"")
    cpu = time.process_time() - t0
    hw = cv2.imdecode(np.frombuffer(w.jpeg or b"", np.uint8), cv2.IMREAD_COLOR)
    return {"process_ms": cpu / n * 1000, "jpeg_bytes": enc,
            "jpeg_hw": (int(hw.shape[0]), int(hw.shape[1])) if hw is not None else (0, 0),
            "skip": w._skip_frames()}


def baseline_v112(path: Path, fps: float = 60.0, jpeg_fps: float = 7.0,
                  analyze_fps: float = 5.0, n_frames: int = 120) -> dict:
    """v1.1.2 방식(모든 프레임 디코딩·1080p JPEG·원본 분석)의 초당 CPU를 같은 방법으로 잰다."""
    from sdi_monitor.analysis import FrameAnalyzer, Rules
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return {}
    analyzer = FrameAnalyzer(Rules())
    t0 = time.process_time()
    frames = 0
    last_jpeg = -1.0
    last_an = -1.0
    while frames < n_frames:
        ok, f = cap.read()
        if not ok:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            continue
        frames += 1
        t = frames / fps
        if t - last_jpeg >= 1.0 / jpeg_fps:
            cv2.imencode(".jpg", f, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
            last_jpeg = t
        if t - last_an >= 1.0 / analyze_fps:
            analyzer.update(f, t)
            last_an = t
    cpu = (time.process_time() - t0) / frames * fps * 1000      # 초당 ms
    cap.release()
    return {"cpu_ms_per_ch_s": cpu}


def main() -> int:
    video = Path(sys.argv[sys.argv.index("--video") + 1]) if "--video" in sys.argv else None
    tmpdir = Path(tempfile.mkdtemp(prefix="bench113_"))
    if video is None or not video.exists():
        video = tmpdir / "hd1080p60.mp4"
        print("1080p 60fps 시험 영상 만드는 중…")
        if not make_1080p60(video):
            print("ffmpeg로 시험 영상을 만들지 못했습니다")
            return 1
    cfg = Config()

    rd = time_reads(video)
    print(f"\n원본: {video}  ({video.stat().st_size / 1e6:.1f} MB)")
    print(f"디코딩 read(): {rd.get('read_ms', 0):.2f} ms/프레임 "
          f"({rd.get('fps_read', 0):.0f} fps 한 채널) · grab(): {rd.get('grab_ms', 0):.2f} ms/프레임")

    cap = cv2.VideoCapture(str(video))
    ok, frame = cap.read()
    cap.release()
    if not ok:
        print("프레임을 읽지 못했습니다")
        return 1
    h, w = frame.shape[:2]

    rows = []
    for prof in PREVIEW_PROFILE_ORDER:
        r = time_process(cfg, prof, frame)
        target = {"low": 15, "medium": 20, "high": 30}[prof]
        skip = r["skip"]
        per_sec = (skip * rd.get("grab_ms", 0) + rd.get("read_ms", 0) + r["process_ms"]) * target
        rows.append({**r, "profile": prof, "target_fps": target,
                     "cpu_ms_per_ch_s": per_sec,
                     "jpeg_hw": r["jpeg_hw"]})

    print(f"\n프레임 {w}×{h} · 채널당 초당 부하(디코딩 포함 추정)")
    print(f"{'모드':<7}{'프리뷰':<12}{'프레임당 처리':>12}{'건너뜀':>7}"
          f"{'초당 CPU(1ch)':>14}{'8ch':>9}{'JPEG':>9}{'8ch 전송량':>12}")
    for r in rows:
        jpeg_kb = r["jpeg_bytes"] / 1024
        bw = jpeg_kb * r["target_fps"] * 8 / 1024      # MB/s
        print(f"{r['profile']:<7}{str(r['jpeg_hw'][1]) + '×' + str(r['jpeg_hw'][0]):<12}"
              f"{r['process_ms']:>10.2f} ms{r['skip']:>7}{r['cpu_ms_per_ch_s']:>11.0f} ms"
              f"{r['cpu_ms_per_ch_s'] * 8 / 10:>8.0f}%{jpeg_kb:>8.1f}K{bw:>10.1f} MB/s")

    print("\n(초당 CPU = 채널 하나가 1초에 쓰는 CPU 시간 — 8ch는 코어 1개 대비 %)")
    print("(전송량 = 브라우저로 보내는 JPEG 8채널 합계, 사내망 1Gbps 기준 12.5%가 1Gbps)")

    base = baseline_v112(video)
    if base:
        b8 = base["cpu_ms_per_ch_s"] * 8 / 10
        low8 = rows[0]["cpu_ms_per_ch_s"] * 8 / 10
        print(f"\nv1.1.2 방식(모든 프레임 디코딩 · 1080p JPEG 7fps): "
              f"{base['cpu_ms_per_ch_s']:.0f} ms/ch/초 · 8ch {b8:.0f}%")
        print(f"v1.1.3 저부하(480p 15fps · 4프레임 중 1장): "
              f"{rows[0]['cpu_ms_per_ch_s']:.0f} ms/ch/초 · 8ch {low8:.0f}% "
              f"→ {(1 - low8 / b8) * 100:.0f}% 감소" if b8 else "")
    Path("/tmp/bench_v113.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                            encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
