#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""자동매매 지연 측정 도구 — KIS 실시간 데이터 수신부터 주문 접수까지.

하이킨아시 1분봉 전략을 시스템으로 돌리기 전에 "봉 마감 → 신호 → 주문"에 실제로
얼마나 걸리는지, 실시간으로 만든 1분봉이 백테스트용 KIS 1분봉과 같은지 잰다.

하위 명령
---------
ticks    실시간 체결 웹소켓(H0STCNT0, KRX)을 받아
         - 체결 시각(거래소, 초 단위) → 내 PC 수신까지 지연
         - 봉 마감 뒤 늦게 도착하는 틱 → "봉 확정까지 기다려야 하는 시간"
         - 틱으로 직접 만든 1분봉(작업 폴더에 CSV)
rest-bar REST 1분봉(FHKST03010230)이 분 경계 뒤 몇 초 만에 다음 봉으로 넘어가는지,
         REST 왕복 시간(RTT)은 얼마인지. **조회만 한다(실전 키, 읽기 전용).**
order    **모의투자 전용.** 체결되지 않을 지정가 매수 → 취소 왕복 시간,
         `--fill`이면 시장가 1주 매수·매도 후 체결 확인까지 시간
compare  ticks로 만든 1분봉 ↔ 같은 날 KIS 1분봉(REST로 새로 받아 작업 폴더에 저장)

데이터 위치
-----------
모든 출력은 작업 폴더(기본 `work/latency/`, `--work-dir` 또는 `LATENCY_WORK_DIR`)에만
쓴다. 기존 `data/`(silver 저장소)는 읽지도 쓰지도 않는다 — 작업 폴더가 `data/`
안을 가리키면 오류.

자격증명(.env)
--------------
- 시세(ticks·rest-bar·compare): `KIS_APP_KEY`·`KIS_APP_SECRET` — 토큰은 기존
  `.kis_token.json` 캐시를 함께 쓴다(두 곳에서 발급하면 서로 무효화됨)
- 주문(order): `KIS_MOCK_APP_KEY`·`KIS_MOCK_APP_SECRET`·`KIS_MOCK_ACCOUNT_NO`
  (모의투자 앱키, 계좌 `12345678-01` 형식). 토큰 캐시는 `.kis_mock_token.json`.
  주문은 모의투자 서버 주소로만 나간다(코드에 고정).

해석 주의
---------
- 웹소켓 체결 시각은 **초 단위**라 수신 지연은 ±1초 해상도다. 값은
  "수신 시각 − 체결 초의 시작"이라 실제 지연보다 0~1초 크게 나온다.
- PC 시계 오차는 시작 때 SNTP로 재서 보정한다(실패하면 보정 없이 경고).
- TR ID·필드 순서는 KIS 개발자센터 문서 기준(2026-11 작성 시점) — 응답이 이상하면
  요약의 `field_check`(체결량 합 = 누적거래량 차이)를 먼저 본다.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import socket
import struct
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_BASE, "src"))

KST = timezone(timedelta(hours=9))

REAL_REST = "https://openapi.koreainvestment.com:9443"
MOCK_REST = "https://openapivts.koreainvestment.com:29443"
REAL_WS = "ws://ops.koreainvestment.com:21000"

TR_TICK = "H0STCNT0"                     # 국내주식 실시간 체결가(KRX)
TR_MINUTE = "FHKST03010230"              # 주식일별분봉조회
PATH_MINUTE = "/uapi/domestic-stock/v1/quotations/inquire-time-dailychartprice"
TR_PRICE = "FHKST01010100"
PATH_PRICE = "/uapi/domestic-stock/v1/quotations/inquire-price"
PATH_ORDER = "/uapi/domestic-stock/v1/trading/order-cash"
PATH_CANCEL = "/uapi/domestic-stock/v1/trading/order-rvsecncl"
PATH_CCLD = "/uapi/domestic-stock/v1/trading/inquire-daily-ccld"
#: 모의투자 TR — 매수·매도·정정취소·일별체결조회
MOCK_TR = {"buy": "VTTC0012U", "sell": "VTTC0011U", "cancel": "VTTC0013U",
           "ccld": "VTTC0081R"}

#: H0STCNT0 필드 위치 — 종목코드, 체결시각(HHMMSS), 현재가, 체결량, 누적거래량
F_CODE, F_TIME, F_PRICE, F_VOL, F_CUMVOL = 0, 1, 2, 12, 13
#: 정규장 연속매매(봉 비교 범위)
REGULAR_START, REGULAR_END = "0900", "1520"

DEFAULT_WORK_DIR = os.path.join(_BASE, "work", "latency")
_DATA_DIR = os.path.join(_BASE, "data")


# ─────────────────────────────────────────────────────────────
# 작업 폴더
# ─────────────────────────────────────────────────────────────

def resolve_work_dir(arg: str | None = None) -> str:
    """작업 폴더 절대경로. 기존 `data/` 안이면 거부한다."""
    path = os.path.abspath(arg or os.environ.get("LATENCY_WORK_DIR") or DEFAULT_WORK_DIR)
    data = os.path.abspath(_DATA_DIR)
    if os.path.normcase(path) == os.path.normcase(data) or \
            os.path.normcase(path).startswith(os.path.normcase(data) + os.sep):
        raise SystemExit(f"작업 폴더가 기존 data/ 안입니다: {path} — 다른 폴더를 지정하세요")
    return path


def day_dir(work_dir: str, day: str) -> str:
    path = os.path.join(work_dir, day)
    os.makedirs(path, exist_ok=True)
    return path


# ─────────────────────────────────────────────────────────────
# 순수 함수 (테스트 대상)
# ─────────────────────────────────────────────────────────────

def parse_ws_frame(text: str):
    """웹소켓 메시지 → ("json", dict) | ("data", tr_id, [필드 리스트...]) | ("enc", tr_id, raw).

    데이터 프레임: `0|H0STCNT0|003|f^f^...` — 셋째 칸이 레코드 수, 레코드는 이어 붙어 온다.
    """
    if not text:
        return ("unknown", text)
    if text[0] in "01" and text.count("|") >= 3:
        enc, tr_id, count, body = text.split("|", 3)
        if enc == "1":
            return ("enc", tr_id, body)
        fields = body.split("^")
        n = max(int(count or 1), 1)
        if len(fields) % n:
            return ("bad", tr_id, f"필드 {len(fields)}개를 레코드 {n}개로 나눌 수 없음")
        size = len(fields) // n
        return ("data", tr_id, [fields[i * size:(i + 1) * size] for i in range(n)])
    try:
        return ("json", json.loads(text))
    except ValueError:
        return ("unknown", text)


def tick_from_fields(fields, recv_epoch: float):
    """H0STCNT0 레코드 → 틱 dict. 형식이 맞지 않으면 None."""
    try:
        hhmmss = fields[F_TIME]
        if len(hhmmss) != 6 or not hhmmss.isdigit():
            return None
        return {"code": fields[F_CODE], "hhmmss": hhmmss,
                "price": int(fields[F_PRICE]), "vol": int(fields[F_VOL]),
                "cumvol": int(fields[F_CUMVOL]), "recv": recv_epoch}
    except (IndexError, ValueError):
        return None


def kst_epoch(day: str, hhmmss: str) -> float:
    """YYYYMMDD + HHMMSS(KST) → epoch 초."""
    dt = datetime.strptime(day + hhmmss, "%Y%m%d%H%M%S").replace(tzinfo=KST)
    return dt.timestamp()


def percentiles(values, ps=(50, 90, 95, 99)):
    """최근접 순위 백분위. 빈 입력이면 {}."""
    vals = sorted(values)
    if not vals:
        return {}
    out = {"n": len(vals), "min": vals[0], "max": vals[-1]}
    for p in ps:
        k = max(0, min(len(vals) - 1, math.ceil(p / 100 * len(vals)) - 1))
        out[f"p{p}"] = vals[k]
    return out


def tick_size(price: int) -> int:
    """KRX 호가단위(2023-01 개편, 코스피·코스닥 공통)."""
    for limit, unit in ((2000, 1), (5000, 5), (20000, 10), (50000, 50),
                        (200000, 100), (500000, 500)):
        if price < limit:
            return unit
    return 1000


def floor_to_tick(price: float) -> int:
    p = int(price)
    unit = tick_size(p)
    return p - p % unit


class BarBuilder:
    """틱 → 1분봉(거래소 체결 시각 기준) + 늦은 틱 통계."""

    def __init__(self, day: str):
        self.day = day
        self.bars = {}                       # (code, HHMM) → bar
        self.lag = []                        # 수신 − 체결초 시작 (초)
        self.late = defaultdict(float)       # (code, HHMM) → 봉 마감 뒤 최대 지각 (초)
        self.last_cum = {}
        self.field_ok = self.field_bad = 0

    def add(self, tick):
        code, hhmmss, recv = tick["code"], tick["hhmmss"], tick["recv"]
        sec_start = kst_epoch(self.day, hhmmss)
        self.lag.append(recv - sec_start)
        minute = hhmmss[:4]
        bar_end = kst_epoch(self.day, minute + "00") + 60
        key = (code, minute)
        if recv > bar_end:
            self.late[key] = max(self.late[key], recv - bar_end)
        bar = self.bars.get(key)
        if bar is None:
            self.bars[key] = {"code": code, "minute": minute, "open": tick["price"],
                              "high": tick["price"], "low": tick["price"],
                              "close": tick["price"], "volume": tick["vol"], "ticks": 1}
        else:
            bar["high"] = max(bar["high"], tick["price"])
            bar["low"] = min(bar["low"], tick["price"])
            bar["close"] = tick["price"]
            bar["volume"] += tick["vol"]
            bar["ticks"] += 1
        prev = self.last_cum.get(code)
        if prev is not None:
            if tick["cumvol"] - prev == tick["vol"]:
                self.field_ok += 1
            else:
                self.field_bad += 1
        self.last_cum[code] = tick["cumvol"]

    def summary(self):
        waits = [self.late.get(k, 0.0) for k in self.bars]
        late_bars = sum(1 for w in waits if w > 0)
        return {
            "ticks": len(self.lag),
            "bars": len(self.bars),
            "recv_lag_sec": percentiles(self.lag),
            "bar_close_wait_sec": percentiles(waits),
            "bars_with_late_tick": late_bars,
            "field_check": {"cum_diff_match": self.field_ok,
                            "cum_diff_mismatch": self.field_bad},
        }


def compare_bars(mine: dict, ref: dict):
    """{HHMM: (o,h,l,c,v)} 두 개 비교 → 요약 dict."""
    both = sorted(set(mine) & set(ref))
    diff = [(m, mine[m], ref[m]) for m in both if tuple(mine[m]) != tuple(ref[m])]
    return {"compared": len(both), "mismatch": len(diff),
            "only_mine": sorted(set(mine) - set(ref)),
            "only_ref": sorted(set(ref) - set(mine)),
            "examples": diff[:10]}


def sntp_offset(server: str = "time.google.com", timeout: float = 2.0):
    """(서버 − 로컬) 시계 오차 초, 실패하면 None."""
    ntp_delta = 2208988800
    pkt = b"\x1b" + 47 * b"\0"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            t1 = time.time()
            s.sendto(pkt, (server, 123))
            data, _ = s.recvfrom(48)
            t4 = time.time()
    except OSError:
        return None
    if len(data) < 48:
        return None

    def ts(off):
        sec, frac = struct.unpack("!II", data[off:off + 8])
        return sec - ntp_delta + frac / 2 ** 32

    t2, t3 = ts(32), ts(40)
    off = ((t2 - t1) + (t3 - t4)) / 2
    # 응답 거부(KoD)·빈 타임스탬프면 수십 년 단위로 틀어진다 — 버린다
    return off if abs(off) < 3600 else None


NTP_SERVERS = ("time.google.com", "time.windows.com", "kr.pool.ntp.org", "time.bora.net")


def sntp_offset_any(servers=NTP_SERVERS):
    """여러 서버 중 처음 응답한 곳의 시계 오차. 모두 실패하면 None(UDP 123 차단 등)."""
    for server in servers:
        off = sntp_offset(server)
        if off is not None:
            return off
    return None


# ─────────────────────────────────────────────────────────────
# KIS 접속
# ─────────────────────────────────────────────────────────────

def _load_env():
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(_BASE, ".env"))
    except ImportError:
        pass


def _need(*names):
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise SystemExit(f".env에 {', '.join(missing)} 가 없습니다")
    return [os.environ[n] for n in names]


def real_token() -> str:
    """기존 `.kis_token.json` 캐시를 함께 쓴다(daily_scanner와 같은 함수)."""
    key, secret = _need("KIS_APP_KEY", "KIS_APP_SECRET")
    tools = os.path.join(_BASE, "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import daily_scanner as dsc
    tok = dsc._kis_get_token(key, secret)
    if not tok:
        raise SystemExit("KIS 토큰 발급 실패 — KIS_APP_KEY/KIS_APP_SECRET 확인")
    return tok


_MOCK_TOKEN_CACHE = os.path.join(_BASE, ".kis_mock_token.json")


def mock_token(session) -> str:
    key, secret = _need("KIS_MOCK_APP_KEY", "KIS_MOCK_APP_SECRET")
    if os.path.exists(_MOCK_TOKEN_CACHE):
        with open(_MOCK_TOKEN_CACHE, encoding="utf-8") as f:
            cache = json.load(f)
        if cache.get("expires_at", 0) > time.time() + 60:
            return cache["access_token"]
    r = session.post(f"{MOCK_REST}/oauth2/tokenP", timeout=10, json={
        "grant_type": "client_credentials", "appkey": key, "appsecret": secret})
    data = r.json()
    tok = data.get("access_token")
    if not tok:
        raise SystemExit(f"모의투자 토큰 발급 실패: {data.get('error_description') or data}")
    with open(_MOCK_TOKEN_CACHE, "w", encoding="utf-8") as f:
        json.dump({"access_token": tok,
                   "expires_at": time.time() + int(data.get("expires_in", 86400))}, f)
    return tok


def approval_key(session, rest_base: str, key: str, secret: str) -> str:
    r = session.post(f"{rest_base}/oauth2/Approval", timeout=10, json={
        "grant_type": "client_credentials", "appkey": key, "secretkey": secret})
    ak = r.json().get("approval_key")
    if not ak:
        raise SystemExit(f"웹소켓 접속키 발급 실패: {r.text[:200]}")
    return ak


class Rest:
    """requests.Session(연결 재사용) 위의 KIS REST — 왕복 시간을 함께 돌려준다."""

    def __init__(self, base, key, secret, token, min_interval):
        import requests
        self.s = requests.Session()
        self.base, self.key, self.secret, self.token = base, key, secret, token
        self.min_interval = min_interval
        self._last = 0.0

    def _headers(self, tr_id):
        return {"authorization": f"Bearer {self.token}", "appkey": self.key,
                "appsecret": self.secret, "tr_id": tr_id, "custtype": "P",
                "content-type": "application/json; charset=utf-8"}

    def _pace(self):
        wait = self.min_interval - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)

    def call(self, method, path, tr_id, params=None, body=None):
        self._pace()
        t0 = time.perf_counter()
        try:
            if method == "GET":
                r = self.s.get(self.base + path, params=params,
                               headers=self._headers(tr_id), timeout=10)
            else:
                r = self.s.post(self.base + path, json=body,
                                headers=self._headers(tr_id), timeout=10)
            data = r.json()
        except Exception as e:                                  # noqa: BLE001
            data = {"rt_cd": "X", "msg1": f"{type(e).__name__}: {e}"}
        rtt = time.perf_counter() - t0
        self._last = time.monotonic()
        return data, rtt


# ─────────────────────────────────────────────────────────────
# ticks
# ─────────────────────────────────────────────────────────────

async def _ticks_loop(codes, seconds, ak, offset, on_tick, log):
    from websockets.asyncio.client import connect
    from websockets.exceptions import WebSocketException

    end = time.monotonic() + seconds
    disconnects, gaps, connect_fail, streak = 0, [], 0, 0
    lost_at = None
    connected = False
    while time.monotonic() < end:
        try:
            connected = False
            async with connect(REAL_WS, ping_interval=None, open_timeout=10) as ws:
                connected, streak = True, 0
                if lost_at is not None:          # 끊김 → 재접속까지
                    gaps.append(time.time() - lost_at)
                    lost_at = None
                for code in codes:
                    await ws.send(json.dumps({
                        "header": {"approval_key": ak, "custtype": "P",
                                   "tr_type": "1", "content-type": "utf-8"},
                        "body": {"input": {"tr_id": TR_TICK, "tr_key": code}}}))
                log(f"  웹소켓 접속·구독 {len(codes)}종목")
                while time.monotonic() < end:
                    try:
                        text = await asyncio.wait_for(
                            ws.recv(), timeout=min(5.0, max(0.1, end - time.monotonic())))
                    except asyncio.TimeoutError:
                        continue
                    recv = time.time() + offset
                    frame = parse_ws_frame(text)
                    if frame[0] == "data" and frame[1] == TR_TICK:
                        for fields in frame[2]:
                            tick = tick_from_fields(fields, recv)
                            if tick:
                                on_tick(tick)
                    elif frame[0] == "json":
                        hdr = frame[1].get("header", {})
                        if hdr.get("tr_id") == "PINGPONG":
                            await ws.send(text)
                        else:
                            msg = frame[1].get("body", {}).get("msg1")
                            if msg:
                                log(f"  [{hdr.get('tr_key', '')}] {msg}")
                    elif frame[0] == "bad":
                        log(f"  ⚠ 프레임 형식 오류: {frame[2]}")
        except (WebSocketException, OSError, asyncio.TimeoutError) as e:
            if lost_at is None:
                lost_at = time.time()
            if connected:
                disconnects += 1
                wait = 2
                log(f"  ⚠ 연결 끊김({type(e).__name__}) — {wait}초 뒤 재접속")
            else:
                connect_fail += 1
                streak += 1
                if streak >= 8:
                    log(f"  ✖ 접속 {streak}회 연속 실패({type(e).__name__}) — 중단")
                    break
                wait = min(30, 2 ** streak)
                log(f"  ⚠ 접속 실패({type(e).__name__}: {e}) — {wait}초 뒤 재시도")
            await asyncio.sleep(wait)
    return {"disconnects": disconnects, "connect_failures": connect_fail,
            "reconnect_gap_sec": percentiles(gaps)}


def cmd_ticks(args):
    import requests
    key, secret = _need("KIS_APP_KEY", "KIS_APP_SECRET")
    work = resolve_work_dir(args.work_dir)
    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    if len(codes) > 40:
        raise SystemExit("한 세션 실시간 구독은 약 40건이 한도입니다 — 종목을 줄이세요")
    now = datetime.now(KST)
    day = now.strftime("%Y%m%d")
    out = day_dir(work, day)
    stamp = now.strftime("%H%M%S")

    offset = 0.0 if args.no_ntp else sntp_offset_any()
    if offset is None:
        print("  ⚠ SNTP 시계 측정 실패 — 보정 없이 진행(지연값에 PC 시계 오차가 섞임)")
        offset = 0.0
    else:
        print(f"  PC 시계 오차(서버−로컬): {offset * 1000:+.1f} ms → 수신 시각에 더해 보정")

    ak = approval_key(requests.Session(), REAL_REST, key, secret)
    builder = BarBuilder(day)
    tick_path = os.path.join(out, f"ticks_{stamp}.csv")
    with open(tick_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["code", "exch_hhmmss", "price", "vol", "cumvol", "recv_epoch"])

        def on_tick(t):
            builder.add(t)
            w.writerow([t["code"], t["hhmmss"], t["price"], t["vol"], t["cumvol"],
                        f"{t['recv']:.6f}"])

        print(f"  {args.minutes}분 동안 수신 — {', '.join(codes)}")
        conn = asyncio.run(_ticks_loop(codes, args.minutes * 60, ak, offset, on_tick,
                                       lambda m: print(m, flush=True)))

    bar_path = os.path.join(out, f"bars_{stamp}.csv")
    with open(bar_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["code", "minute", "open", "high", "low", "close", "volume", "ticks"])
        for k in sorted(builder.bars):
            b = builder.bars[k]
            w.writerow([b["code"], b["minute"], b["open"], b["high"], b["low"],
                        b["close"], b["volume"], b["ticks"]])

    summary = {"kind": "ticks", "day": day, "codes": codes, "minutes": args.minutes,
               "clock_offset_sec": offset, **builder.summary(), **conn,
               "files": {"ticks": tick_path, "bars": bar_path}}
    _write_summary(out, f"summary_ticks_{stamp}.json", summary)
    _print_ticks(summary)


def _ms(stats, k):
    v = stats.get(k)
    return "-" if v is None else f"{v * 1000:,.0f}ms"


def _print_ticks(s):
    lag, wait = s["recv_lag_sec"], s["bar_close_wait_sec"]
    print("\n■ 틱 수신 결과")
    print(f"  틱 {s['ticks']:,}건 · 봉 {s['bars']:,}개 · 연결 끊김 {s['disconnects']}회")
    print("  수신 지연(수신 − 체결초 시작, 0~1초 과대): "
          f"p50 {_ms(lag, 'p50')} / p95 {_ms(lag, 'p95')} / p99 {_ms(lag, 'p99')} / "
          f"최대 {_ms(lag, 'max')}")
    print("  봉 마감 뒤 늦은 틱(봉별 최대 지각): "
          f"p50 {_ms(wait, 'p50')} / p95 {_ms(wait, 'p95')} / p99 {_ms(wait, 'p99')} / "
          f"최대 {_ms(wait, 'max')} · 늦은 틱 있는 봉 {s['bars_with_late_tick']}개")
    fc = s["field_check"]
    print(f"  필드 검증(체결량 = 누적거래량 차이): 일치 {fc['cum_diff_match']:,} / "
          f"불일치 {fc['cum_diff_mismatch']:,}")
    print(f"  파일: {s['files']['bars']}")


# ─────────────────────────────────────────────────────────────
# rest-bar
# ─────────────────────────────────────────────────────────────

def _latest_bars(rest, code):
    now = datetime.now(KST)
    data, rtt = rest.call("GET", PATH_MINUTE, TR_MINUTE, params={
        "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code,
        "FID_INPUT_HOUR_1": now.strftime("%H%M%S"), "FID_INPUT_DATE_1": now.strftime("%Y%m%d"),
        "FID_PW_DATA_INCU_YN": "N", "FID_FAKE_TICK_INCU_YN": ""})
    rows = [r for r in data.get("output2") or [] if r.get("stck_cntg_hour")]
    return data, rtt, {r["stck_cntg_hour"][:4]: r for r in rows}


def cmd_rest_bar(args):
    key, secret = _need("KIS_APP_KEY", "KIS_APP_SECRET")
    work = resolve_work_dir(args.work_dir)
    rest = Rest(REAL_REST, key, secret, real_token(), min_interval=args.interval)
    day = datetime.now(KST).strftime("%Y%m%d")
    out = day_dir(work, day)
    rtts, rolls, settles, rows_out = [], [], [], []
    for i in range(args.minutes):
        now = time.time()
        boundary = (int(now) // 60 + 1) * 60
        time.sleep(max(0.0, boundary - time.time()))
        prev_m = datetime.fromtimestamp(boundary - 60, KST).strftime("%H%M")
        cur_m = datetime.fromtimestamp(boundary, KST).strftime("%H%M")
        roll = None
        last_sig, last_change = None, None
        while time.time() - boundary < args.window:
            data, rtt, bars = _latest_bars(rest, args.code)
            el = time.time() - boundary
            rtts.append(rtt)
            if data.get("rt_cd") != "0":
                print(f"  ⚠ 응답 오류 {data.get('msg_cd', '')} {data.get('msg1', '')}")
                continue
            if roll is None and any(m >= cur_m for m in bars):
                roll = el
            b = bars.get(prev_m)
            sig = (b.get("stck_prpr"), b.get("cntg_vol")) if b else None
            if sig != last_sig:
                last_sig, last_change = sig, el
            rows_out.append([prev_m, f"{el:.3f}", f"{rtt:.4f}", max(bars) if bars else "",
                             *(sig or ("", ""))])
        if roll is not None:
            rolls.append(roll)
        if last_change is not None:
            settles.append(last_change)
        print(f"  {prev_m} 봉: 다음 봉 등장 {('-' if roll is None else f'{roll:.2f}초')}, "
              f"마지막 값 변경 {('-' if last_change is None else f'{last_change:.2f}초')}",
              flush=True)

    stamp = datetime.now(KST).strftime("%H%M%S")
    poll_path = os.path.join(out, f"restbar_polls_{stamp}.csv")
    with open(poll_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["bar_minute", "elapsed_sec", "rtt_sec", "latest_label", "close", "vol"])
        w.writerows(rows_out)
    summary = {"kind": "rest-bar", "day": day, "code": args.code,
               "rtt_sec": percentiles(rtts), "next_bar_appear_sec": percentiles(rolls),
               "prev_bar_last_change_sec": percentiles(settles),
               "files": {"polls": poll_path}}
    _write_summary(out, f"summary_restbar_{stamp}.json", summary)
    print("\n■ REST 1분봉 결과")
    print(f"  REST 왕복: p50 {_ms(summary['rtt_sec'], 'p50')} / "
          f"p95 {_ms(summary['rtt_sec'], 'p95')}")
    print(f"  분 경계 → 다음 봉 등장: p50 {_ms(summary['next_bar_appear_sec'], 'p50')} / "
          f"최대 {_ms(summary['next_bar_appear_sec'], 'max')}")
    print(f"  직전 봉 값이 마지막으로 바뀐 시점: "
          f"p50 {_ms(summary['prev_bar_last_change_sec'], 'p50')} / "
          f"최대 {_ms(summary['prev_bar_last_change_sec'], 'max')}")


# ─────────────────────────────────────────────────────────────
# order (모의투자 전용)
# ─────────────────────────────────────────────────────────────

def _in_regular_session(now=None):
    now = now or datetime.now(KST)
    hm = now.strftime("%H%M")
    return now.weekday() < 5 and "0900" <= hm < "1520"


def cmd_order(args):
    import requests
    if not args.confirm:
        raise SystemExit("모의투자 서버로 주문을 냅니다. 확인했으면 --confirm 을 붙이세요")
    key, secret, acct = _need("KIS_MOCK_APP_KEY", "KIS_MOCK_APP_SECRET", "KIS_MOCK_ACCOUNT_NO")
    if "-" not in acct:
        raise SystemExit("KIS_MOCK_ACCOUNT_NO 는 12345678-01 형식이어야 합니다")
    cano, prdt = acct.split("-", 1)
    if not _in_regular_session():
        raise SystemExit("정규장(평일 09:00~15:20)에만 실행합니다")
    work = resolve_work_dir(args.work_dir)
    tok = mock_token(requests.Session())
    rest = Rest(MOCK_REST, key, secret, tok, min_interval=1.0)   # 모의는 초당 한도가 낮다
    assert rest.base == MOCK_REST                      # 실전 서버로는 절대 나가지 않는다
    day = datetime.now(KST).strftime("%Y%m%d")
    out = day_dir(work, day)
    records = []

    def order(side, dvsn, price, qty=1):
        return rest.call("POST", PATH_ORDER, MOCK_TR[side], body={
            "CANO": cano, "ACNT_PRDT_CD": prdt, "PDNO": args.code, "ORD_DVSN": dvsn,
            "ORD_QTY": str(qty), "ORD_UNPR": str(price)})

    for i in range(args.count):
        data, rtt_p = rest.call("GET", PATH_PRICE, TR_PRICE, params={
            "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": args.code})
        px = int((data.get("output") or {}).get("stck_prpr") or 0)
        if not px:
            print(f"  ⚠ 현재가 조회 실패: {data.get('msg1')}")
            continue
        limit = floor_to_tick(px * 0.95)
        data, rtt_o = order("buy", "00", limit)
        rec = {"round": i + 1, "price": px, "limit": limit, "quote_rtt": rtt_p,
               "order_rtt": rtt_o, "order_ok": data.get("rt_cd") == "0",
               "order_msg": data.get("msg1", "")}
        o = data.get("output") or {}
        if rec["order_ok"]:
            time.sleep(1.0)
            cdata, rtt_c = rest.call("POST", PATH_CANCEL, MOCK_TR["cancel"], body={
                "CANO": cano, "ACNT_PRDT_CD": prdt,
                "KRX_FWDG_ORD_ORGNO": o.get("KRX_FWDG_ORD_ORGNO", ""),
                "ORGN_ODNO": o.get("ODNO", ""), "ORD_DVSN": "00",
                "RVSE_CNCL_DVSN_CD": "02", "ORD_QTY": "0", "ORD_UNPR": "0",
                "QTY_ALL_ORD_YN": "Y"})
            rec.update(cancel_rtt=rtt_c, cancel_ok=cdata.get("rt_cd") == "0",
                       cancel_msg=cdata.get("msg1", ""))
        records.append(rec)
        print(f"  {i + 1}회: 지정가 {limit:,}원 주문 {rtt_o * 1000:,.0f}ms "
              f"({'접수' if rec['order_ok'] else '거부: ' + rec['order_msg']})"
              + (f" · 취소 {rec['cancel_rtt'] * 1000:,.0f}ms" if "cancel_rtt" in rec else ""),
              flush=True)
        if not rec["order_ok"] and "신청" in rec["order_msg"]:
            print("  ✖ 모의투자 신청 상태 문제 — KIS 홈페이지에서 모의투자 신청·API 연결을 확인하세요")
            args.fill = False
            break

    fills = []
    if args.fill:
        for side in ("buy", "sell"):
            t0 = time.perf_counter()
            data, rtt = order(side, "01", 0)
            if data.get("rt_cd") != "0":
                print(f"  ⚠ 시장가 {side} 거부: {data.get('msg1')}")
                break
            odno = (data.get("output") or {}).get("ODNO", "")
            filled = None
            while time.perf_counter() - t0 < 20:
                c, _ = rest.call("GET", PATH_CCLD, MOCK_TR["ccld"], params={
                    "CANO": cano, "ACNT_PRDT_CD": prdt, "INQR_STRT_DT": day,
                    "INQR_END_DT": day, "SLL_BUY_DVSN_CD": "00", "INQR_DVSN": "00",
                    "PDNO": args.code, "CCLD_DVSN": "01", "ORD_GNO_BRNO": "",
                    "ODNO": odno, "INQR_DVSN_3": "00", "INQR_DVSN_1": "",
                    "CTX_AREA_FK100": "", "CTX_AREA_NK100": ""})
                rows = [r for r in c.get("output1") or []
                        if r.get("odno", "").lstrip("0") == odno.lstrip("0")
                        and int(r.get("tot_ccld_qty") or 0) >= 1]
                if rows:
                    filled = time.perf_counter() - t0
                    break
            fills.append({"side": side, "order_rtt": rtt, "fill_confirmed_sec": filled})
            print(f"  시장가 {side}: 주문 {rtt * 1000:,.0f}ms · 체결 확인 "
                  f"{'-' if filled is None else f'{filled:.2f}초'}(조회 폴링, 1초 간격)")

    stamp = datetime.now(KST).strftime("%H%M%S")
    summary = {
        "kind": "order-mock", "day": day, "code": args.code,
        "order_rtt_sec": percentiles([r["order_rtt"] for r in records if r["order_ok"]]),
        "cancel_rtt_sec": percentiles([r["cancel_rtt"] for r in records if r.get("cancel_ok")]),
        "quote_rtt_sec": percentiles([r["quote_rtt"] for r in records]),
        "rounds": records, "fills": fills,
        "note": "모의투자 서버 기준 — 실전 서버 지연·체결 방식과 다를 수 있음"}
    _write_summary(out, f"summary_order_{stamp}.json", summary)
    print("\n■ 모의 주문 결과")
    print(f"  주문 접수 왕복: p50 {_ms(summary['order_rtt_sec'], 'p50')} / "
          f"최대 {_ms(summary['order_rtt_sec'], 'max')}")
    print(f"  취소 왕복: p50 {_ms(summary['cancel_rtt_sec'], 'p50')} / "
          f"최대 {_ms(summary['cancel_rtt_sec'], 'max')}")


# ─────────────────────────────────────────────────────────────
# compare
# ─────────────────────────────────────────────────────────────

def load_my_bars(path, code):
    out = {}
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["code"] == code and REGULAR_START <= r["minute"] < REGULAR_END:
                out[r["minute"]] = (int(r["open"]), int(r["high"]), int(r["low"]),
                                    int(r["close"]), int(r["volume"]))
    return out


def cmd_compare(args):
    _need("KIS_APP_KEY", "KIS_APP_SECRET")
    work = resolve_work_dir(args.work_dir)
    bars_path = os.path.abspath(args.bars)
    day = args.date or os.path.basename(os.path.dirname(bars_path))
    mine = load_my_bars(bars_path, args.code)
    if not mine:
        raise SystemExit(f"{bars_path} 에 {args.code} 정규장 봉이 없습니다")

    from cvd_obv.ingestion.kis_minute import KisMinuteSource
    res = KisMinuteSource().fetch_security(args.code, min_date=day, max_pages=12)
    ref = {}
    for b in res.bars:
        if b["dt"][:8] == day and REGULAR_START <= b["dt"][8:12] < REGULAR_END:
            ref[b["dt"][8:12]] = (int(b["open"]), int(b["high"]), int(b["low"]),
                                  int(b["close"]), int(b["volume"]))
    out = day_dir(work, day)
    ref_path = os.path.join(out, f"kis_minutes_{args.code}_{day}.csv")
    with open(ref_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["minute", "open", "high", "low", "close", "volume"])
        for m in sorted(ref):
            w.writerow([m, *ref[m]])

    # 수신 구간 밖 봉은 비교에서 뺀다(측정 시작 전·끝난 뒤)
    lo, hi = min(mine), max(mine)
    ref_in = {m: v for m, v in ref.items() if lo <= m <= hi}
    result = compare_bars(mine, ref_in)
    summary = {"kind": "compare", "day": day, "code": args.code, "range": [lo, hi],
               **result, "files": {"mine": bars_path, "kis": ref_path}}
    _write_summary(out, f"summary_compare_{args.code}.json", summary)
    print(f"\n■ 봉 대조 {args.code} {day} {lo}~{hi}")
    print(f"  비교 {result['compared']}봉 · 불일치 {result['mismatch']}봉 · "
          f"내 봉만 {len(result['only_mine'])} · KIS만 {len(result['only_ref'])}")
    for m, a, b in result["examples"]:
        print(f"   {m}  내 봉 {a}  KIS {b}")
    print("  (첫·끝 봉은 수신 시작·종료 시점에 걸려 불완전할 수 있음)")


# ─────────────────────────────────────────────────────────────

def _write_summary(out, name, summary):
    path = os.path.join(out, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2, default=str)
    print(f"  요약: {path}")


def main(argv=None):
    p = argparse.ArgumentParser(description="KIS 자동매매 지연 측정(작업 폴더 전용)")
    p.add_argument("--work-dir", help="작업 폴더(기본 work/latency, data/ 안은 불가)")
    sub = p.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("ticks", help="실시간 체결 수신 지연·늦은 틱·1분봉 생성")
    t.add_argument("--codes", default="005930,000660")
    t.add_argument("--minutes", type=float, default=10)
    t.add_argument("--no-ntp", action="store_true", help="SNTP 시계 보정 생략")

    r = sub.add_parser("rest-bar", help="REST 1분봉 반영 지연·REST 왕복 (조회 전용)")
    r.add_argument("--code", default="005930")
    r.add_argument("--minutes", type=int, default=5)
    r.add_argument("--window", type=float, default=8.0, help="분 경계 뒤 조회 시간(초)")
    r.add_argument("--interval", type=float, default=0.25, help="조회 간격(초)")

    o = sub.add_parser("order", help="모의투자 주문·취소 왕복 (모의 전용)")
    o.add_argument("--code", default="005930")
    o.add_argument("--count", type=int, default=5)
    o.add_argument("--fill", action="store_true", help="시장가 1주 매수→매도 체결 확인까지")
    o.add_argument("--confirm", action="store_true")

    c = sub.add_parser("compare", help="틱으로 만든 1분봉 ↔ KIS 1분봉 대조")
    c.add_argument("--bars", required=True, help="ticks가 만든 bars_*.csv")
    c.add_argument("--code", default="005930")
    c.add_argument("--date", help="YYYYMMDD (기본: bars 파일 폴더명)")

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:                                   # noqa: BLE001
            pass
    args = p.parse_args(argv)
    _load_env()
    {"ticks": cmd_ticks, "rest-bar": cmd_rest_bar, "order": cmd_order,
     "compare": cmd_compare}[args.cmd](args)


if __name__ == "__main__":
    main()
