#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HAMA·HAMA2 백테스트 — 특정일 매매 내역 조회.

백테스트와 **같은 함수**(`hama_backtest.populations`, `hama2_backtest.simulate_day_v2`)로
그날 하루를 다시 돌려 체결 하나하나를 보여준다. 입력은 작업 폴더(`work/hama_backtest/`)의
매매 후보·일별 값이고, 원본 `data/silver`는 읽지 않는다(P4의 B 게이트만 기준 일봉을 읽는다 — 읽기 전용).

    python tools/hama_daylog.py --date 2026-03-12                      # P1, MAIN(필터+분할 매도), 1천만원
    python tools/hama_daylog.py --date 2026-03-12 --pop P1,P3 --variant BASE   # BASE = HAMA 원래 규칙
    python tools/hama_daylog.py --date 2026-03-12 --timeline --show-pop
    python tools/hama_daylog.py --date 2025-10-15 --compound          # 누적 자산 기준(그날 시작 자산)
    python tools/hama_daylog.py --list                                 # 조회 가능한 날짜

변형: MAIN(RSI·MACD 필터 + MA5 50% 분할 매도) · BASE(=HAMA) · FILT(필터만) · EXIT(분할 매도만)
비용: main(수수료·세금·1호가) · gross(비용 0) · tax015 · slip0
출력: 화면 + `work/hama_backtest/daylog/{날짜}_{모집단}_{변형}_{비용}.csv`
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import sys
from datetime import date, datetime, timedelta

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_BASE, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import hama_backtest as hb  # noqa: E402
import hama2_backtest as h2  # noqa: E402

DAYLOG_DIR = os.path.join(hb.WORK, "daylog")
COSTS = {"main": dict(commission=hb.COMMISSION, tax=hb.TAX, slip_ticks=hb.SLIP_TICKS),
         "gross": dict(commission=0.0, tax=0.0, slip_ticks=0),
         "tax015": dict(commission=hb.COMMISSION, tax=0.0015, slip_ticks=hb.SLIP_TICKS),
         "slip0": dict(commission=hb.COMMISSION, tax=hb.TAX, slip_ticks=0)}
POP_LABEL = {"U0": "기준 유니버스", "P1": "당일 장초 급등", "P2": "전일 거래량 급증",
             "P3": "전일 급등", "P4": "전일 B 스캐너"}
POP_METRIC = {"U0": ("전일 거래대금", "krw"), "P1": ("09:30 상승률", "pct"),
              "P2": ("전일 거래량 배수", "x"), "P3": ("전일 상승률", "pct"), "P4": ("전일 RVOL", "x")}
KIND_LABEL = {"dead": "데드크로스", "force": "15:15 강제", "last": "마지막 봉"}


def clock(day: date, minute) -> str:
    """09:00 기준 분 → 실제 시각(장 시작이 늦춰진 날은 이동분을 더한다)."""
    if minute is None:
        return ""
    from cvd_obv.domain.session_shift import shift_of
    t = datetime(day.year, day.month, day.day, 9, 0) + shift_of(day) + timedelta(minutes=int(minute))
    return t.strftime("%H:%M")


def build_trades(cands, log):
    """체결 기록 → 거래(포지션) 단위 행. 미진입은 따로 돌려준다."""
    rows, skipped = {}, []
    for ev in log:
        k = ev["trade"]
        prio, code, em, ep, hm, hp, xm, xp = cands[k]
        if ev["action"] == "미진입":
            skipped.append({"code": code, "minute": ev["minute"], "price": ev["price"],
                            "cash": ev["cash"]})
            continue
        r = rows.setdefault(k, {"code": code, "prio": prio, "buy_min": None, "buy_px": None,
                                "qty": 0, "cost": 0.0, "half_min": None, "half_px": None,
                                "half_qty": 0, "exit_min": None, "exit_px": None, "exit_qty": 0,
                                "proceeds": 0.0})
        if ev["action"] == "매수":
            r.update(buy_min=ev["minute"], buy_px=ev["price"], qty=ev["qty"], cost=-ev["amount"])
        elif ev["action"] == "분할매도":
            r.update(half_min=ev["minute"], half_px=ev["price"], half_qty=ev["qty"])
            r["proceeds"] += ev["amount"]
        else:
            r.update(exit_min=ev["minute"], exit_px=ev["price"], exit_qty=ev["qty"])
            r["proceeds"] += ev["amount"]
    out = []
    for k, r in rows.items():
        r["pnl"] = r["proceeds"] - r["cost"]
        r["ret"] = r["pnl"] / r["cost"] if r["cost"] else 0.0
        r["kind"] = None
        out.append((k, r))
    out.sort(key=lambda x: (x[1]["buy_min"], x[1]["prio"]))
    return out, skipped


def _fmt_metric(pop, prio):
    v = -prio
    unit = POP_METRIC[pop][1]
    if unit == "pct":
        return f"{v * 100:+.2f}%"
    if unit == "krw":
        return f"{v / 1e8:,.0f}억"
    return f"{v:.2f}배"


def latest_result(prefix):
    files = sorted(glob.glob(os.path.join(hb.OUT_DIR, f"{prefix}-*.json")), key=os.path.getmtime)
    return files[-1] if files else None


def start_cash_compound(variant, pop, day):
    """누적 자산 기준 그날 시작 자산 — MAIN은 HAMA2 결과, BASE는 HAMA 결과의 곡선."""
    if variant == "MAIN":
        path = latest_result("hama2")
        key = None
    elif variant == "BASE":
        path = latest_result("hama")
        key = f"{pop}|main"
    else:
        raise SystemExit("--compound 는 MAIN(HAMA2)·BASE(HAMA)만 됩니다 — 누적 곡선이 저장된 변형")
    if not path:
        raise SystemExit("누적 곡선이 있는 결과 JSON이 없습니다 — 백테스트를 먼저 실행하세요")
    r = json.load(open(path, encoding="utf-8"))
    days = r["days"]
    curve = r["compound_curve"][pop] if key is None else r["equity_curves"][key]
    i = days.index(str(day))
    return (hb.CAPITAL if i == 0 else curve[i - 1]), os.path.basename(path)


def stored_return(variant, pop, cost, day):
    """HAMA2 결과 JSON에 저장된 그날 수익률(매일 재시작 기준) — 대조용."""
    path = latest_result("hama2")
    if not path:
        return None, None
    r = json.load(open(path, encoding="utf-8"))
    key = f"{pop}|{variant}|{cost}"
    if key not in r.get("series", {}) or str(day) not in r["days"]:
        return None, os.path.basename(path)
    return r["series"][key][r["days"].index(str(day))], os.path.basename(path)


def load_context(day, need_b):
    import pandas as pd
    from cvd_obv.universe import flat_intervals, member_index
    daily = pd.read_parquet(os.path.join(hb.WORK, "daily.parquet")).sort_values(["code", "d"])
    daily["vbase"] = daily.groupby("code")["volume"].transform(
        lambda s: s.shift(1).rolling(hb.RVOL_BASE, min_periods=hb.RVOL_BASE).mean())
    cal = sorted(daily["d"].unique())
    if day not in cal:
        raise SystemExit(f"{day} 는 저장된 1분봉에 없는 날입니다 — --list 로 확인하세요")
    k = cal.index(day)
    prev, prev2 = cal[k - 1], cal[k - 2]
    sub = daily[daily["d"].isin([day, prev, prev2])]
    D = {(x.code, x.d): {"close": x.close, "volume": x.volume, "value": x.value,
                         "c0929": x.c0929, "vbase": x.vbase} for x in sub.itertuples(index=False)}
    iv = flat_intervals()
    codes = sorted(daily["code"].unique())
    members = [c for c in codes if c in iv and member_index(iv[c], day)]
    bmask = hb._b_prev_mask(members, [prev]) if need_b else {}
    return hb.populations(day, prev, prev2, members, D, bmask), prev


def test_days():
    path = latest_result("hama2") or latest_result("hama")
    if not path:
        return []
    return json.load(open(path, encoding="utf-8"))["days"]


def main(argv=None):
    import pandas as pd
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:                                    # noqa: BLE001
            pass
    p = argparse.ArgumentParser(description="HAMA 백테스트 특정일 매매 내역")
    p.add_argument("--date", help="YYYY-MM-DD")
    p.add_argument("--pop", default="P1", help="U0,P1,P2,P3,P4 (쉼표로 여러 개, all)")
    p.add_argument("--variant", default="MAIN", choices=list(h2.VARIANTS))
    p.add_argument("--cost", default="main", choices=list(COSTS))
    p.add_argument("--compound", action="store_true", help="누적 자산 기준 시작 자산")
    p.add_argument("--start-cash", type=float, help="시작 자산 직접 지정(원)")
    p.add_argument("--timeline", action="store_true", help="체결을 시각 순으로 모두 보여준다")
    p.add_argument("--show-pop", action="store_true", help="그날 모집단 종목과 순위 기준값")
    p.add_argument("--no-csv", action="store_true")
    p.add_argument("--list", action="store_true", help="조회 가능한(검정에 쓴) 날짜")
    args = p.parse_args(argv)

    if args.list:
        days = test_days()
        print(f"검정 날짜 {len(days)}일: {days[0]} ~ {days[-1]}" if days else "결과 JSON이 없습니다")
        by_month = {}
        for d in days:
            by_month.setdefault(d[:7], []).append(d[8:])
        for mth, ds in by_month.items():
            print(f"  {mth}: {' '.join(ds)}")
        return 0
    if not args.date:
        p.error("--date 가 필요합니다 (또는 --list)")
    day = date.fromisoformat(args.date)
    pops_req = list(hb.POPS) if args.pop == "all" else [x.strip().upper() for x in args.pop.split(",")]
    bad = [x for x in pops_req if x not in hb.POPS]
    if bad:
        p.error(f"모집단 이름 오류: {bad}")
    if str(day) not in test_days():
        print(f"  ⚠ {day} 는 검정 날짜가 아닙니다(장 시작 지연일·기간 밖). 참고용으로만 보세요")

    from cvd_obv.universe import _security_master_names
    names = _security_master_names()
    pops, prev = load_context(day, "P4" in pops_req)
    tr = pd.read_parquet(os.path.join(hb.WORK, f"v2_{args.variant}.parquet"),
                         filters=[("d", "==", day)])
    os.makedirs(DAYLOG_DIR, exist_ok=True)

    for pop in pops_req:
        pr = pops[pop]
        cands = [(pr[x.code], x.code, x.em, x.ep,
                  None if x.hm != x.hm or x.hm is None else int(x.hm),
                  None if x.hp != x.hp or x.hp is None else float(x.hp), x.xm, x.xp)
                 for x in tr[tr["code"].isin(pr.keys())].itertuples(index=False)]
        kinds = {k: x.kind for k, x in enumerate(
            tr[tr["code"].isin(pr.keys())].itertuples(index=False))}
        if args.start_cash:
            cash0, src = float(args.start_cash), "직접 지정"
        elif args.compound:
            cash0, src = start_cash_compound(args.variant, pop, day)
            src = f"누적 자산({src})"
        else:
            cash0, src = float(hb.CAPITAL), "매일 1천만원 재시작"
        log = []
        cash1, done = h2.simulate_day_v2(cash0, cands, **COSTS[args.cost], log=log)
        trades, skipped = build_trades(cands, log)
        ret = cash1 / cash0 - 1 if cash0 else 0.0

        print(f"\n■ {day} · {pop} {POP_LABEL[pop]} · {args.variant} · 비용 {args.cost}")
        print(f"  시작 자산 {cash0:,.0f}원({src}) → 종료 {cash1:,.0f}원 · "
              f"손익 {cash1 - cash0:+,.0f}원 ({ret * 100:+.3f}%)")
        print(f"  모집단 {len(pr)}종목 · 매매 후보 {len(cands)}건 · 체결 {len(trades)}건 · "
              f"현금 부족 미진입 {len(skipped)}건")
        if not (args.compound or args.start_cash):
            st, f = stored_return(args.variant, pop, args.cost, day)
            if st is not None:
                same = abs(st - ret) < 1e-9
                print(f"  백테스트 저장값({f}) {st * 100:+.3f}% — {'일치' if same else '불일치!'}")

        if args.show_pop:
            name, _ = POP_METRIC[pop]
            order = sorted(pr, key=lambda c: (pr[c], c))
            print(f"  모집단 순위 ({name}, 전일 {prev}):")
            for i, c in enumerate(order[:40], 1):
                print(f"   {i:>3}. {c[4:]} {names.get(c[4:], ''):<14} {_fmt_metric(pop, pr[c])}")
            if len(order) > 40:
                print(f"   … 외 {len(order) - 40}종목")

        if trades:
            print(f"  {'매수':>5} {'종목':<20} {'수량':>6} {'매수가':>10} "
                  f"{'분할매도':>16} {'전량매도':>22} {'손익(원)':>12} {'수익률':>8}")
            for k, r in trades:
                code = r["code"][4:]
                nm = f"{code} {names.get(code, '')}"[:20]
                half = (f"{clock(day, r['half_min'])} {r['half_qty']}주@{r['half_px']:,.0f}"
                        if r["half_min"] is not None else "-")
                kind = KIND_LABEL.get(kinds.get(k), "")
                full = (f"{clock(day, r['exit_min'])} {r['exit_qty']}주@{r['exit_px']:,.0f} {kind}"
                        if r["exit_min"] is not None else "-")
                print(f"  {clock(day, r['buy_min']):>5} {nm:<20} {r['qty']:>6,} {r['buy_px']:>10,.0f} "
                      f"{half:>16} {full:>22} {r['pnl']:>+12,.0f} {r['ret'] * 100:>+7.2f}%")
            wins = sum(1 for _, r in trades if r["pnl"] > 0)
            pnl_sum = sum(r["pnl"] for _, r in trades)
            print(f"  승 {wins} / 패 {len(trades) - wins} · 거래 손익 합 {pnl_sum:+,.0f}원")
        if skipped:
            codes = ", ".join(f"{clock(day, s['minute'])} {s['code'][4:]}" for s in skipped[:10])
            print(f"  미진입(현금 부족): {codes}{' …' if len(skipped) > 10 else ''}")

        if args.timeline:
            print("  체결 시각 순:")
            for ev in log:
                code = ev["code"][4:]
                print(f"   {clock(day, ev['minute'])} {ev['action']:<5} {code} "
                      f"{names.get(code, ''):<12} {ev['qty']:>6,}주 @{ev['price']:>10,.0f} "
                      f"금액 {ev['amount']:>+13,.0f} · 현금 {ev['cash']:>12,.0f}")

        if not args.no_csv:
            path = os.path.join(DAYLOG_DIR, f"{day}_{pop}_{args.variant}_{args.cost}.csv")
            with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                w.writerow(["날짜", "모집단", "변형", "비용", "종목코드", "종목명", "매수시각", "수량",
                            "매수가", "분할매도시각", "분할수량", "분할매도가", "전량매도시각",
                            "전량수량", "전량매도가", "청산사유", "매수금액", "매도대금", "손익", "수익률"])
                for k, r in trades:
                    code = r["code"][4:]
                    w.writerow([day, pop, args.variant, args.cost, code, names.get(code, ""),
                                clock(day, r["buy_min"]), r["qty"], round(r["buy_px"]),
                                clock(day, r["half_min"]), r["half_qty"] or "",
                                round(r["half_px"]) if r["half_px"] else "",
                                clock(day, r["exit_min"]), r["exit_qty"], round(r["exit_px"]),
                                KIND_LABEL.get(kinds.get(k), ""), round(r["cost"]),
                                round(r["proceeds"]), round(r["pnl"]), round(r["ret"], 6)])
            print(f"  CSV: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
