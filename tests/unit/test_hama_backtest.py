# -*- coding: utf-8 -*-
"""사전등록 HAMA 백테스트의 순수 함수 — 신호·매매 후보·포트폴리오."""

import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import hama_backtest as hb  # noqa: E402


def test_group_sma_resets_per_group():
    v = np.array([1, 2, 3, 4, 10, 20, 30], float)
    pos = np.array([0, 1, 2, 3, 0, 1, 2])
    out = hb.group_sma(v, pos, 3)
    assert np.isnan(out[:2]).all()
    assert out[2] == pytest.approx(2.0) and out[3] == pytest.approx(3.0)
    assert np.isnan(out[4:6]).all()                 # 새 그룹 — 앞 그룹 값을 섞지 않는다
    assert out[6] == pytest.approx(20.0)


def test_group_sma_matches_pandas_rolling():
    import pandas as pd
    rng = np.random.default_rng(1)
    v = rng.normal(100, 1, 300)
    pos = np.concatenate([np.arange(130), np.arange(170)])
    out = hb.group_sma(v, pos, 20)
    s = pd.Series(v)
    ref = pd.concat([s[:130].rolling(20).mean(), s[130:].rolling(20).mean()]).values
    np.testing.assert_allclose(out, ref, equal_nan=True)


def _series(closes):
    c = np.asarray(closes, float)
    return c, c, c, c, np.arange(len(c))


def test_signals_use_ohlc4_only_and_detect_cross():
    # 20봉 하락 뒤 급등 → 골든크로스 한 번
    closes = [100 - i * 0.1 for i in range(25)] + [110] * 5
    o, h, l, c, pos = _series(closes)
    golden, dead = hb.signals(o, h, l, c, pos)
    assert golden.sum() == 1 and dead.sum() == 0
    assert np.flatnonzero(golden)[0] == 25
    # HA 시가와 무관 — 같은 OHLC4를 주는 다른 OHLC 조합이면 같은 신호
    g2, _ = hb.signals(c + 1, c - 1, c, c, pos)
    assert (g2 == golden).all()


def test_trades_dead_cross_exit_next_open():
    m = np.arange(30, 60)                          # 09:30부터 연속
    o = np.arange(30, 60, dtype=float) + 1000
    c = o + 0.5
    golden = np.zeros(30, bool)
    dead = np.zeros(30, bool)
    golden[0], dead[5], golden[8], dead[12] = True, True, True, True
    tr = hb.trades_of_group(m, o, c, golden, dead)
    assert tr == [(31, 1031.0, 36, 1036.0, "dead"), (39, 1039.0, 43, 1043.0, "dead")]


def test_trades_signal_window_and_entry_gap():
    m = np.array([29, 30, 40, 41, 42])
    o = np.array([1, 2, 3, 4, 5], float)
    golden = np.array([True, True, False, False, False])
    dead = np.zeros(5, bool)
    # 09:29 신호는 창 밖, 09:30 신호의 다음 봉이 10분 뒤라 진입 안 함
    assert hb.trades_of_group(m, o, o, golden, dead) == []


def test_trades_forced_exit_at_1515():
    m = np.array([350, 351, 360, 374, 375, 376])
    o = np.array([10, 11, 12, 13, 14, 15], float)
    golden = np.array([True, False, False, False, False, False])
    dead = np.array([False, False, False, True, False, False])   # 15:14 데드 → 다음 봉이 15:15
    tr = hb.trades_of_group(m, o, o, golden, dead)
    assert tr == [(351, 11.0, 375, 14.0, "force")]
    dead[:] = False
    assert hb.trades_of_group(m, o, o, golden, dead) == [(351, 11.0, 375, 14.0, "force")]


def test_trades_last_bar_close_when_no_1515_bar():
    m = np.array([300, 301, 310])
    o = np.array([10, 11, 12], float)
    c = np.array([10.5, 11.5, 12.5])
    golden = np.array([True, False, False])
    assert hb.trades_of_group(m, o, c, golden, np.zeros(3, bool)) == \
        [(301, 11.0, 310, 12.5, "last")]


def test_simulate_day_caps_position_and_cash():
    # 1만원짜리 6종목이 같은 분에 진입 — 종목당 200만원, 현금 1천만원이면 5종목만
    cands = [(k, f"C{k}", 31, 10000.0, 60, 10000.0) for k in range(6)]
    cash, done = hb.simulate_day(10_000_000, cands, commission=0, tax=0, slip_ticks=0)
    assert len(done) == 5 and cash == pytest.approx(10_000_000)
    assert all(t[3] == 200 for t in done)
    assert {t[0] for t in done} == {f"C{k}" for k in range(5)}   # 우선순위 순


def test_simulate_day_exit_before_entry_same_minute_and_costs():
    cands = [(0, "A", 31, 10000.0, 40, 10100.0),
             (1, "B", 31, 10000.0, 50, 10000.0),
             (2, "C", 31, 10000.0, 50, 10000.0),
             (3, "D", 31, 10000.0, 50, 10000.0),
             (4, "E", 31, 10000.0, 50, 10000.0),
             (5, "F", 40, 10000.0, 50, 10000.0)]      # A 청산(40분) 현금으로 F 진입
    cash, done = hb.simulate_day(10_000_000, cands, commission=0, tax=0, slip_ticks=0)
    assert "F" in {t[0] for t in done}
    assert cash == pytest.approx(10_000_000 + 200 * 100)
    # 비용: 1호가(10,000원대 = 10원) 양쪽 + 수수료·세금
    cash2, done2 = hb.simulate_day(10_000_000, cands[:1])
    buy, sell = 10010.0, 10090.0
    qty = int(2_000_000 // (buy * (1 + hb.COMMISSION)))
    expect = 10_000_000 - qty * buy * (1 + hb.COMMISSION) \
        + qty * sell * (1 - hb.COMMISSION - hb.TAX)
    assert cash2 == pytest.approx(expect)


def test_hold_trade_rules():
    m = np.array([0, 30, 31, 200, 375, 379])
    o = np.array([1, 2, 3, 4, 5, 6], float)
    assert hb.hold_trade(m, o, o) == (31, 3.0, 375, 5.0, "force")


def test_populations_ranking():
    day, prev, prev2 = "D", "Y", "Z"
    D = {}
    for k, code in enumerate(["A", "B", "C"]):
        D[(code, prev2)] = {"close": 100, "volume": 10, "value": 1000, "c0929": 100, "vbase": 10}
        D[(code, prev)] = {"close": 100 + k * 5, "volume": 10 * (k + 1),
                           "value": 1000 * (3 - k), "c0929": 100, "vbase": 10}
        D[(code, day)] = {"close": 0, "volume": 0, "value": 0,
                          "c0929": (100 + k * 5) * (1 + 0.01 * (2 - k)), "vbase": 10}
    bmask = {("B", prev): (True, 2.0)}
    pops = hb.populations(day, prev, prev2, ["A", "B", "C"], D, bmask)
    assert min(pops["U0"], key=pops["U0"].get) == "A"           # 전일 거래대금 최대
    assert list(sorted(pops["P1"], key=pops["P1"].get)) == ["A", "B"]   # C는 0% 제외
    assert list(sorted(pops["P3"], key=pops["P3"].get)) == ["C", "B"]   # A는 0% 제외
    assert list(sorted(pops["P2"], key=pops["P2"].get)) == ["C", "B"]   # A는 상승 아님
    assert set(pops["P4"]) == {"B"}


def test_max_drawdown():
    assert hb.max_drawdown([100, 120, 90, 130]) == pytest.approx(-0.25)
