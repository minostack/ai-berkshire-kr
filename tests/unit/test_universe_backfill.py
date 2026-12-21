# -*- coding: utf-8 -*-
"""편입 종목 소급(`universe backfill`) — 편입 판정, 장부, 단계 순서."""

from datetime import date

from cvd_obv.ingestion import universe_backfill as ub

SINCE = date(2026, 8, 3)
TODAY = date(2026, 12, 21)


def test_마지막_구성_구간이_소급_시작일_뒤에_시작한_종목만_편입이다():
    intervals = {
        "KRX:005930": [("KOSPI200", date(2010, 1, 4), None)],
        "KRX:000500": [("KOSDAQ150", date(2026, 12, 11), None)],
        # 편출됐다가 다시 들어옴 — 마지막 구간 기준
        "KRX:001740": [("KOSPI200", date(2020, 1, 2), date(2025, 6, 13)),
                       ("KOSPI200", date(2026, 12, 11), None)],
        # 지수만 옮김(구간이 이어짐) — 편입이 아니다
        "KRX:086450": [("KOSDAQ150", date(2015, 1, 2), date(2026, 12, 11)),
                       ("KOSPI200", date(2026, 12, 11), None)],
    }
    got = ub.find_joiners(["005930", "000500", "001740", "086450", "999999"],
                          intervals, SINCE)
    assert got == {"000500": date(2026, 12, 11), "001740": date(2026, 12, 11),
                   "999999": None}                      # 이력에 없음 — 편입일 모름


def test_장부에_끝난_기록이_있으면_다시_하지_않는다():
    joiners = {"000500": date(2026, 12, 11), "001740": date(2026, 12, 11)}
    state = {"codes": {
        "000500": {"joined": "2026-12-11", "since": "2026-08-03",
                   "completed_at": "2026-12-21 17:00:00"},
        "001740": {"joined": "2026-12-11", "since": "2026-08-03", "completed_at": None},
    }}
    assert ub.pending_joiners(joiners, state, SINCE) == {"001740": date(2026, 12, 11)}
    # 소급 시작일이 바뀌면(KIS 범위가 밀림) 다시 한다
    assert set(ub.pending_joiners(joiners, state, date(2026, 8, 10))) == {"000500", "001740"}
    # 재편입(편입일이 바뀜)도 다시 한다
    again = {"000500": date(2027, 6, 12)}
    assert ub.pending_joiners(again, state, SINCE) == again


def test_소급_단계_순서():
    steps = ub.backfill_steps(["001740", "000500"], SINCE, TODAY,
                              nxt_codes=["000500"], build_codes=["000500"])
    heads = [s[:2] + (["NXT"] if "NXT" in s else []) for s in steps]
    assert heads == [["minute-cache", "catchup"], ["minute-cache", "catchup", "NXT"],
                     ["daily-cache", "build"], ["daily-cache", "regular-from-minute"],
                     ["daily-cache", "nxt-history"], ["trade-sides", "daily"]]
    krx = steps[0]
    assert krx[krx.index("--codes") + 1] == "000500,001740"
    assert krx[krx.index("--since") + 1] == "2026-08-03"
    assert int(krx[krx.index("--days") + 1]) >= (TODAY - SINCE).days
    reg = steps[3]
    assert reg[reg.index("--start") + 1] == "2026-09-14"      # 정규장 복원은 9/14부터
    assert "--no-fetch" in steps[4]                           # 저장한 1분봉만
    # NXT는 기존 종목과 같은 정의 경계(2026-08-03)부터
    nxt = steps[1]
    assert nxt[nxt.index("--since") + 1] == "2026-08-03"
    assert steps[4][steps[4].index("--start") + 1] == "2026-08-03"
    early = ub.backfill_steps(["000500"], date(2025, 12, 26), TODAY, nxt_codes=["000500"])
    assert early[1][early[1].index("--since") + 1] == "2026-08-03"
    assert early[0][early[0].index("--since") + 1] == "2025-12-26"
    assert steps[5][steps[5].index("--since") + 1] == "2025-03-04"


def test_NXT_미거래면_NXT_단계가_없다():
    steps = ub.backfill_steps(["010170"], SINCE, TODAY)
    assert not any("NXT" in s for s in steps)
    assert not any(s[:2] == ["daily-cache", "nxt-history"] for s in steps)
    assert ub.backfill_steps([], SINCE, TODAY) == []


def test_소급_시작일은_KIS_범위를_넘지_않는다(tmp_path):
    from cvd_obv.storage.parquet_store import ParquetStore
    store = ParquetStore(root=str(tmp_path))
    # 커버리지가 없으면 오늘 − 360일
    assert ub.backfill_since(TODAY, store=store) == date(2025, 12, 26)


def test_1분봉을_이미_갖고_있는_편입_종목은_건너뛴다():
    joiners = {"000990": date(2026, 6, 12), "000500": date(2026, 12, 11)}
    days = {"KRX:005930": 240, "KRX:000990": 240, "KRX:000500": 5}
    assert ub.uncovered(joiners, days) == {"000500": date(2026, 12, 11)}


def test_일봉이_구간에서_빈_종목은_그_구간만_build한다():
    steps = ub.backfill_steps(["000500", "001740", "010170"], SINCE, TODAY,
                              build_codes=["000500"], gap_codes=["000500", "001740"])
    builds = [s for s in steps if s[:2] == ["daily-cache", "build"]]
    assert builds == [
        ["daily-cache", "build", "--codes", "000500"],
        ["daily-cache", "build", "--codes", "001740", "--start", f"{SINCE}", "--end", f"{TODAY}"],
    ]
    names = [" ".join(s[:2]) for s in steps]
    assert names.index("daily-cache build") < names.index("daily-cache regular-from-minute")
