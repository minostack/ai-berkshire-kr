#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HAMA 매매 후보 중 수익 거래의 특징 — **탐색**(사전등록 아님).

원래 규칙(BASE = HAMA)의 매매 후보 하나하나에 **신호 시점(골든크로스 봉 마감)에 알 수 있는
특징**을 붙이고, 수익 거래(비용 포함 순수익 > 0)와 손실 거래를 비교한다. 자금 제약은 넣지 않는다
(거래 단위 — 포트폴리오 선택 효과 제거).

전반(발견, ~2026-04-30)에서 본 경향이 후반(확인, 2026-05-01~)에서도 같은 방향인지 함께 본다.
여기서 나온 조건은 **검증할 후보**이지 규칙이 아니다.

    python tools/hama_winners.py features    # → work/hama_backtest/winners_features.parquet
    python tools/hama_winners.py analyze     # → work/hama_backtest/winners_analysis.json + 화면 요약
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date

import numpy as np

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_BASE, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import hama_backtest as hb  # noqa: E402
import hama2_backtest as h2  # noqa: E402

FEAT_PATH = os.path.join(hb.WORK, "winners_features.parquet")
OUT_PATH = os.path.join(hb.WORK, "winners_analysis.json")
SPLIT = hb.HALF_SPLIT

FEATURES = {
    "tod": "신호 시각(09:00 기준 분)",
    "price": "신호 봉 종가(원)",
    "tick_bp": "호가단위 / 가격 (bp)",
    "ret_open": "당일 시가 대비 등락(%)",
    "gap": "시초 갭: 시가 / 전일 종가 − 1(%)",
    "ret_prev": "전일 종가 대비 등락(%)",
    "range20": "최근 20봉 평균 (고−저)/종가 (%)",
    "rvol_bar": "신호 봉 거래량 / 직전 20봉 평균",
    "value_cum": "당일 누적 거래대금(억원)",
    "vwap_dist": "VWAP 대비(%)",
    "ma20_dist": "HA 종가 / MA20 − 1 (%)",
    "ma20_slope": "MA20 5봉 변화율(%)",
    "rsi": "RSI(14)",
    "macd_hist": "MACD − 시그널 (가격 대비 bp)",
    "nth_cross": "그날 몇 번째 골든크로스",
    "prev_day_ret": "전일 등락률(%)",
}


def _lag_in_group(x, pos, n):
    out = np.full(len(x), np.nan)
    idx = np.flatnonzero(pos >= n)
    out[idx] = x[idx - n]
    return out


def cmd_features(args):
    import pandas as pd
    from cvd_obv.universe import flat_intervals, member_index

    r = json.load(open(sorted(
        (os.path.join(hb.OUT_DIR, f) for f in os.listdir(hb.OUT_DIR) if f.startswith("hama2-")),
        key=os.path.getmtime)[-1], encoding="utf-8"))
    test_days = {date.fromisoformat(d) for d in r["days"]}

    daily = pd.read_parquet(os.path.join(hb.WORK, "daily.parquet")).sort_values(["code", "d"])
    daily["prev_close"] = daily.groupby("code")["close"].shift(1)
    daily["prev2_close"] = daily.groupby("code")["close"].shift(2)
    pc = {(a, b): (c, e) for a, b, c, e in daily[["code", "d", "prev_close", "prev2_close"]]
          .itertuples(index=False)}
    iv = flat_intervals()
    mem_cache = {}

    rows = []
    for f in sorted(x for x in os.listdir(hb.CACHE) if x.startswith("bars_")):
        df = pd.read_parquet(os.path.join(hb.CACHE, f))
        t = df[df["m"] < hb.TRADE_END].sort_values(["code", "d", "m"]).reset_index(drop=True)
        key = t["code"].astype(str) + "|" + t["d"].astype(str)
        pos = t.groupby(key, sort=False).cumcount().values
        gid = np.cumsum(pos == 0) - 1
        o, h, l, c, v, m = (t[x].values.astype(float) for x in ("o", "h", "l", "c", "v", "m"))
        hac = (o + h + l + c) / 4.0
        ma20 = hb.group_sma(hac, pos, hb.MA_SLOW)
        golden, dead = hb.signals(o, h, l, c, pos)
        rng = (h - l) / c
        range20 = hb.group_sma(rng, pos, 20)
        vprev20 = hb.group_sma(v, pos, 20)
        vprev20 = _lag_in_group(vprev20, pos, 1)
        pv = pd.Series(c * v).groupby(gid).cumsum().values
        vv = pd.Series(v).groupby(gid).cumsum().values
        with np.errstate(divide="ignore", invalid="ignore"):
            vwap = np.where(vv > 0, pv / vv, np.nan)
        first_o = o[np.maximum.accumulate(np.where(pos == 0, np.arange(len(o)), 0))]
        rsi = h2.rsi_cutler(hac, pos)
        macd = h2.group_ema(hac, pos, h2.MACD_FAST) - h2.group_ema(hac, pos, h2.MACD_SLOW)
        sig = h2.group_ema(macd, pos, h2.MACD_SIG)
        ncross = pd.Series(golden.astype(int)).groupby(gid).cumsum().values
        ma20_l5 = _lag_in_group(ma20, pos, 5)

        starts = np.flatnonzero(pos == 0)
        ends = np.append(starts[1:], len(t))
        codes, days = t["code"].values, t["d"].values
        for a, b in zip(starts, ends):
            day = days[a]
            if day not in test_days or not golden[a:b].any():
                continue
            code = codes[a]
            mk = (code, day)
            if mk not in mem_cache:
                mem_cache[mk] = member_index(iv[code], day) if code in iv else None
            idx_name = mem_cache[mk]
            if not idx_name:
                continue
            prev_close, prev2 = pc.get((code, day), (np.nan, np.nan))
            mm = m[a:b].astype(int)
            for tr in hb.trades_of_group(mm, o[a:b], c[a:b], golden[a:b], dead[a:b]):
                em, ep, xm, xp, kind = tr
                e = a + int(np.flatnonzero(mm == em)[0])
                i = e - 1                                   # 신호(골든크로스) 봉
                price = c[i]
                tick = hb.tick_size(ep)
                buy = ep + tick
                sell = max(xp - hb.tick_size(xp), 0.0)
                net = sell * (1 - hb.COMMISSION - hb.TAX) / (buy * (1 + hb.COMMISSION)) - 1
                rows.append({
                    "code": code, "d": day, "index": idx_name, "em": em, "xm": xm, "kind": kind,
                    "net": net, "gross": xp / ep - 1, "hold": xm - em,
                    "tod": float(m[i]), "price": price, "tick_bp": hb.tick_size(price) / price * 1e4,
                    "ret_open": (price / first_o[i] - 1) * 100,
                    "gap": (first_o[i] / prev_close - 1) * 100 if prev_close == prev_close else np.nan,
                    "ret_prev": (price / prev_close - 1) * 100 if prev_close == prev_close else np.nan,
                    "range20": range20[i] * 100, "rvol_bar": v[i] / vprev20[i] if vprev20[i] else np.nan,
                    "value_cum": pv[i] / 1e8, "vwap_dist": (price / vwap[i] - 1) * 100,
                    "ma20_dist": (hac[i] / ma20[i] - 1) * 100,
                    "ma20_slope": (ma20[i] / ma20_l5[i] - 1) * 100,
                    "rsi": rsi[i], "macd_hist": (macd[i] - sig[i]) / price * 1e4,
                    "nth_cross": float(ncross[i]),
                    "prev_day_ret": (prev_close / prev2 - 1) * 100 if prev2 == prev2 else np.nan,
                })
        print(f"  {f}: {len(rows):,}건", flush=True)
    out = pd.DataFrame(rows)
    out.to_parquet(FEAT_PATH)
    print(f"  특징 {len(out):,}건 → {FEAT_PATH}")


def decile_table(df, col, q=10):
    """전반에서 정한 경계로 두 구간을 같은 칸에 나눈다."""
    import pandas as pd
    a = df[df["half"] == 1]
    edges = np.unique(np.nanquantile(a[col].dropna(), np.linspace(0, 1, q + 1)))
    if len(edges) < 3:
        return None
    edges[0], edges[-1] = -np.inf, np.inf
    out = []
    for half in (1, 2):
        s = df[df["half"] == half]
        b = pd.cut(s[col], edges, include_lowest=True, labels=False)
        g = s.groupby(b).agg(n=("net", "size"), win=("net", lambda x: (x > 0).mean()),
                             net=("net", "mean"), gross=("gross", "mean"))
        out.append(g)
    t = out[0].join(out[1], lsuffix="_1", rsuffix="_2", how="outer")
    t["lo"] = edges[:-1][t.index.astype(int)]
    t["hi"] = edges[1:][t.index.astype(int)]
    return t


def cmd_analyze(args):
    import pandas as pd
    df = pd.read_parquet(FEAT_PATH)
    df["half"] = np.where(pd.to_datetime(df["d"]) < pd.Timestamp(SPLIT), 1, 2)
    df["win"] = df["net"] > 0
    res = {"n": len(df), "overall": {}, "features": {}, "categorical": {}, "winners": {}}
    for half in (1, 2):
        s = df[df["half"] == half]
        res["overall"][half] = {"n": len(s), "win": float(s["win"].mean()),
                                "net": float(s["net"].mean()), "gross": float(s["gross"].mean()),
                                "gross_win": float((s["gross"] > 0).mean())}
    # 수익 거래 vs 손실 거래 — 중앙값 비교
    cols = list(FEATURES) + ["hold"]
    w, lo = df[df["win"]], df[~df["win"]]
    res["winners"] = {c: {"win_med": float(w[c].median()), "lose_med": float(lo[c].median()),
                          "win_med_h1": float(w[w.half == 1][c].median()),
                          "win_med_h2": float(w[w.half == 2][c].median()),
                          "lose_med_h1": float(lo[lo.half == 1][c].median()),
                          "lose_med_h2": float(lo[lo.half == 2][c].median())} for c in cols}
    # 10분위 — 전반 경계로 두 구간
    for c in FEATURES:
        t = decile_table(df, c)
        if t is None:
            continue
        rho = float(pd.Series(t["net_1"].values).rank().corr(pd.Series(t["net_2"].values).rank()))  # 스피어만
        best = t["net_1"].idxmax()
        res["features"][c] = {
            "label": FEATURES[c], "rank_corr_h1_h2": rho,
            "best_bin_h1": int(best), "best_bin": {k: float(t.loc[best, k]) for k in
                                                   ("lo", "hi", "n_1", "win_1", "net_1", "gross_1",
                                                    "n_2", "win_2", "net_2", "gross_2")},
            "table": t.reset_index(drop=True).to_dict(orient="list")}
    for c in ("index", "kind"):
        g = df.groupby([c, "half"]).agg(n=("net", "size"), win=("win", "mean"),
                                        net=("net", "mean"), gross=("gross", "mean"))
        res["categorical"][c] = {f"{a}|{b}": r.to_dict() for (a, b), r in g.iterrows()}
    # 큰 수익(≥ +1%) 거래
    big = df[df["net"] >= 0.01]
    res["big_winners"] = {"n": len(big), "share": len(big) / len(df),
                          "pnl_share_of_wins": float(big["net"].sum() / df[df["win"]]["net"].sum())}
    json.dump(res, open(OUT_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1, default=float)

    o1, o2 = res["overall"][1], res["overall"][2]
    print(f"거래 {len(df):,}건 · 전반 승률 {o1['win']:.1%} 순 {o1['net'] * 100:+.3f}% gross {o1['gross'] * 100:+.3f}% "
          f"· 후반 승률 {o2['win']:.1%} 순 {o2['net'] * 100:+.3f}% gross {o2['gross'] * 100:+.3f}%")
    print(f"\n{'특징':<12}{'두 구간 순위상관':>10}  전반 최고 분위 → 후반")
    for c, f in sorted(res["features"].items(), key=lambda x: -abs(x[1]["rank_corr_h1_h2"])):
        b = f["best_bin"]
        print(f"  {c:<12}{f['rank_corr_h1_h2']:>+8.2f}   [{b['lo']:.3g}, {b['hi']:.3g}] "
              f"승률 {b['win_1']:.1%}→{b['win_2']:.1%} · 순 {b['net_1'] * 100:+.3f}→{b['net_2'] * 100:+.3f}% "
              f"· gross {b['gross_1'] * 100:+.3f}→{b['gross_2'] * 100:+.3f}%")
    print(f"\n수익 거래 vs 손실 거래 중앙값:")
    for c, v in res["winners"].items():
        print(f"  {c:<12} 수익 {v['win_med']:>10.3f}  손실 {v['lose_med']:>10.3f}  "
              f"(수익 전반 {v['win_med_h1']:.3f} / 후반 {v['win_med_h2']:.3f})")
    print(f"\n큰 수익(≥+1%) {len(big):,}건({len(big) / len(df):.2%}) — 수익 거래 이익의 "
          f"{res['big_winners']['pnl_share_of_wins']:.0%}")


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:                                    # noqa: BLE001
            pass
    p = argparse.ArgumentParser(description="HAMA 수익 거래 특징(탐색)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("features")
    sub.add_parser("analyze")
    args = p.parse_args(argv)
    {"features": cmd_features, "analyze": cmd_analyze}[args.cmd](args)


if __name__ == "__main__":
    main()
