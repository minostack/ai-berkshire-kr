#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""사전등록 HAMA — 하이킨아시 1분봉 MA5/MA20 교차 단타 + 모집단 비교.

약속: `docs/PREREGISTRATION_HAMA.md` — 이 파일은 그 문서에 적힌 것만 계산한다.
결과 JSON에 문서 sha256을 박는다.

단계 (원본 `data/silver`는 읽기만 한다 — 산출물은 전부 작업 폴더)
    python tools/hama_backtest.py extract     # silver 1분봉 → work/hama_backtest/cache/bars_YYYYMM.parquet
    python tools/hama_backtest.py build       # 종목·일별 매매 후보 + 일별 값 → work/hama_backtest/
    python tools/hama_backtest.py run         # 모집단별 포트폴리오 모의 실행·통계·JSON

매매 후보(교차 → 진입·청산 시각과 원가격)는 모집단과 무관하다. 모집단은 그날 어떤 종목의
후보를 쓸지만 정하고, 자금 제약은 `simulate_day()`가 처리한다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import uuid
from datetime import date, datetime, timedelta

import numpy as np

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_BASE, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PREREG_PATH = os.path.join(_BASE, "docs", "PREREGISTRATION_HAMA.md")
WORK = os.path.join(_BASE, "work", "hama_backtest")
CACHE = os.path.join(WORK, "cache")
OUT_DIR = os.path.join(_BASE, "reports", "backtest")

# ── 사전등록 §1·§2·§3 — 바꾸면 약속 위반 ──
MA_FAST, MA_SLOW = 5, 20
SIG_FROM, SIG_TO = 30, 360          # 골든크로스 봉 시작 09:30~15:00 (09:00 기준 분)
ENTRY_MAX_GAP = 5                   # 다음 봉이 신호 뒤 5분 안
ENTRY_LAST = 365                    # 진입 봉 15:05까지
FORCE_AT = 375                      # 15:15 이후 첫 봉 시가 강제 청산
TRADE_END = 380                     # 15:20 전 봉만 매매에 쓴다
RANK_MINUTE = 29                    # P1: 09:29 봉 종가(09:30 시점)
HOLD_ENTRY_FROM = 31                # S2: 09:31 첫 봉 시가
TOP_N = 20
RVOL_BASE = 20
CAPITAL = 10_000_000
PER_POSITION = 2_000_000
HOLD_SLOTS = 5
COMMISSION = 0.00015
TAX = 0.0020
SLIP_TICKS = 1
FIRST_BAR_MAX = 5                   # 종목별 첫 봉 시각 중앙값이 09:05보다 늦은 날은 뺀다
COMPLETE_SECS, COMPLETE_BARS = 300, 300
END_CAP = date(2026, 11, 23)
HALF_SPLIT = date(2026, 5, 1)
BLOCK, RESAMPLES, SEED = 5, 10_000, 20261124
B_LOAD_FROM = date(2024, 6, 1)
POPS = ("U0", "P1", "P2", "P3", "P4")


def tick_size(price: float) -> int:
    """KRX 호가단위 — 지연 측정 도구와 같은 정의를 쓴다."""
    from latency_probe import tick_size as _ts
    return _ts(int(price))


# ─────────────────────────────────────────────────────────────
# extract — silver 1분봉(읽기 전용) → 작업 폴더 정리본
# ─────────────────────────────────────────────────────────────

def _months(start: date, end: date):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def cmd_extract(args):
    import pandas as pd
    import pyarrow.dataset as ds
    from cvd_obv.storage.parquet_store import ParquetStore
    from cvd_obv.ingestion.minute_history import month_dataset
    from cvd_obv.domain.session_shift import shift_of

    os.makedirs(CACHE, exist_ok=True)
    store = ParquetStore()
    base = os.path.join(store.table_dir("silver", "minute_bars"), "period_min=1")
    months = sorted((int(y[5:]), int(m[6:])) for y in os.listdir(base)
                    for m in os.listdir(os.path.join(base, y)))
    cols = ["security_id", "trading_date", "session", "bar_start_at_utc", "open", "high",
            "low", "close", "volume", "quality_status", "run_id", "data_revision"]
    for y, m in months:
        out = os.path.join(CACHE, f"bars_{y}{m:02d}.parquet")
        if os.path.exists(out) and not args.force:
            print(f"  {y}-{m:02d} 있음 — 건너뜀")
            continue
        first = date(y, m, 1)
        data = month_dataset(store, first, first)
        tb = data.to_table(columns=cols, filter=(
            (ds.field("period_min") == 1) & (ds.field("session") == "REGULAR")
            & (ds.field("quality_status") != "FAILED")))
        df = tb.to_pandas()
        df = df[df["security_id"].str.startswith("KRX:")]
        df = df.sort_values(["data_revision", "run_id"]).drop_duplicates(
            ["security_id", "bar_start_at_utc"], keep="last")
        ts = pd.to_datetime(df["bar_start_at_utc"], utc=True).dt.tz_convert("Asia/Seoul")
        d = df["trading_date"].values
        shifts = {dd: shift_of(dd) for dd in set(df["trading_date"])}
        open_at = pd.to_datetime(pd.Series(df["trading_date"]).astype(str)) \
            + pd.to_timedelta(9, unit="h")
        open_at = open_at.dt.tz_localize("Asia/Seoul") + pd.to_timedelta(
            [shifts[x].total_seconds() for x in df["trading_date"]], unit="s").values
        mins = ((ts.values - open_at.values) / np.timedelta64(1, "m")).astype(np.int64)
        outdf = pd.DataFrame({
            "code": df["security_id"].values, "d": d, "m": mins.astype(np.int16),
            "o": df["open"].astype(float).values, "h": df["high"].astype(float).values,
            "l": df["low"].astype(float).values, "c": df["close"].astype(float).values,
            "v": df["volume"].astype(np.int64).values})
        outdf = outdf[(outdf["m"] >= 0)].sort_values(["code", "d", "m"])
        outdf.to_parquet(out, index=False)
        print(f"  {y}-{m:02d}: {len(outdf):,}봉 · {outdf['code'].nunique()}종목 · "
              f"{outdf['d'].nunique()}일", flush=True)


# ─────────────────────────────────────────────────────────────
# 신호·매매 후보 (순수 함수 — 테스트 대상)
# ─────────────────────────────────────────────────────────────

def group_sma(values: np.ndarray, pos: np.ndarray, n: int) -> np.ndarray:
    """그룹(종목·날) 안 단순이동평균. `pos` = 그룹 안 순번(0부터). n봉 미만이면 NaN."""
    values = np.asarray(values, float)
    cs = np.cumsum(values)
    before = np.concatenate([[0.0], cs[:-1]])
    grp_start = np.maximum.accumulate(np.where(pos == 0, np.arange(len(cs)), 0))
    out = np.full(len(cs), np.nan)
    exact = pos == n - 1                      # 그룹 첫 n봉: 그룹 시작부터 합
    out[exact] = cs[exact] - before[grp_start[exact]]
    full = np.flatnonzero(pos >= n)           # 그 뒤: 최근 n봉 합
    out[full] = cs[full] - cs[full - n]
    return out / n


def signals(o, h, l, c, pos):
    """→ (golden, dead) bool 배열. HA 종가 = OHLC4, 이동평균은 그룹 안에서만."""
    hac = (np.asarray(o) + np.asarray(h) + np.asarray(l) + np.asarray(c)) / 4.0
    fast = group_sma(hac, pos, MA_FAST)
    slow = group_sma(hac, pos, MA_SLOW)
    diff = fast - slow
    prev = np.full_like(diff, np.nan)
    prev[1:] = diff[:-1]
    prev[pos == 0] = np.nan
    ok = ~np.isnan(diff) & ~np.isnan(prev)
    golden = ok & (diff > 0) & (prev <= 0)
    dead = ok & (diff < 0) & (prev >= 0)
    return golden, dead


def trades_of_group(m, o, c, golden, dead):
    """한 종목·한 날의 매매 후보 목록 [(진입분, 진입시가, 청산분, 청산가, 청산종류)].

    m은 오름차순, 모두 TRADE_END(15:20) 전 봉.
    """
    n = len(m)
    out = []
    gidx = np.flatnonzero(golden)
    didx = np.flatnonzero(dead)
    after = -1
    for i in gidx:
        if i <= after or not (SIG_FROM <= m[i] <= SIG_TO):
            continue
        e = i + 1
        if e >= n or m[e] > min(m[i] + ENTRY_MAX_GAP, ENTRY_LAST):
            continue
        later = didx[didx > i]
        j = int(later[0]) if len(later) else None
        if j is not None and j + 1 < n and m[j + 1] < FORCE_AT:
            out.append((int(m[e]), float(o[e]), int(m[j + 1]), float(o[j + 1]), "dead"))
            after = j
            continue
        forced = np.flatnonzero(m[e + 1:] >= FORCE_AT)
        if len(forced):
            k = e + 1 + int(forced[0])
            out.append((int(m[e]), float(o[e]), int(m[k]), float(o[k]), "force"))
        else:
            out.append((int(m[e]), float(o[e]), int(m[n - 1]), float(c[n - 1]), "last"))
        break                     # 강제 청산 뒤에는 그날 진입이 없다
    return out


def hold_trade(m, o, c):
    """S2 장중 단순 보유: 09:31 이후 첫 봉 시가 → 강제 청산 규칙."""
    idx = np.flatnonzero((m >= HOLD_ENTRY_FROM) & (m <= ENTRY_LAST))
    if not len(idx):
        return None
    e = int(idx[0])
    forced = np.flatnonzero(m[e + 1:] >= FORCE_AT)
    if len(forced):
        k = e + 1 + int(forced[0])
        return (int(m[e]), float(o[e]), int(m[k]), float(o[k]), "force")
    return (int(m[e]), float(o[e]), int(m[-1]), float(c[-1]), "last")


# ─────────────────────────────────────────────────────────────
# build — 월별 정리본 → 매매 후보·일별 값
# ─────────────────────────────────────────────────────────────

def cmd_build(args):
    import pandas as pd
    files = sorted(f for f in os.listdir(CACHE) if f.startswith("bars_"))
    trades, holds, daily = [], [], []
    for f in files:
        df = pd.read_parquet(os.path.join(CACHE, f))
        df = df.sort_values(["code", "d", "m"]).reset_index(drop=True)
        # 일별 값(전 정규장 봉)
        df["val"] = df["c"] * df["v"]
        g = df.groupby(["code", "d"], sort=False)
        agg = g.agg(close=("c", "last"), volume=("v", "sum"), value=("val", "sum"),
                    first_m=("m", "first"), nbars=("m", "size")).reset_index()
        early = df[df["m"] <= RANK_MINUTE].groupby(["code", "d"], sort=False)["c"].last()
        agg = agg.merge(early.rename("c0929").reset_index(), on=["code", "d"], how="left")
        daily.append(agg)
        # 매매용(15:20 전)
        t = df[df["m"] < TRADE_END].reset_index(drop=True)
        key = t["code"].astype(str) + "|" + t["d"].astype(str)
        pos = t.groupby(key, sort=False).cumcount().values
        golden, dead = signals(t["o"].values, t["h"].values, t["l"].values,
                               t["c"].values, pos)
        starts = np.flatnonzero(pos == 0)
        ends = np.append(starts[1:], len(t))
        m, o, c = t["m"].values, t["o"].values, t["c"].values
        codes, days = t["code"].values, t["d"].values
        for a, b in zip(starts, ends):
            ht = hold_trade(m[a:b], o[a:b], c[a:b])
            if ht:
                holds.append((codes[a], days[a], *ht))
            if not golden[a:b].any():
                continue
            for tr in trades_of_group(m[a:b], o[a:b], c[a:b], golden[a:b], dead[a:b]):
                trades.append((codes[a], days[a], *tr))
        print(f"  {f}: 누적 후보 {len(trades):,}건", flush=True)
    cols = ["code", "d", "em", "ep", "xm", "xp", "kind"]
    pd.DataFrame(trades, columns=cols).to_parquet(os.path.join(WORK, "trades.parquet"))
    pd.DataFrame(holds, columns=cols).to_parquet(os.path.join(WORK, "holds.parquet"))
    pd.concat(daily).to_parquet(os.path.join(WORK, "daily.parquet"))
    print(f"  매매 후보 {len(trades):,} · 단순보유 {len(holds):,} — {WORK}")


# ─────────────────────────────────────────────────────────────
# 포트폴리오 (순수 함수 — 테스트 대상)
# ─────────────────────────────────────────────────────────────

def simulate_day(cash, cands, commission=COMMISSION, tax=TAX, slip_ticks=SLIP_TICKS,
                 per_position=PER_POSITION, max_slots=None):
    """하루 모의 실행. cands = [(우선순위, code, 진입분, 진입시가, 청산분, 청산가)].

    → (종료 현금, 체결 거래 목록[(code, 진입분, 청산분, 수량, 매수가, 매도가, 순손익)]).
    같은 분에는 청산 먼저, 그다음 진입을 우선순위 순으로.
    """
    events = []
    for k, (prio, code, em, ep, xm, xp) in enumerate(cands):
        events.append((em, 1, prio, code, k))      # 진입
        events.append((xm, 0, prio, code, k))      # 청산 (같은 분이면 먼저)
    events.sort()
    held, done = {}, []
    for minute, kind, prio, code, k in events:
        _, _, em, ep, xm, xp = cands[k]
        if kind == 1:
            if max_slots is not None and len(held) >= max_slots:
                continue
            buy = ep + slip_ticks * tick_size(ep)
            qty = int(min(per_position, cash) // (buy * (1 + commission)))
            if qty <= 0:
                continue
            cost = qty * buy * (1 + commission)
            cash -= cost
            held[k] = (qty, buy, cost)
        elif k in held:
            qty, buy, cost = held.pop(k)
            sell = max(xp - slip_ticks * tick_size(xp), 0.0)
            proceeds = qty * sell * (1 - commission - tax)
            cash += proceeds
            done.append((code, em, xm, qty, buy, sell, proceeds - cost))
    assert not held, "청산되지 않은 포지션"
    return cash, done


# ─────────────────────────────────────────────────────────────
# run
# ─────────────────────────────────────────────────────────────

def _b_prev_mask(codes, days):
    """{(code, day): (B통과, rvol)} — 그날 기준일 B 게이트(기준 일봉, 스캐너 정의)."""
    import ab_backtest_b as bb
    bars = bb.load_all_bars(set(codes), load_from=B_LOAD_FROM)
    out = {}
    dayset = set(days)
    for sid, rows in bars.items():
        mtr = bb.compute_metrics([r[2] for r in rows], [r[3] for r in rows],
                                 [r[4] for r in rows], [r[5] for r in rows])
        mk = bb.gate_masks(mtr)["B"]
        for j, r in enumerate(rows):
            if r[0] in dayset:
                out[(sid, r[0])] = (bool(mk[j]), float(mtr["rvol"][j]))
    return out


def populations(day, prev, prev2, members, D, bmask):
    """그날 모집단별 {code: 우선순위 값(작을수록 먼저)}."""
    pops = {p: {} for p in POPS}
    stats = []
    for code in members:
        y = D.get((code, prev))
        t = D.get((code, day))
        if t is None or y is None:
            continue
        stats.append((code, y, t))
    # U0: 전일 거래대금 큰 순
    for code, y, t in stats:
        pops["U0"][code] = -y["value"]
    # P1: 09:30 시점 전일 종가 대비 상승률
    r1 = [(t["c0929"] / y["close"] - 1, code) for code, y, t in stats
          if t["c0929"] == t["c0929"] and y["close"] > 0]
    r1 = sorted([x for x in r1 if x[0] > 0], reverse=True)[:TOP_N]
    pops["P1"] = {code: -r for r, code in r1}
    # P2: 전일 거래량 / 그 전 20일 평균, 전일 상승
    r2 = []
    for code, y, t in stats:
        z = D.get((code, prev2))
        if z is None or not (y["close"] > z["close"]):
            continue
        base = y.get("vbase")
        if base and base > 0:
            r2.append((y["volume"] / base, code))
    r2 = sorted(r2, reverse=True)[:TOP_N]
    pops["P2"] = {code: -r for r, code in r2}
    # P3: 전일 상승률
    r3 = []
    for code, y, t in stats:
        z = D.get((code, prev2))
        if z is not None and z["close"] > 0:
            r = y["close"] / z["close"] - 1
            if r > 0:
                r3.append((r, code))
    r3 = sorted(r3, reverse=True)[:TOP_N]
    pops["P3"] = {code: -r for r, code in r3}
    # P4: 전일 B 통과
    for code, y, t in stats:
        b = bmask.get((code, prev))
        if b and b[0]:
            pops["P4"][code] = -(b[1] if b[1] == b[1] else 0.0)
    return pops


def max_drawdown(equity):
    eq = np.asarray(equity, float)
    peak = np.maximum.accumulate(eq)
    return float((eq / peak - 1).min()) if len(eq) else 0.0


def cmd_run(args):
    import pandas as pd
    import ab_backtest_b as bb
    from cvd_obv.universe import flat_intervals, member_index

    with open(PREREG_PATH, "rb") as f:
        sha = hashlib.sha256(f.read()).hexdigest()
    daily = pd.read_parquet(os.path.join(WORK, "daily.parquet"))
    trades = pd.read_parquet(os.path.join(WORK, "trades.parquet"))
    holds = pd.read_parquet(os.path.join(WORK, "holds.parquet"))
    daily = daily.sort_values(["code", "d"]).reset_index(drop=True)
    # 전일 기준 직전 20일 평균 거래량(전일 제외) — 종목 자체 이력 기준
    daily["vbase"] = daily.groupby("code")["volume"].transform(
        lambda s: s.shift(1).rolling(RVOL_BASE, min_periods=RVOL_BASE).mean())

    cal = sorted(daily["d"].unique())
    # 완결된 날·장 시작 정상인 날
    per_day = daily.assign(full=daily["nbars"] >= COMPLETE_BARS).groupby("d").agg(
        n=("full", "sum"), fm=("first_m", "median"))
    complete_days = set(per_day.index[per_day["n"] >= COMPLETE_SECS])
    shifted_bad = set(per_day.index[per_day["fm"] > FIRST_BAR_MAX])

    # P2의 20일 창이 처음 채워지는 날 = 저장 22번째 거래일(전일 + 그 전 20일)
    start = cal[RVOL_BASE + 1]
    end_candidates = [d for d in cal if d <= END_CAP and d in complete_days]
    end = max(end_candidates)
    test_days = [d for d in cal if start <= d <= end and d not in shifted_bad]
    log = print
    log(f"  검정 {start} ~ {end} · {len(test_days)}일 (제외: 장 시작 지연 "
        f"{len([d for d in shifted_bad if start <= d <= end])}일)")

    D = {}
    for r in daily.itertuples(index=False):
        D[(r.code, r.d)] = {"close": r.close, "volume": r.volume, "value": r.value,
                            "c0929": r.c0929, "vbase": r.vbase}
    intervals = flat_intervals()
    codes_all = sorted(daily["code"].unique())
    log("  B 게이트 계산(기준 일봉)")
    bmask = _b_prev_mask([c for c in codes_all if c in intervals], cal)

    tr_by_day = {d: g for d, g in trades.groupby("d")}
    ho_by_day = {d: g for d, g in holds.groupby("d")}
    pos_of = {d: k for k, d in enumerate(cal)}

    scen = {"main": dict(commission=COMMISSION, tax=TAX, slip_ticks=SLIP_TICKS),
            "gross": dict(commission=0.0, tax=0.0, slip_ticks=0),
            "tax015": dict(commission=COMMISSION, tax=0.0015, slip_ticks=SLIP_TICKS),
            "slip0": dict(commission=COMMISSION, tax=TAX, slip_ticks=0)}
    series = {(p, s): [] for p in POPS for s in list(scen) + ["hold"]}
    equity = {(p, s): CAPITAL for p in POPS for s in list(scen) + ["hold"]}
    curve = {k: [] for k in series}
    tradelog = {p: [] for p in POPS}
    popsize = {p: [] for p in POPS}

    for day in test_days:
        k = pos_of[day]
        prev, prev2 = cal[k - 1], cal[k - 2]
        members = [c for c in codes_all
                   if c in intervals and member_index(intervals[c], day)]
        pops = populations(day, prev, prev2, members, D, bmask)
        tday = tr_by_day.get(day)
        hday = ho_by_day.get(day)
        for p in POPS:
            prio = pops[p]
            popsize[p].append(len(prio))
            cands = []
            if tday is not None and prio:
                sub = tday[tday["code"].isin(prio.keys())]
                cands = [(prio[r.code], r.code, r.em, r.ep, r.xm, r.xp)
                         for r in sub.itertuples(index=False)]
            for s, kw in scen.items():
                cash0 = equity[(p, s)]
                cash1, done = simulate_day(cash0, cands, **kw)
                series[(p, s)].append(cash1 / cash0 - 1)
                equity[(p, s)] = cash1
                curve[(p, s)].append(cash1)
                if s == "main":
                    tradelog[p].extend((str(day),) + t for t in done)
            # S2 단순 보유 상위 5
            hc = []
            if hday is not None and prio:
                top = sorted(prio, key=lambda c: (prio[c], c))[:HOLD_SLOTS]
                sub = hday[hday["code"].isin(top)]
                hc = [(prio[r.code], r.code, r.em, r.ep, r.xm, r.xp)
                      for r in sub.itertuples(index=False)]
            cash0 = equity[(p, "hold")]
            cash1, _ = simulate_day(cash0, hc, **scen["main"])
            series[(p, "hold")].append(cash1 / cash0 - 1)
            equity[(p, "hold")] = cash1
            curve[(p, "hold")].append(cash1)

    # ── 주가설 ──
    reps = args.resamples
    x = {p: np.array(series[(p, "main")]) for p in POPS}
    tests = [(f"H{i + 1}", f"{p} 순수익 > 0", x[p]) for i, p in enumerate(POPS)]
    tests += [(f"H{i + 6}", f"{p} − U0", x[p] - x["U0"]) for i, p in enumerate(POPS[1:])]
    sums = [bb.summarize(v, BLOCK, reps, SEED) for _, _, v in tests]
    qs = bb.bh_fdr([s.get("p", 1.0) for s in sums])
    main = []
    for (hid, label, _), s, q in zip(tests, sums, qs):
        main.append({"id": hid, "label": label, **s, "q": q, "verdict": bb.verdict(s, q)})

    # ── 보조 ──
    days_arr = np.array(test_days, dtype="datetime64[D]")
    half = days_arr < np.datetime64(HALF_SPLIT)
    aux = {}
    for p in POPS:
        tl = tradelog[p]
        pnl = np.array([t[-1] for t in tl]) if tl else np.array([])
        per_trade = np.array([t[7] / (t[4] * t[5]) for t in tl]) if tl else np.array([])
        hold_min = np.array([t[3] - t[2] for t in tl]) if tl else np.array([])
        aux[p] = {
            "gross": bb.summarize(np.array(series[(p, "gross")]), BLOCK, reps, SEED),
            "hold_top5": bb.summarize(np.array(series[(p, "hold")]), BLOCK, reps, SEED),
            "strategy_minus_hold": bb.summarize(x[p] - np.array(series[(p, "hold")]),
                                                BLOCK, reps, SEED),
            "tax015": bb.summarize(np.array(series[(p, "tax015")]), BLOCK, reps, SEED),
            "slip0": bb.summarize(np.array(series[(p, "slip0")]), BLOCK, reps, SEED),
            "half1": bb.summarize(x[p][half], BLOCK, reps, SEED),
            "half2": bb.summarize(x[p][~half], BLOCK, reps, SEED),
            "trades": len(tl), "trades_per_day": len(tl) / len(test_days),
            "win_rate": float((pnl > 0).mean()) if len(pnl) else None,
            "mean_trade_ret": float(per_trade.mean()) if len(per_trade) else None,
            "median_hold_min": float(np.median(hold_min)) if len(hold_min) else None,
            "final_equity": {s: equity[(p, s)] for s in list(scen) + ["hold"]},
            "mdd": {s: max_drawdown([CAPITAL] + curve[(p, s)]) for s in list(scen) + ["hold"]},
            "pop_size_mean": float(np.mean(popsize[p])),
            "days_with_trade": int(sum(1 for v in series[(p, "main")] if v != 0)),
        }

    run_id = uuid.uuid4().hex[:8]
    result = {"prereg": {"path": "docs/PREREGISTRATION_HAMA.md", "sha256": sha},
              "run_id": run_id, "generated_at": datetime.now().isoformat(timespec="seconds"),
              "period": [str(start), str(end)], "test_days": len(test_days),
              "excluded_shift_days": sorted(str(d) for d in shifted_bad if start <= d <= end),
              "resamples": reps, "main": main, "aux": aux,
              "equity_curves": {f"{p}|{s}": curve[(p, s)] for (p, s) in curve
                                if s in ("main", "hold", "gross")},
              "days": [str(d) for d in test_days]}
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"hama-{run_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1, default=float)
    pd.DataFrame([t for p in POPS for t in [(p,) + x_ for x_ in tradelog[p]]],
                 columns=["pop", "d", "code", "em", "xm", "qty", "buy", "sell", "pnl"]
                 ).to_parquet(os.path.join(WORK, f"tradelog-{run_id}.parquet"))
    log(f"\n결과: {path}")
    for r in main:
        log(f"  {r['id']} {r['label']:<14} 평균 {r['mean'] * 100:+.4f}% "
            f"[{r['ci95'][0] * 100:+.4f}, {r['ci95'][1] * 100:+.4f}] q={r['q']:.4f} {r['verdict']}")
    for p in POPS:
        a = aux[p]
        log(f"  {p}: 거래 {a['trades']:,} · 승률 {a['win_rate'] or 0:.1%} · "
            f"최종 {a['final_equity']['main']:,.0f}원 · gross {a['gross']['mean'] * 100:+.4f}%/일")


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:                                    # noqa: BLE001
            pass
    p = argparse.ArgumentParser(description="사전등록 HAMA 백테스트")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract")
    e.add_argument("--force", action="store_true")
    sub.add_parser("build")
    r = sub.add_parser("run")
    r.add_argument("--resamples", type=int, default=RESAMPLES)
    args = p.parse_args(argv)
    {"extract": cmd_extract, "build": cmd_build, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    main()
