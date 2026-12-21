# -*- coding: utf-8 -*-
"""편입 종목 소급 — 지수 구성 변경으로 새로 들어온 종목의 과거 데이터를 채운다.

왜
--
일일 적재는 **날짜마다 그날의 명단**(`universe_on`)만 받는다. 그래서 막 편입된 종목은
편입 전 날짜의 1분봉·정규장 일봉·체결량이 없다. 2026-12-21 실측(12/11 정기변경 편입
27종목):

- KRX 1분봉: 기존 종목은 2026-08-03부터 약 91거래일, 편입 종목은 12/14부터 5일
- 편입 시행일(12/11) 봉도 없다 — 이력 갱신(`universe refresh`)은 16:10 적재의 마지막
  단계이고 이력 끝이 어제라, 시행일 적재는 옛 명단으로 돈다
- 일봉 이력이 아예 없는 종목 3개(000500·031210·353200)
- 체결량 UN: 기존 종목은 2025-03-04부터, 편입 종목은 12/14부터
- **NXT 1분봉**: 편입 종목 중 13종목이 NXT에서 거래되는데, NX 체결량·NXT 커버리지
  이력이 없어 `nxt_traded` 판정에서 빠졌다. 그 종목의 확정 봉에는 NXT 거래량이 경고 없이
  빠진다(`NXT_VOLUME_MISSING`도 붙지 않는다)

무엇을 하나
----------
1. 편입 종목 찾기 — 지금 명단 중 마지막 구성 구간의 시작일이 소급 시작일 뒤인 종목
2. 소급 시작일 — 기준 종목(005930) KRX 1분봉의 첫날. KIS 1분봉은 약 1년 전까지만 주므로
   오늘 − 360일보다 앞이면 그날로 당긴다
3. NXT 거래 확인 — 종목마다 KIS NX 1분봉 한 페이지. 봉이 오면 NXT 거래 종목이다
4. 단계(각각 기존 명령, 종목 지정):
   ① KRX 1분봉 catchup ② NXT 1분봉 catchup(거래 종목만, 2026-08-03부터 — 기존 종목의
   NXT 거래량 정의 경계) ③ 일봉 이력이 소급 시작일 뒤에서 시작하는 종목만 일봉 build
   ③' 일봉 이력은 있지만 소급 구간이 빈 종목은 그 구간만 build
   ④ 정규장 복원(9/14 이후) ⑤ 8/3~9/11 NXT 거래량(저장한 1분봉만, `--no-fetch`)
   ⑥ 체결량 UN(넥스트레이드 개시일부터)
5. 장부(`data/manifests/universe_backfill_state.json`) — 종목마다 편입일·소급 구간·단계
   결과. 모든 단계가 0·9·4(데이터 공백, 예: 거래정지)면 끝난 것으로 적고 다시 하지 않는다.
   API 실패(5) 등이 있으면 다음 실행이 그 종목을 다시 본다. 편입일이 바뀌면(편출 뒤 재편입)
   다시 한다

언제 도나
--------
16:10 잠정 적재의 마지막(`universe refresh` 다음) 선택 단계. 편입 종목이 없으면 바로
끝난다. 정기변경 다음 날 refresh가 이력을 늘리면 그날 저녁에 소급이 돈다.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta

from ..domain.ids import KST

__all__ = ["STATE_FILE", "KIS_MINUTE_HORIZON_DAYS", "DONE_EXITS", "COVERED_RATIO",
           "backfill_since", "find_joiners", "pending_joiners", "backfill_steps",
           "load_state", "save_state", "probe_nxt", "daily_history_start",
           "daily_gap_codes",
           "minute_days", "uncovered"]

#: KIS 1분봉이 주는 과거 범위(약 1년, `kis_minute` 머리말) — 여유를 둔다
KIS_MINUTE_HORIZON_DAYS = 360
#: 기준 종목 1분봉 거래일의 이 비율 이상이면 이미 갖고 있다고 본다 — 예전 편입 종목은
#: 편입 전 구간을 이미 받아 둔 경우가 많다(2026-12-21 실측: 6월 편입 19종목 모두 318일)
COVERED_RATIO = 0.9
#: 끝난 것으로 보는 종료 코드 — 0 성공, 9 부분 성공, 4 데이터 공백(거래정지 등)
DONE_EXITS = (0, 9, 4)
#: 정규장 복원 시작일(애프터마켓 시행)
REGULAR_FROM_MINUTE_START = date(2026, 9, 14)
#: 정규장 일봉 거래량에 NXT가 들어가는 첫날(봉 기준 bars-1.0 — 그 전은 KRX만). NXT
#: 1분봉·9/14 전 NXT 거래량 소급은 이날부터만 한다(기존 종목과 같은 정의)
NXT_VOLUME_FROM = date(2026, 8, 3)
#: 넥스트레이드 개시일 — 체결량 UN 소급 시작
NXT_START = date(2025, 3, 4)
DEFAULT_PROBE = "KRX:005930"


def _state_path(store=None) -> str:
    from ..storage.parquet_store import ParquetStore
    store = store or ParquetStore()
    return os.path.join(store.root, "manifests", "universe_backfill_state.json")


STATE_FILE = "data/manifests/universe_backfill_state.json"


def load_state(path: str = None) -> dict:
    path = path or _state_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data.setdefault("codes", {})
    return data


def save_state(state: dict, path: str = None) -> str:
    path = path or _state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, default=str)
    os.replace(tmp, path)
    return path


# ── 1. 소급 시작일 ─────────────────────────────────────────────

def backfill_since(today: date, store=None, probe: str = DEFAULT_PROBE) -> date:
    """기준 종목 KRX 1분봉의 첫날 — KIS 범위(오늘 − 360일)보다 앞이면 그날."""
    import pyarrow.dataset as ds

    from ..domain.errors import NoInputDataError
    from ..storage.parquet_store import ParquetStore

    floor = today - timedelta(days=KIS_MINUTE_HORIZON_DAYS)
    store = store or ParquetStore()
    try:
        t = store.read_arrow(
            "silver", "bar_coverage", columns=["trading_date"],
            filters=((ds.field("dataset") == "minute") & (ds.field("period_min") == 1)
                     & (ds.field("security_id") == probe)))
        days = t.column("trading_date").to_pylist()
    except NoInputDataError:
        days = []
    first = min(days) if days else floor
    return max(first, floor)


# ── 2. 편입 종목 ───────────────────────────────────────────────

def find_joiners(current_codes, intervals: dict, since: date) -> dict:
    """{코드: 편입일} — 지금 명단 중 마지막 구성 구간이 `since` 뒤에 시작한 종목.

    `intervals`는 `flat_intervals()` 모양 `{security_id: [(지수, 시작, 종료|None) …]}`.
    이력에 없는 종목(명단 파일이 이력보다 새로움)은 편입일을 모르므로 None — 소급한다.
    같은 날 지수만 옮긴 종목(코스닥150 → 코스피200)은 구간이 이어지므로 편입이 아니다.
    """
    out = {}
    for code in sorted({str(c).split(":")[-1] for c in current_codes}):
        ivs = sorted(intervals.get(f"KRX:{code}", []), key=lambda x: x[1])
        if not ivs:
            out[code] = None
            continue
        # 이어진 구간(앞 구간 종료 = 다음 구간 시작)은 하나로 본다
        start = ivs[-1][1]
        for _idx, s, e in reversed(ivs[:-1]):
            if e is not None and e >= start:
                start = min(start, s)
            else:
                break
        if start > since:
            out[code] = start
    return out


def pending_joiners(joiners: dict, state: dict, since: date) -> dict:
    """장부에 끝난 기록이 없거나, 편입일·소급 시작일이 달라진 종목."""
    out = {}
    for code, joined in joiners.items():
        rec = state.get("codes", {}).get(code) or {}
        same = (rec.get("joined") == (joined.isoformat() if joined else None)
                and rec.get("since") == since.isoformat())
        if not (same and rec.get("completed_at")):
            out[code] = joined
    return out


def minute_days(codes, since: date, store=None, probe: str = DEFAULT_PROBE) -> dict:
    """{security_id: `since` 이후 KRX 정규장 1분봉이 있는 거래일 수} — 기준 종목 포함."""
    import pyarrow.dataset as ds

    from ..domain.errors import NoInputDataError
    from ..storage.parquet_store import ParquetStore

    store = store or ParquetStore()
    ids = sorted({f"KRX:{str(c).split(':')[-1]}" for c in codes} | {probe})
    out = {sid: 0 for sid in ids}
    try:
        t = store.read_arrow(
            "silver", "bar_coverage", columns=["security_id", "trading_date"],
            filters=((ds.field("dataset") == "minute") & (ds.field("period_min") == 1)
                     & (ds.field("session") == "REGULAR")
                     & (ds.field("trading_date") >= since)
                     & ds.field("security_id").isin(ids)))
    except NoInputDataError:
        return out
    seen = set(zip(t.column("security_id").to_pylist(), t.column("trading_date").to_pylist()))
    for sid, _d in seen:
        out[sid] += 1
    return out


def uncovered(joiners: dict, days: dict, probe: str = DEFAULT_PROBE) -> dict:
    """편입 종목 중 1분봉 거래일이 기준 종목의 `COVERED_RATIO` 미만인 것."""
    need = days.get(probe, 0) * COVERED_RATIO
    return {c: j for c, j in joiners.items() if days.get(f"KRX:{c}", 0) < need}


# ── 3. NXT 거래 확인 ───────────────────────────────────────────

def probe_nxt(codes, source=None) -> dict:
    """{코드: True/False/None} — KIS NX 1분봉 한 페이지. None은 확인 실패(응답 오류)."""
    from .kis_minute import KisMinuteSource

    source = source or KisMinuteSource()
    token = source.token()
    out = {}
    for code in codes:
        try:
            res = source.fetch_security(f"NXT:{code}", token=token, max_pages=1)
        except Exception:                      # noqa: BLE001 — 확인 실패는 None
            out[code] = None
            continue
        if res.bars:
            out[code] = True
        elif getattr(res, "stop_reason", None) == "EMPTY_PAGE":
            out[code] = False
        else:
            out[code] = None
    return out


def daily_history_start(codes, store=None) -> dict:
    """{코드: 정규장 일봉 첫날 또는 None}."""
    import pyarrow.dataset as ds

    from ..bar_standard import read_standard_daily
    from ..domain.errors import NoInputDataError

    ids = [f"KRX:{c}" for c in codes]
    out = {c: None for c in codes}
    try:
        t = read_standard_daily(store, columns=["security_id", "trading_date"],
                                filters=ds.field("security_id").isin(ids))
    except NoInputDataError:
        return out
    for sid, d in zip(t.column("security_id").to_pylist(),
                      t.column("trading_date").to_pylist()):
        c = sid.split(":")[-1]
        if out.get(c) is None or d < out[c]:
            out[c] = d
    return out


# ── 4. 단계 ────────────────────────────────────────────────────

def daily_gap_codes(codes, since: date, store=None, probe: str = DEFAULT_PROBE) -> list:
    """일봉(어떤 price_scope든)이 소급 구간에서 기준 종목 날의 90% 미만인 종목.

    일일 적재는 그날 명단만 받으므로, 예전에 일봉 이력을 받아 둔 종목도 편입 전 구간이
    비어 있다(2026-12-22 실측: 12/11 편입 24종목이 9/28~12/07 일봉 0행). 이력이 아예
    없거나 소급 시작일 뒤에서 시작하는 종목(전체 build 대상)도 여기 들어온다 — 부르는
    쪽이 빼고 쓴다."""
    import pyarrow.dataset as ds

    from ..domain.errors import NoInputDataError
    from ..storage.parquet_store import ParquetStore

    store = store or ParquetStore()
    ids = [f"KRX:{c}" for c in codes] + [probe]
    try:
        t = store.read_arrow(
            "silver", "daily_bars", columns=["security_id", "trading_date"],
            filters=ds.field("security_id").isin(ids) & (ds.field("trading_date") >= since))
    except NoInputDataError:
        return sorted(codes)
    days = {}
    for sid, d in zip(t.column("security_id").to_pylist(),
                      t.column("trading_date").to_pylist()):
        days.setdefault(sid, set()).add(d)
    need = len(days.get(probe, ())) * COVERED_RATIO
    return sorted(c for c in codes if len(days.get(f"KRX:{c}", ())) < need)


def backfill_steps(codes, since: date, today: date, nxt_codes=(),
                   build_codes=(), gap_codes=()) -> list:
    """편입 종목 소급 순서. 순수 함수 — 테스트 대상. `--run-id`는 실행하는 쪽이 붙인다."""
    codes = sorted(codes)
    if not codes:
        return []
    joined = ",".join(codes)
    span = max((today - since).days + 1, 10)
    catchup = ["minute-cache", "catchup", "--period", "1", "--since", f"{since}",
               "--days", str(span)]
    steps = [catchup + ["--codes", joined]]
    nxt_since = max(since, NXT_VOLUME_FROM)
    if nxt_codes:
        steps.append(["minute-cache", "catchup", "--period", "1", "--since", f"{nxt_since}",
                      "--days", str(max((today - nxt_since).days + 1, 10)),
                      "--venue", "NXT", "--codes", ",".join(sorted(nxt_codes))])
    if build_codes:
        steps.append(["daily-cache", "build", "--codes", ",".join(sorted(build_codes))])
    gap_codes = sorted(set(gap_codes) - set(build_codes))
    if gap_codes:
        steps.append(["daily-cache", "build", "--codes", ",".join(gap_codes),
                      "--start", f"{since}", "--end", f"{today}"])
    steps.append(["daily-cache", "regular-from-minute", "--codes", joined,
                  "--start", f"{max(since, REGULAR_FROM_MINUTE_START)}",
                  "--end", f"{today}"])
    if nxt_codes and nxt_since < REGULAR_FROM_MINUTE_START:
        steps.append(["daily-cache", "nxt-history", "--codes", ",".join(sorted(nxt_codes)),
                      "--start", f"{nxt_since}", "--no-fetch"])
    steps.append(["trade-sides", "daily", "--codes", joined, "--since", f"{NXT_START}"])
    return steps


def now_kst() -> datetime:
    return datetime.now(tz=KST)
