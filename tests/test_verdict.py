"""상·하류 구간 판정 시험 (사용자 지정 계통 기준)."""
from sdi_monitor.verdict import chain_text, judge


def states(bad):
    return {ch: ("fault" if ch in bad else "ok") for ch in range(1, 9)}


def test_ch8_only_mux_output():
    v = judge(8, "프리즈", states({8}))
    assert "MUX OUT" in v.cause
    assert "온에어 영향 확인 필요" in v.note
    assert v.chain.startswith("이상 CH8")
    assert "정상 CH1~CH7" in v.chain


def test_ch6_only_loudness_main():
    v = judge(6, "무음", states({6}))
    assert "라우드니스 MAIN" in v.cause
    assert "SUB" in v.action


def test_ch4_vanc_main_compares_sub():
    v = judge(4, "자막 정지", states({4}))
    assert "VANC MAIN" in v.cause and "SUB" in v.action


def test_ch5_vanc_sub_is_spare():
    v = judge(5, "자막 정지", states({5}))
    assert "VANC SUB" in v.cause
    assert "예비" in v.note


def test_ch3_emer_spare_no_onair_effect():
    v = judge(3, "무신호", states({3}))
    assert "EMER" in v.cause
    assert "온에어 영향 없음" in v.note


def test_ch2_master_switch():
    v = judge(2, "블랙", states({2}))
    assert "Master SW" in v.cause
    assert "EMER OUT" in v.action


def test_ch1_receive():
    v = judge(1, "무신호", states({1}))
    assert "SBS NET" in v.cause


def test_vanc_pair_common_input():
    v = judge(4, "프리즈", states({4, 5}))
    assert "공통" in v.cause and "VANC" in v.cause


def test_audio_pair_common():
    v = judge(6, "무음", states({6, 7}))
    assert "공통" in v.cause and "오디오" in v.cause


def test_switch_pair_common():
    v = judge(2, "프리즈", states({2, 3}))
    assert "스위처" in v.cause and "공통" in v.cause


def test_multiple_scattered_fallback():
    v = judge(4, "프리즈", states({4, 8}))
    assert "복수 지점" in v.note
    assert "CH4" in v.chain and "CH8" in v.chain


def test_chain_text_ranges():
    st = states({6})
    assert chain_text(st) == "이상 CH6 / 정상 CH1~CH5·CH7~CH8"
