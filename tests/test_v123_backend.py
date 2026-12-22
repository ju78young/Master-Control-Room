"""v1.2.3 시험 — 백엔드 수정(외부 AI 지적 6건 중 1·6번).

1) 장애 이력 동시 저장(_save_incidents): 락 밖 고정 `.tmp` 충돌·옛 스냅샷 덮어쓰기·예외 삼킴
6) 클립 개수 캐시(_count_clips): time.time()·오류를 0으로 캐싱·생성/삭제/폴더 변경 시 무효화 없음
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import engine as engine_mod
from sdi_monitor import server as srvmod
from sdi_monitor.config import STORAGE, Config, set_data_dir
from sdi_monitor.engine import MonitorEngine
from sdi_monitor.server import create_app

def _invalidate_clips_cache():
    fn = getattr(srvmod, "_invalidate_clips_cache", None)
    if fn:
        fn()
    else:                         # 고치기 전 코드에서도 이 시험이 실제 동작으로 실패하도록
        srvmod._CLIPS_CACHE.update({"key": "", "at": 0.0, "n": 0})


def _count_clips():
    return srvmod._count_clips()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("SDI_MONITOR_HOME", str(tmp_path / "home"))
    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    try:
        yield tmp_path / "data"
    finally:
        STORAGE.set_root(old)


# ---------------------------------------------------------------- 1) 이력 동시 저장
def _inc(inc_id: str) -> dict:
    return {"id": inc_id, "ch": 1, "badge": "CH1", "title": "PGM", "type": "black",
            "label": "블랙", "grade": 1, "started_at": "2026-12-22T10:00:00+0900",
            "status": "진행", "verdict": {"cause": "상류 무신호", "note": "", "action": ""},
            "issues": [{"type": "black", "label": "블랙", "grade": 1, "sec": 1.0}]}


def test_incident_save_serializes_and_never_overwrites_with_stale_snapshot(store, monkeypatch):
    """옛 스냅샷을 든 저장이 늦게 끝나 최신 이력을 덮어쓰면 안 된다."""
    eng = MonitorEngine(Config())
    eng.incidents = [_inc("OLD")]

    real_dumps = engine_mod.json.dumps
    a_in_dump = threading.Event()
    release_a = threading.Event()

    def fake_dumps(obj, *args, **kwargs):
        text = real_dumps(obj, *args, **kwargs)
        if isinstance(obj, list) and obj and isinstance(obj[0], dict) and obj[0].get("id") == "OLD":
            a_in_dump.set()
            assert release_a.wait(3.0), "첫 저장이 풀리지 않음"
        return text

    monkeypatch.setattr(engine_mod.json, "dumps", fake_dumps)

    t1 = threading.Thread(target=eng._save_incidents, daemon=True)
    t1.start()
    assert a_in_dump.wait(2.0), "첫 저장이 스냅샷 뒤에 멈추지 않음"

    eng.incidents = [_inc("NEW")]
    b_done = threading.Event()

    def save_b():
        eng._save_incidents()
        b_done.set()

    t2 = threading.Thread(target=save_b, daemon=True)
    t2.start()
    b_done.wait(0.4)          # 고치지 않은 코드는 여기서 바로 저장을 끝내 버린다
    release_a.set()
    t1.join(3.0)
    t2.join(3.0)
    assert not t1.is_alive() and not t2.is_alive()

    path = STORAGE.incidents / f"{eng._today}.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert [i["id"] for i in saved] == ["NEW"]


def test_incident_save_uses_unique_temp_and_retries(store, monkeypatch):
    """임시 파일 이름이 저장마다 달라야 하고, 교체가 잠깐 실패하면 다시 시도해야 한다."""
    eng = MonitorEngine(Config())
    eng.incidents = [_inc("A")]

    srcs: list[str] = []
    calls = {"n": 0}
    real_replace = os.replace

    def flaky_replace(src, dst):
        srcs.append(Path(src).name)
        calls["n"] += 1
        if calls["n"] <= 2:
            raise OSError("disk busy")
        return real_replace(src, dst)

    monkeypatch.setattr(engine_mod.os, "replace", flaky_replace)
    eng._save_incidents()
    path = STORAGE.incidents / f"{eng._today}.json"
    assert path.is_file(), "재시도 뒤 저장 파일이 있어야 한다"
    assert json.loads(path.read_text(encoding="utf-8"))[0]["id"] == "A"
    assert calls["n"] == 3, f"재시도 횟수 {calls['n']}"
    assert len(set(srcs)) == len(srcs), f"임시 파일 이름이 겹침: {srcs}"
    assert not [p for p in STORAGE.incidents.iterdir() if p.suffix == ".tmp"]

    # 두 번째 저장도 다른 임시 파일 이름을 쓴다
    eng.incidents.append(_inc("B"))
    calls["n"] = 1                      # 이번엔 한 번에 성공
    eng._save_incidents()
    assert len(set(srcs)) == len(srcs), f"임시 파일 이름이 겹침: {srcs}"


def test_incident_save_logs_failure_after_retries(store, monkeypatch):
    eng = MonitorEngine(Config())
    eng.incidents = [_inc("A")]

    def always_fail(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(engine_mod.os, "replace", always_fail)
    events = STORAGE.logs / "events.jsonl"
    events.unlink(missing_ok=True)
    eng._save_incidents()
    lines = events.read_text(encoding="utf-8").splitlines() if events.exists() else []
    assert any("incidents_save_error" in line for line in lines), lines
    assert not [p for p in STORAGE.incidents.iterdir() if p.suffix == ".tmp"]


# ---------------------------------------------------------------- 6) 클립 개수 캐시
def test_count_clips_uses_monotonic_clock(store, monkeypatch):
    _invalidate_clips_cache()
    monkeypatch.setattr(srvmod.time, "time",
                        lambda: (_ for _ in ()).throw(AssertionError("time.time을 쓰면 안 된다")))
    assert _count_clips() == 0


def test_count_clips_does_not_cache_errors(store, monkeypatch):
    _invalidate_clips_cache()
    (STORAGE.clips / "a.mp4").write_bytes(b"x")
    real_scandir = os.scandir

    def boom(path):
        raise OSError("disk gone")

    monkeypatch.setattr(srvmod.os, "scandir", boom)
    assert _count_clips() == 0        # 오류는 일단 0으로 보여도
    monkeypatch.setattr(srvmod.os, "scandir", real_scandir)
    (STORAGE.clips / "b.mp4").write_bytes(b"x")
    assert _count_clips() == 2        # 오류를 0으로 캐시하지 않아 다음 호출은 바로 다시 센다


def test_count_clips_cache_ttl_follows_monotonic(store, monkeypatch):
    _invalidate_clips_cache()
    now = {"t": 500.0}
    monkeypatch.setattr(srvmod.time, "monotonic", lambda: now["t"])
    (STORAGE.clips / "a.mp4").write_bytes(b"x")
    assert _count_clips() == 1
    (STORAGE.clips / "b.mp4").write_bytes(b"x")
    now["t"] += 4.9
    assert _count_clips() == 1        # 5초 안에는 캐시
    now["t"] += 0.2
    assert _count_clips() == 2        # 5초가 지나면 다시 센다


def test_storage_api_change_invalidates_clip_cache(store, tmp_path):
    """POST /api/storage로 저장 폴더를 바꾸면 옛 캐시를 버리고 새 폴더를 바로 센다."""
    app = create_app(Config())
    client = TestClient(app)
    _invalidate_clips_cache()
    assert _count_clips() == 0
    new_root = tmp_path / "api-data"
    (new_root / "clips").mkdir(parents=True, exist_ok=True)
    (new_root / "clips" / "x.mp4").write_bytes(b"x")
    r = client.post("/api/storage", json={"path": str(new_root)})
    assert r.status_code == 200, r.text
    assert r.json()["storage"]["clips_count"] == 1
    assert _count_clips() == 1


def test_clip_create_cleanup_and_folder_change_invalidate_cache(store, tmp_path, monkeypatch):
    cfg = Config()
    app = create_app(cfg)
    eng = app.state.engine
    _invalidate_clips_cache()

    # 서버가 엔진의 클립 변경 알림을 캐시 무효화에 연결했다
    assert getattr(eng, "on_clips_changed", None) is getattr(srvmod, "_invalidate_clips_cache", None)
    assert getattr(srvmod, "_invalidate_clips_cache", None) is not None

    assert _count_clips() == 0        # 0으로 캐시
    # (1) 클립 생성 — _finish_clip이 실제로 클립 파일을 만든 직후 바로 새 개수
    class FakeRing:
        def between(self, t0, t1):
            return [(1.0, b"jpg")]

    class FakeWorker:
        ring = FakeRing()

        def audio_history(self, t0):
            return []

    eng.workers[1] = FakeWorker()
    eng.incidents = [{"id": "INC-V123", "ch": 1, "started_ts": time.time(),
                      "badge": "CH1", "title": "PGM", "label": "블랙", "grade": 1}]

    def fake_write_clip(frames, path, **kwargs):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 2000)
        return path

    monkeypatch.setattr(engine_mod, "write_clip", fake_write_clip)
    monkeypatch.setattr(engine_mod, "loudness_graph", lambda *a, **k: None)
    monkeypatch.setattr(eng, "_notify_evidence", lambda inc: None)
    eng._finish_clip("INC-V123")
    assert _count_clips() == 1

    # (2) 정리 — 오래된 클립을 지우면 바로 반영
    old_clip = STORAGE.clips / "old.mp4"
    old_clip.write_bytes(b"x")
    old_time = time.time() - 90 * 86400
    os.utime(old_clip, (old_time, old_time))
    _invalidate_clips_cache()
    assert _count_clips() == 2
    eng._cleanup()
    assert not old_clip.exists()
    assert _count_clips() == 1

    # (3) 저장 폴더 변경 — 새 폴더의 개수를 바로 센다
    new_root = tmp_path / "data2"
    new_clips = new_root / "clips"
    new_clips.mkdir(parents=True, exist_ok=True)
    for i in range(3):
        (new_clips / f"n{i}.mp4").write_bytes(b"x")
    assert _count_clips() == 1
    set_data_dir(str(new_root))
    _invalidate_clips_cache()
    assert _count_clips() == 3



