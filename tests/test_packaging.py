"""묶음 실행(.exe·.app) 경로 시험 — 설치해도 데이터가 읽기 전용 폴더로 가지 않는지.

PyInstaller로 묶으면 `__file__`이 임시 폴더(_MEIPASS)를 가리키므로, 자원은 그곳에서
찾고 데이터(runtime)는 사용자가 쓸 수 있는 폴더로 가야 한다. 이 시험은 그 분기를
sys.frozen을 흉내 내 확인한다.
"""
from __future__ import annotations

import sys

import pytest

from sdi_monitor import config


def _freeze(monkeypatch, tmp_path, exe_name="SDI_Monitor.exe"):
    meipass = tmp_path / "_internal"
    meipass.mkdir(parents=True, exist_ok=True)
    exe = tmp_path / exe_name
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr(sys, "executable", str(exe), raising=False)
    return meipass, exe


def test_bundle_dir_uses_meipass_when_frozen(monkeypatch, tmp_path):
    meipass, _ = _freeze(monkeypatch, tmp_path)
    assert config._bundle_dir() == meipass


def test_frozen_runtime_avoids_bundle_folder(monkeypatch, tmp_path):
    meipass, exe = _freeze(monkeypatch, tmp_path)
    monkeypatch.delenv("SDI_MONITOR_RUNTIME", raising=False)
    cands = config.runtime_candidates()
    assert cands, "후보가 비어 있으면 안 된다"
    # 번들 내부(_MEIPASS)를 데이터 폴더로 쓰면 .app·Program Files에서 읽기 전용이 된다.
    assert all(meipass not in c.parents and c != meipass for c in cands)
    if not config._IS_MAC:
        assert cands[0] == exe.resolve().parent / "SDI_Monitor_Data"


def test_runtime_env_override_comes_first(monkeypatch, tmp_path):
    _freeze(monkeypatch, tmp_path)
    target = tmp_path / "custom_runtime"
    monkeypatch.setenv("SDI_MONITOR_RUNTIME", str(target))
    assert config.runtime_candidates()[0] == target


def test_source_run_keeps_repo_runtime(monkeypatch):
    monkeypatch.delenv("SDI_MONITOR_RUNTIME", raising=False)
    assert config.runtime_candidates()[0] == config.BASE_DIR / "runtime"


def test_runtime_dirs_created_and_writable():
    for folder in (config.RUNTIME_DIR, config.CLIP_DIR, config.SNAP_DIR,
                   config.GRAPH_DIR, config.LOG_DIR, config.INCIDENT_DIR,
                   config.REPORT_DIR):
        assert folder.is_dir(), folder
    assert config._writable(config.RUNTIME_DIR)


def test_self_check_passes_in_source_tree():
    from sdi_monitor.selfcheck import run_self_check
    assert run_self_check() == 0


def test_version_flag(monkeypatch, capsys):
    from sdi_monitor.__main__ import main
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert config.VERSION in out


def test_version_info_matches_config():
    """Windows 실행 파일 속성(packaging/windows/version_info.txt)이 VERSION과 같은지."""
    import re
    from sdi_monitor.config import VERSION
    txt = (config.BASE_DIR / "packaging" / "windows" / "version_info.txt").read_text(encoding="utf-8")
    short = tuple(int(x) for x in VERSION.split(".")[:3])
    assert f"filevers=({short[0]}, {short[1]}, {short[2]}, 0)" in txt
    assert f"StringStruct('ProductVersion', '{VERSION}')" in txt
    assert f"StringStruct('FileVersion', '{VERSION}')" in txt


def test_inno_setup_version_matches_config():
    from sdi_monitor.config import VERSION
    iss = (config.BASE_DIR / "packaging" / "windows" / "SDI_Monitor.iss").read_text(encoding="utf-8-sig")
    assert f'#define MyAppVersion "{VERSION}"' in iss
    assert "SDI_Monitor-Setup-v{#MyAppVersion}" in iss


def test_spec_collects_static_and_samples():
    spec = (config.BASE_DIR / "SDI_Monitor.spec").read_text(encoding="utf-8")
    for need in ("static", "samples", "yt_dlp", "collect_all(", "BUNDLE"):
        assert need in spec, need


def test_release_workflow_builds_both_platforms():
    import yaml
    wf = yaml.safe_load((config.BASE_DIR / ".github" / "workflows" / "release.yml")
                        .read_text(encoding="utf-8"))
    jobs = wf["jobs"]
    assert "windows" in jobs and "macos" in jobs
    assert "windows-latest" in jobs["windows"]["runs-on"]
    assert "macos-latest" in jobs["macos"]["runs-on"]
    triggers = wf.get("on") or wf.get(True) or {}
    assert "push" in triggers or "workflow_dispatch" in triggers
