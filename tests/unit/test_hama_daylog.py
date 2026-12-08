# -*- coding: utf-8 -*-
"""특정일 매매 내역 조회 — 체결 기록이 결과를 바꾸지 않고, 거래 단위로 맞게 묶이는지."""

import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import hama2_backtest as h2  # noqa: E402
import hama_daylog as dl  # noqa: E402


def _cands():
    c = [(k, f"KRX:00000{k}", 31, 10000.0, 40, 10100.0, 50, 9900.0) for k in range(5)]
    c.append((9, "KRX:000009", 35, 10000.0, None, None, 60, 10000.0))   # 현금 부족
    return c


def test_log_does_not_change_result():
    c = _cands()
    kw = dict(commission=0, tax=0, slip_ticks=0)      # 5종목 × 200만원 = 현금 전부
    a = h2.simulate_day_v2(10_000_000, c, **kw)
    log = []
    b = h2.simulate_day_v2(10_000_000, c, log=log, **kw)
    assert h2.simulate_day_v2(10_000_000, c) == h2.simulate_day_v2(10_000_000, c, log=[])
    assert a[0] == pytest.approx(b[0]) and a[1] == b[1]
    assert [e["action"] for e in log].count("매수") == 5
    assert [e["action"] for e in log].count("미진입") == 1


def test_build_trades_groups_legs_and_pnl():
    c = _cands()
    log = []
    cash, done = h2.simulate_day_v2(10_000_000, c, commission=0, tax=0, slip_ticks=0, log=log)
    trades, skipped = dl.build_trades(c, log)
    assert len(trades) == 5 and len(skipped) == 1 and skipped[0]["code"] == "KRX:000009"
    r = trades[0][1]
    assert (r["qty"], r["half_qty"], r["exit_qty"]) == (200, 100, 100)
    assert r["pnl"] == pytest.approx(0.0)        # +100원×100주 −100원×100주
    assert sum(t[1]["pnl"] for t in trades) == pytest.approx(cash - 10_000_000)


def test_clock_and_shifted_day():
    assert dl.clock(date(2026, 3, 12), 75) == "10:15"
    assert dl.clock(date(2026, 11, 19), 0) == "10:00"     # 수능일 1시간 이동
    assert dl.clock(date(2026, 3, 12), None) == ""
