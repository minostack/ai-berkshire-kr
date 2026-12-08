#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""사전등록 HAMA2 — HAMA + RSI·MACD 진입 필터 + MA5 이탈 50% 분할 매도.

약속: `docs/PREREGISTRATION_HAMA2.md`. HAMA 정의는 `hama_backtest`에서 import한다.
입력은 HAMA가 만든 작업 폴더 정리본(`work/hama_backtest/cache`)이고, 원본 `data/silver`는
읽지 않는다(P4의 B 게이트만 HAMA와 같이 기준 일봉을 읽는다 — 읽기 전용).

    python tools/hama2_backtest.py build     # 변형 4개 매매 후보 → work/hama_backtest/v2_*.parquet
    python tools/hama2_backtest.py run       # 일별 재시작 주 통계 + 보조 → reports/backtest/hama2-*.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import uuid
from datetime import datetime

import numpy as np

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_BASE, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import hama_backtest as hb  # noqa: E402

PREREG_PATH = os.path.join(_BASE, "docs", "PREREGISTRATION_HAMA2.md")

# ── 사전등록 §1.2 — 바꾸면 약속 위반 ──
RSI_N, RSI_MIN = 14, 50.0
MACD_FAST, MACD_SLOW, MACD_SIG = 12, 26, 9
MACD_VALID_FROM = MACD_SLOW + MACD_SIG - 1      # 그날 34번째 봉(pos 33)부터 정의
VARIANTS = {"MAIN": (True, True), "BASE": (False, False),
            "FILT": (True, False), "EXIT": (False, True)}   # (필터, 분할 매도)


# ─────────────────────────────────────────────────────────────
# 지표 (순수 함수)
# ─────────────────────────────────────────────────────────────

def group_ema(values, pos, span):
    """그룹 안 EMA, 첫 봉 값으로 시작 — `pandas ewm(span, adjust=False)`와 같은 식.

    y_t = r^t · [x_0 + Σ_{k=1..t} a·x_k·r^{-k}],  a = 2/(span+1), r = 1 − a (t = 그룹 안 순번)
    """
    import pandas as pd
    x = np.asarray(values, float)
    pos = np.asarray(pos)
    a = 2.0 / (span + 1)
    r = 1.0 - a
    t = pos.astype(float)
    term = np.where(pos == 0, x, a * x * np.power(r, -t))
    gid = np.cumsum(pos == 0) - 1
    cs = pd.Series(term).groupby(gid).cumsum().values
    return np.power(r, t) * cs


def rsi_cutler(values, pos, n=RSI_N):
    """그룹 안 RSI(단순평균). 최근 n개 변화가 없으면 NaN, 변화가 모두 0이어도 NaN."""
    import pandas as pd
    x = np.asarray(values, float)
    pos = np.asarray(pos)
    d = np.zeros_like(x)
    d[1:] = x[1:] - x[:-1]
    d[pos == 0] = 0.0
    gain, loss = np.maximum(d, 0.0), np.maximum(-d, 0.0)
    gid = np.cumsum(pos == 0) - 1
    cg = pd.Series(gain).groupby(gid).cumsum().values
    cl = pd.Series(loss).groupby(gid).cumsum().values
    out = np.full(len(x), np.nan)
    idx = np.flatnonzero(pos >= n)
    g = cg[idx] - cg[idx - n]
    lo = cl[idx] - cl[idx - n]
    tot = g + lo
    with np.errstate(divide="ignore", invalid="ignore"):
        out[idx] = np.where(tot > 0, 100.0 * g / tot, np.nan)
    return out


def entry_filter(hac, pos):
    """골든크로스 봉에서 볼 필터: RSI(14) > 50 그리고 MACD > 시그널. 정의 안 되면 False."""
    rsi = rsi_cutler(hac, pos)
    macd = group_ema(hac, pos, MACD_FAST) - group_ema(hac, pos, MACD_SLOW)
    sig = group_ema(macd, pos, MACD_SIG)
    ok_rsi = np.nan_to_num(rsi, nan=-1.0) > RSI_MIN
    ok_macd = (macd > sig) & (pos >= MACD_VALID_FROM)
    return ok_rsi & ok_macd


# ─────────────────────────────────────────────────────────────
# 매매 후보 (순수 함수)
# ─────────────────────────────────────────────────────────────

def trades_v2(m, o, c, hac, ma5, golden, dead, allow=None, partial=False):
    """[(진입분, 진입시가, 분할분|None, 분할가|None, 청산분, 청산가, 종류)].

    allow=None·partial=False면 `hama_backtest.trades_of_group`과 같은 후보다.
    """
    n = len(m)
    out = []
    after = -1
    for i in np.flatnonzero(golden):
        if i <= after or not (hb.SIG_FROM <= m[i] <= hb.SIG_TO):
            continue
        if allow is not None and not allow[i]:
            continue
        e = i + 1
        if e >= n or m[e] > min(m[i] + hb.ENTRY_MAX_GAP, hb.ENTRY_LAST):
            continue
        half = None
        closed = None
        for k in range(e, n):
            nxt_ok = k + 1 < n and m[k + 1] < hb.FORCE_AT
            if dead[k]:
                if nxt_ok:
                    closed = (int(m[k + 1]), float(o[k + 1]), "dead")
                    after = k
                break
            if partial and half is None and nxt_ok and hac[k] < ma5[k]:
                half = (int(m[k + 1]), float(o[k + 1]))
        hm, hp = half if half else (None, None)
        if closed:
            out.append((int(m[e]), float(o[e]), hm, hp, *closed))
            continue
        forced = np.flatnonzero(m[e + 1:] >= hb.FORCE_AT)
        if len(forced):
            k = e + 1 + int(forced[0])
            if half and half[0] >= int(m[k]):
                hm, hp = None, None
            out.append((int(m[e]), float(o[e]), hm, hp, int(m[k]), float(o[k]), "force"))
        else:
            out.append((int(m[e]), float(o[e]), hm, hp, int(m[n - 1]), float(c[n - 1]), "last"))
        break
    return out


# ─────────────────────────────────────────────────────────────
# 포트폴리오 (순수 함수)
# ─────────────────────────────────────────────────────────────

def simulate_day_v2(cash, cands, commission=hb.COMMISSION, tax=hb.TAX,
                    slip_ticks=hb.SLIP_TICKS, per_position=hb.PER_POSITION, log=None):
    """cands = [(우선순위, code, em, ep, hm|None, hp|None, xm, xp)].

    `log`(list)를 주면 체결·미진입을 시각 순으로 붙인다(결과는 바뀌지 않는다):
    `{"minute", "action": 매수|분할매도|전량매도|미진입, "code", "qty", "price", "amount", "cash"}`.

    → (종료 현금, [(code, em, xm, qty, buy, 평균매도가, 순손익, 분할여부)]).
    같은 분: 매도(분할·전량) 먼저, 그다음 진입을 우선순위 순으로.
    """
    events = []
    for k, (prio, code, em, ep, hm, hp, xm, xp) in enumerate(cands):
        events.append((em, 2, prio, code, k, "in"))
        if hm is not None:
            events.append((hm, 0, prio, code, k, "half"))
        events.append((xm, 1, prio, code, k, "all"))
    events.sort()
    held, done = {}, []
    for minute, _o, prio, code, k, what in events:
        _, _, em, ep, hm, hp, xm, xp = cands[k]
        if what == "in":
            buy = ep + slip_ticks * hb.tick_size(ep)
            qty = int(min(per_position, cash) // (buy * (1 + commission)))
            if qty <= 0:
                if log is not None:
                    log.append({"minute": minute, "action": "미진입", "code": code, "qty": 0,
                                "price": buy, "amount": 0.0, "cash": cash, "trade": k})
                continue
            cost = qty * buy * (1 + commission)
            cash -= cost
            held[k] = [qty, qty, buy, cost, 0.0, 0.0, False]   # 원수량, 남은수량, 매수가, 원가, 매도대금, 매도주, 분할
            if log is not None:
                log.append({"minute": minute, "action": "매수", "code": code, "qty": qty,
                            "price": buy, "amount": -cost, "cash": cash, "trade": k})
            continue
        if k not in held:
            continue
        h = held[k]
        px = hp if what == "half" else xp
        q = h[1] // 2 if what == "half" else h[1]
        if q <= 0:
            continue
        sell = max(px - slip_ticks * hb.tick_size(px), 0.0)
        proceeds = q * sell * (1 - commission - tax)
        cash += proceeds
        h[1] -= q
        h[4] += proceeds
        h[5] += q * sell
        h[6] = h[6] or what == "half"
        if log is not None:
            log.append({"minute": minute, "action": "분할매도" if what == "half" else "전량매도",
                        "code": code, "qty": q, "price": sell, "amount": proceeds, "cash": cash,
                        "trade": k})
        if h[1] == 0:
            held.pop(k)
            done.append((code, em, xm, h[0], h[2], h[5] / h[0], h[4] - h[3], h[6]))
    assert not held, "청산되지 않은 포지션"
    return cash, done


# ─────────────────────────────────────────────────────────────
# build
# ─────────────────────────────────────────────────────────────

def cmd_build(args):
    import pandas as pd
    files = sorted(f for f in os.listdir(hb.CACHE) if f.startswith("bars_"))
    rows = {v: [] for v in VARIANTS}
    n_golden = n_pass = 0
    for f in files:
        df = pd.read_parquet(os.path.join(hb.CACHE, f))
        t = df[df["m"] < hb.TRADE_END].sort_values(["code", "d", "m"]).reset_index(drop=True)
        key = t["code"].astype(str) + "|" + t["d"].astype(str)
        pos = t.groupby(key, sort=False).cumcount().values
        o, h, l, c, m = (t[x].values for x in ("o", "h", "l", "c", "m"))
        hac = (o + h + l + c) / 4.0
        ma5 = hb.group_sma(hac, pos, hb.MA_FAST)
        golden, dead = hb.signals(o, h, l, c, pos)
        allow = entry_filter(hac, pos)
        win = golden & (m >= hb.SIG_FROM) & (m <= hb.SIG_TO)
        n_golden += int(win.sum())
        n_pass += int((win & allow).sum())
        starts = np.flatnonzero(pos == 0)
        ends = np.append(starts[1:], len(t))
        codes, days = t["code"].values, t["d"].values
        for a, b in zip(starts, ends):
            if not golden[a:b].any():
                continue
            for name, (use_f, use_p) in VARIANTS.items():
                for tr in trades_v2(m[a:b], o[a:b], c[a:b], hac[a:b], ma5[a:b],
                                    golden[a:b], dead[a:b],
                                    allow[a:b] if use_f else None, use_p):
                    rows[name].append((codes[a], days[a], *tr))
        print(f"  {f}: MAIN {len(rows['MAIN']):,} · BASE {len(rows['BASE']):,} · "
              f"필터 통과 {n_pass:,}/{n_golden:,}", flush=True)
    cols = ["code", "d", "em", "ep", "hm", "hp", "xm", "xp", "kind"]
    for name, r in rows.items():
        pd.DataFrame(r, columns=cols).to_parquet(os.path.join(hb.WORK, f"v2_{name}.parquet"))
    with open(os.path.join(hb.WORK, "v2_filter_stats.json"), "w", encoding="utf-8") as fh:
        json.dump({"golden_in_window": n_golden, "filter_pass": n_pass}, fh)
    print(f"  필터 통과율 {n_pass / max(n_golden, 1):.1%}")


# ─────────────────────────────────────────────────────────────
# run
# ─────────────────────────────────────────────────────────────

def cmd_run(args):
    import pandas as pd
    import ab_backtest_b as bb
    from cvd_obv.universe import flat_intervals, member_index

    with open(PREREG_PATH, "rb") as fh:
        sha = hashlib.sha256(fh.read()).hexdigest()
    W = hb.WORK
    daily = pd.read_parquet(os.path.join(W, "daily.parquet")).sort_values(["code", "d"]).reset_index(drop=True)
    daily["vbase"] = daily.groupby("code")["volume"].transform(
        lambda s: s.shift(1).rolling(hb.RVOL_BASE, min_periods=hb.RVOL_BASE).mean())
    cal = sorted(daily["d"].unique())
    per_day = daily.assign(full=daily["nbars"] >= hb.COMPLETE_BARS).groupby("d").agg(
        n=("full", "sum"), fm=("first_m", "median"))
    complete = set(per_day.index[per_day["n"] >= hb.COMPLETE_SECS])
    bad = set(per_day.index[per_day["fm"] > hb.FIRST_BAR_MAX])
    start = cal[hb.RVOL_BASE + 1]
    end = max(d for d in cal if d <= hb.END_CAP and d in complete)
    test_days = [d for d in cal if start <= d <= end and d not in bad]
    print(f"  검정 {start} ~ {end} · {len(test_days)}일", flush=True)

    D = {(x.code, x.d): {"close": x.close, "volume": x.volume, "value": x.value,
                         "c0929": x.c0929, "vbase": x.vbase} for x in daily.itertuples(index=False)}
    iv = flat_intervals()
    codes = sorted(daily["code"].unique())
    bmask = hb._b_prev_mask([c for c in codes if c in iv], cal)
    pos_of = {d: k for k, d in enumerate(cal)}
    tr = {v: {d: g for d, g in pd.read_parquet(os.path.join(W, f"v2_{v}.parquet")).groupby("d")}
          for v in VARIANTS}

    S = {"main": dict(commission=hb.COMMISSION, tax=hb.TAX, slip_ticks=hb.SLIP_TICKS),
         "gross": dict(commission=0.0, tax=0.0, slip_ticks=0),
         "tax015": dict(commission=hb.COMMISSION, tax=0.0015, slip_ticks=hb.SLIP_TICKS),
         "slip0": dict(commission=hb.COMMISSION, tax=hb.TAX, slip_ticks=0)}
    plan = [("MAIN", s) for s in S] + [(v, s) for v in ("BASE", "FILT", "EXIT")
                                       for s in ("main", "gross")]
    ser = {(p, v, s): [] for p in hb.POPS for v, s in plan}
    logs = {p: [] for p in hb.POPS}
    comp = {p: hb.CAPITAL for p in hb.POPS}
    curve = {p: [] for p in hb.POPS}

    for day in test_days:
        k = pos_of[day]
        mem = [c for c in codes if c in iv and member_index(iv[c], day)]
        pops = hb.populations(day, cal[k - 1], cal[k - 2], mem, D, bmask)
        for p in hb.POPS:
            pr = pops[p]
            cands = {}
            for v in VARIANTS:
                g = tr[v].get(day)
                cands[v] = [] if g is None or not pr else [
                    (pr[x.code], x.code, x.em, x.ep,
                     None if x.hm != x.hm or x.hm is None else int(x.hm),
                     None if x.hp != x.hp or x.hp is None else float(x.hp), x.xm, x.xp)
                    for x in g[g["code"].isin(pr.keys())].itertuples(index=False)]
            for v, s in plan:
                cash, done = simulate_day_v2(hb.CAPITAL, cands[v], **S[s])
                ser[(p, v, s)].append(cash / hb.CAPITAL - 1)
                if v == "MAIN" and s == "main":
                    logs[p].extend((str(day),) + t for t in done)
            c1, _ = simulate_day_v2(comp[p], cands["MAIN"], **S["main"])
            comp[p] = c1
            curve[p].append(c1)

    reps = args.resamples
    arr = {key: np.array(v) for key, v in ser.items()}
    tests = [(f"H{i + 1}", f"{p} MAIN > 0", arr[(p, "MAIN", "main")]) for i, p in enumerate(hb.POPS)]
    tests += [(f"H{i + 6}", f"{p} MAIN − BASE", arr[(p, "MAIN", "main")] - arr[(p, "BASE", "main")])
              for i, p in enumerate(hb.POPS)]
    sums = [bb.summarize(x, hb.BLOCK, reps, hb.SEED) for _, _, x in tests]
    qs = bb.bh_fdr([s.get("p", 1.0) for s in sums])
    main = [{"id": h, "label": lab, **s, "q": q, "verdict": bb.verdict(s, q)}
            for (h, lab, _), s, q in zip(tests, sums, qs)]

    half = np.array(test_days, dtype="datetime64[D]") < np.datetime64(hb.HALF_SPLIT)
    summ = lambda x: bb.summarize(x, hb.BLOCK, reps, hb.SEED)  # noqa: E731
    aux = {}
    for p in hb.POPS:
        a = lambda v, s: arr[(p, v, s)]  # noqa: E731
        lg = logs[p]
        pnl = np.array([t[7] for t in lg]) if lg else np.array([])
        ret = np.array([t[7] / (t[4] * t[5]) for t in lg]) if lg else np.array([])
        gret = np.array([t[6] / t[5] - 1 for t in lg]) if lg else np.array([])
        days_list = [str(d) for d in test_days]
        below = [days_list[i] for i, x in enumerate(curve[p]) if x < hb.PER_POSITION]
        aux[p] = {
            "MAIN_gross": summ(a("MAIN", "gross")),
            "MAIN_minus_BASE_gross": summ(a("MAIN", "gross") - a("BASE", "gross")),
            "BASE_main": summ(a("BASE", "main")),
            "FILT_minus_BASE": summ(a("FILT", "main") - a("BASE", "main")),
            "EXIT_minus_BASE": summ(a("EXIT", "main") - a("BASE", "main")),
            "FILT_minus_BASE_gross": summ(a("FILT", "gross") - a("BASE", "gross")),
            "EXIT_minus_BASE_gross": summ(a("EXIT", "gross") - a("BASE", "gross")),
            "FILT_main": summ(a("FILT", "main")), "EXIT_main": summ(a("EXIT", "main")),
            "tax015": summ(a("MAIN", "tax015")), "slip0": summ(a("MAIN", "slip0")),
            "half1": summ(a("MAIN", "main")[half]), "half2": summ(a("MAIN", "main")[~half]),
            "trades": len(lg), "trades_per_day": len(lg) / len(test_days),
            "win_rate": float((pnl > 0).mean()) if len(pnl) else None,
            "mean_trade_ret": float(ret.mean()) if len(ret) else None,
            "mean_trade_gross_px": float(gret.mean()) if len(gret) else None,
            "partial_rate": float(np.mean([t[8] for t in lg])) if lg else None,
            "median_hold_min": float(np.median([t[3] - t[2] for t in lg])) if lg else None,
            "compound_final": comp[p], "compound_mdd": hb.max_drawdown([hb.CAPITAL] + curve[p]),
            "compound_below_2m": below[0] if below else None,
            "days_with_trade": int((a("MAIN", "main") != 0).sum()),
        }
    fstats = json.load(open(os.path.join(W, "v2_filter_stats.json"), encoding="utf-8"))
    run_id = uuid.uuid4().hex[:8]
    result = {"prereg": {"path": "docs/PREREGISTRATION_HAMA2.md", "sha256": sha},
              "run_id": run_id, "generated_at": datetime.now().isoformat(timespec="seconds"),
              "period": [str(start), str(end)], "test_days": len(test_days),
              "excluded_days": sorted(str(d) for d in bad if start <= d <= end),
              "filter_stats": fstats, "resamples": reps, "main": main, "aux": aux,
              "series": {f"{p}|{v}|{s}": ser[(p, v, s)] for (p, v, s) in ser},
              "compound_curve": curve, "days": [str(d) for d in test_days]}
    os.makedirs(hb.OUT_DIR, exist_ok=True)
    path = os.path.join(hb.OUT_DIR, f"hama2-{run_id}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=1, default=float)
    print(f"\n결과: {path}")
    for r in main:
        print(f"  {r['id']:<4}{r['label']:<16} 평균 {r['mean'] * 100:+.4f}% "
              f"[{r['ci95'][0] * 100:+.4f}, {r['ci95'][1] * 100:+.4f}] q={r['q']:.4f} {r['verdict']}")


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:                                    # noqa: BLE001
            pass
    p = argparse.ArgumentParser(description="사전등록 HAMA2 백테스트")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    r = sub.add_parser("run")
    r.add_argument("--resamples", type=int, default=hb.RESAMPLES)
    args = p.parse_args(argv)
    {"build": cmd_build, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    main()
