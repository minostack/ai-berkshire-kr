# -*- coding: utf-8 -*-
"""사전등록 HAMA2 — 지표·분할 매도·HAMA와의 일치."""

import os
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import hama_backtest as hb  # noqa: E402
import hama2_backtest as h2  # noqa: E402


def _groups(lengths, seed=0):
    rng = np.random.default_rng(seed)
    pos = np.concatenate([np.arange(n) for n in lengths])
    x = 10000 + np.cumsum(rng.normal(0, 20, len(pos)))
    return x, pos


@pytest.mark.parametrize("span", [9, 12, 26])
def test_group_ema_matches_pandas_ewm(span):
    x, pos = _groups([380, 50, 200])
    out = h2.group_ema(x, pos, span)
    gid = np.cumsum(pos == 0)
    ref = pd.Series(x).groupby(gid).transform(lambda s: s.ewm(span=span, adjust=False).mean()).values
    np.testing.assert_allclose(out, ref, rtol=1e-9)


def test_rsi_cutler_definition():
    x, pos = _groups([60, 30])
    out = h2.rsi_cutler(x, pos)
    assert np.isnan(out[:14]).all() and np.isnan(out[60:74]).all()
    for t in (14, 40, 59, 74, 89):
        g0 = t - pos[t]
        d = np.diff(x[g0:t + 1])[-14:]
        g, lo = d[d > 0].sum(), -d[d < 0].sum()
        assert out[t] == pytest.approx(100 * g / (g + lo))


def test_entry_filter_needs_34_bars_for_macd():
    x = np.linspace(100, 200, 40)            # 계속 상승 — RSI 100, MACD > 시그널
    pos = np.arange(40)
    ok = h2.entry_filter(x, pos)
    assert not ok[:h2.MACD_VALID_FROM].any() and ok[h2.MACD_VALID_FROM:].all()


def test_trades_v2_without_options_equals_hama():
    rng = np.random.default_rng(7)
    for _ in range(30):
        n = 380
        m = np.sort(rng.choice(np.arange(380), n - rng.integers(0, 60), replace=False))
        c = 50000 + np.cumsum(rng.normal(0, 60, len(m)))
        o = c + rng.normal(0, 20, len(m))
        h = np.maximum(o, c) + 10
        l = np.minimum(o, c) - 10
        pos = np.arange(len(m))
        golden, dead = hb.signals(o, h, l, c, pos)
        hac = (o + h + l + c) / 4
        ma5 = hb.group_sma(hac, pos, 5)
        old = hb.trades_of_group(m, o, c, golden, dead)
        new = h2.trades_v2(m, o, c, hac, ma5, golden, dead)
        assert [(a, b, x, y, k) for a, b, _, _, x, y, k in new] == old
        assert all(t[2] is None for t in new)


def test_trades_v2_partial_on_ma5_break_then_dead():
    m = np.arange(30, 45)
    o = np.arange(15, dtype=float) + 100
    hac = np.full(15, 10.0)
    ma5 = np.full(15, 5.0)
    hac[4] = 4.0                               # 4번 봉 마감에 MA5 이탈 → 5번 봉 시가 50%
    hac[6] = 4.0                               # 두 번째 이탈은 무시
    golden = np.zeros(15, bool)
    dead = np.zeros(15, bool)
    golden[0], dead[8] = True, True
    tr = h2.trades_v2(m, o, o, hac, ma5, golden, dead, partial=True)
    assert tr == [(31, 101.0, 35, 105.0, 39, 109.0, "dead")]
    hac[4] = 10.0
    hac[6] = 10.0
    hac[8] = 4.0                               # 데드와 같은 봉 이탈 → 전량만
    assert h2.trades_v2(m, o, o, hac, ma5, golden, dead, partial=True) == \
        [(31, 101.0, None, None, 39, 109.0, "dead")]


def test_trades_v2_filter_skips_golden():
    m = np.arange(30, 45)
    o = np.arange(15, dtype=float)
    golden = np.zeros(15, bool)
    dead = np.zeros(15, bool)
    golden[0], dead[3], golden[5], dead[9] = True, True, True, True
    allow = np.zeros(15, bool)
    allow[5] = True
    tr = h2.trades_v2(m, o, o, o, o, golden, dead, allow=allow)
    assert [(t[0], t[4]) for t in tr] == [(36, 40)]


def test_simulate_v2_equals_hama_without_partial():
    rng = np.random.default_rng(3)
    cands1, cands2 = [], []
    for k in range(25):
        em = int(rng.integers(30, 300))
        xm = em + int(rng.integers(1, 60))
        ep = float(rng.integers(5000, 300000))
        xp = ep * (1 + rng.normal(0, 0.003))
        cands1.append((k, f"C{k}", em, ep, xm, xp))
        cands2.append((k, f"C{k}", em, ep, None, None, xm, xp))
    c1, d1 = hb.simulate_day(10_000_000, cands1)
    c2, d2 = h2.simulate_day_v2(10_000_000, cands2)
    assert c2 == pytest.approx(c1)
    assert len(d1) == len(d2)


def test_simulate_v2_half_sale_quantities_and_cash():
    cands = [(0, "A", 31, 10000.0, 40, 10100.0, 50, 9900.0)]
    cash, done = h2.simulate_day_v2(10_000_000, cands, commission=0, tax=0, slip_ticks=0)
    # 200주 매수 → 100주 10,100 / 100주 9,900
    assert done[0][3] == 200 and done[0][7] is True
    assert cash == pytest.approx(10_000_000 + 100 * 100 - 100 * 100)
    one = [(0, "B", 31, 1_500_000.0, 40, 1_600_000.0, 50, 1_400_000.0)]   # 1주 → 분할 없음
    cash1, done1 = h2.simulate_day_v2(10_000_000, one, commission=0, tax=0, slip_ticks=0)
    assert done1[0][3] == 1 and done1[0][7] is False
    assert cash1 == pytest.approx(10_000_000 - 100_000)


def test_simulate_v2_half_proceeds_fund_entry_same_minute():
    cands = [(k, f"C{k}", 31, 10000.0, 40, 10000.0, 60, 10000.0) for k in range(5)]
    cands.append((9, "Z", 40, 10000.0, None, None, 60, 10000.0))
    cash, done = h2.simulate_day_v2(10_000_000, cands, commission=0, tax=0, slip_ticks=0)
    assert "Z" in {t[0] for t in done}
