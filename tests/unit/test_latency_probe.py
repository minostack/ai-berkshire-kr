# -*- coding: utf-8 -*-
"""`tools/latency_probe.py` 순수 함수 테스트 — 네트워크 없이."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import latency_probe as lp  # noqa: E402


def _rec(code, hhmmss, price, vol, cum, n=46):
    f = [""] * n
    f[lp.F_CODE], f[lp.F_TIME], f[lp.F_PRICE] = code, hhmmss, str(price)
    f[lp.F_VOL], f[lp.F_CUMVOL] = str(vol), str(cum)
    return f


def test_parse_multi_record_frame():
    body = "^".join(_rec("005930", "093001", 70000, 10, 110)
                    + _rec("005930", "093002", 70100, 5, 115))
    kind, tr, recs = lp.parse_ws_frame(f"0|H0STCNT0|002|{body}")
    assert (kind, tr, len(recs)) == ("data", "H0STCNT0", 2)
    t = lp.tick_from_fields(recs[1], 0.0)
    assert (t["hhmmss"], t["price"], t["vol"], t["cumvol"]) == ("093002", 70100, 5, 115)


def test_parse_json_and_bad_frames():
    assert lp.parse_ws_frame('{"header":{"tr_id":"PINGPONG"}}')[0] == "json"
    assert lp.parse_ws_frame("0|H0STCNT0|002|a^b^c")[0] == "bad"
    assert lp.parse_ws_frame("1|H0STCNI0|001|xxx")[0] == "enc"


def test_bar_builder_ohlcv_lag_and_late_ticks():
    day = "20261123"
    b = lp.BarBuilder(day)
    base = lp.kst_epoch(day, "093000")
    ticks = [("093000", 100, 1, 1, base + 0.2),
             ("093030", 105, 2, 3, base + 30.3),
             ("093059", 98, 3, 6, base + 60.45),     # 봉 마감 0.45초 뒤 도착
             ("093100", 99, 4, 10, base + 60.5)]
    for hhmmss, px, vol, cum, recv in ticks:
        b.add({"code": "A", "hhmmss": hhmmss, "price": px, "vol": vol,
               "cumvol": cum, "recv": recv})
    bar = b.bars[("A", "0930")]
    assert (bar["open"], bar["high"], bar["low"], bar["close"], bar["volume"]) == \
        (100, 105, 98, 98, 6)
    assert b.late[("A", "0930")] == pytest.approx(0.45)
    assert ("A", "0931") not in b.late
    s = b.summary()
    assert s["bars_with_late_tick"] == 1
    assert s["field_check"] == {"cum_diff_match": 3, "cum_diff_mismatch": 0}
    assert s["recv_lag_sec"]["max"] == pytest.approx(1.45)


def test_percentiles_nearest_rank():
    s = lp.percentiles(range(1, 101))
    assert (s["p50"], s["p95"], s["p99"], s["max"]) == (50, 95, 99, 100)
    assert lp.percentiles([]) == {}


@pytest.mark.parametrize("price,unit", [(1999, 1), (2000, 5), (19990, 10),
                                        (49950, 50), (199900, 100), (499500, 500),
                                        (500000, 1000)])
def test_tick_size(price, unit):
    assert lp.tick_size(price) == unit


def test_floor_to_tick():
    assert lp.floor_to_tick(70000 * 0.95) == 66500
    assert lp.floor_to_tick(12345) == 12340


def test_compare_bars():
    mine = {"0930": (1, 2, 1, 2, 10), "0931": (2, 3, 2, 3, 5), "0932": (3, 3, 3, 3, 1)}
    ref = {"0930": (1, 2, 1, 2, 10), "0931": (2, 3, 2, 3, 6), "0933": (1, 1, 1, 1, 1)}
    r = lp.compare_bars(mine, ref)
    assert (r["compared"], r["mismatch"], r["only_mine"], r["only_ref"]) == \
        (2, 1, ["0932"], ["0933"])


def test_work_dir_rejects_data_folder(tmp_path):
    with pytest.raises(SystemExit):
        lp.resolve_work_dir(os.path.join(lp._BASE, "data", "silver"))
    with pytest.raises(SystemExit):
        lp.resolve_work_dir(os.path.join(lp._BASE, "data"))
    assert lp.resolve_work_dir(str(tmp_path)) == str(tmp_path)


def test_default_work_dir_is_outside_data(monkeypatch):
    monkeypatch.delenv("LATENCY_WORK_DIR", raising=False)
    path = lp.resolve_work_dir()
    assert path.endswith(os.path.join("work", "latency"))


def test_order_requires_confirm():
    with pytest.raises(SystemExit, match="--confirm"):
        lp.main(["order"])
