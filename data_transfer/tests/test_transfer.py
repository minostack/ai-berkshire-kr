# -*- coding: utf-8 -*-
"""내보내기·가져오기 단위 테스트 — 임시 저장소 두 개(PC1·PC2)에 합성 일봉만 쓴다.

    python -m pytest data_transfer/tests -q
"""

import os
import sys
import zipfile
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import data_transfer  # noqa: E402,F401 — src 경로를 올린다
from data_transfer.package import (  # noqa: E402
    PackageError, _overlaps, _parts, export_package, import_package, read_package,
    update_ledger,
)
from cvd_obv.domain.ids import KST  # noqa: E402
from cvd_obv.ingestion import load_state as L  # noqa: E402
from cvd_obv.bar_standard import PROVISIONAL_SOURCE  # noqa: E402
from cvd_obv.contracts.market_schema import (  # noqa: E402
    DAILY_BAR_COLUMNS, DAILY_BAR_LOGICAL_KEY, DAILY_BAR_PK,
)
from cvd_obv.storage.parquet_store import ParquetStore  # noqa: E402

UTC = timezone.utc


def _daily(sid, day, close, source, run_id, revision):
    at = datetime(day.year, day.month, day.day, 7, 0, tzinfo=UTC)
    return {
        "security_id": sid, "trading_date": day,
        "open": Decimal(close), "high": Decimal(close), "low": Decimal(close),
        "close": Decimal(close),
        "volume": 1000, "traded_value": None,
        "price_scope": "REGULAR", "adjustment_type": "SPLIT_ADJUSTED",
        "adjustment_factor": 1.0, "adjustment_as_of_utc": at,
        "available_at_utc": at, "source": source,
        "quality_status": "SUCCESS", "quality_flags": [],
        "run_id": run_id, "market_rule_version": "KRX-2026-09-14-aftermarket",
        "schema_version": "2.0.0", "data_revision": revision,
    }


def _write(store, rows, run_id):
    store.write("silver", "daily_bars", rows, DAILY_BAR_COLUMNS, DAILY_BAR_PK, run_id,
                partition_fn=lambda r: [("market", "KRX"),
                                        ("year", r["trading_date"].year),
                                        ("month", f"{r['trading_date'].month:02d}")])


D1, D2, OUTSIDE = date(2026, 11, 2), date(2026, 11, 3), date(2026, 10, 30)
PROV_RUN, FINAL_RUN, PROV2_RUN = ("topup_load_20261102071255_a",
                                  "topup_load_20261102234513_b",
                                  "topup_load_20261103072636_c")


@pytest.fixture
def pc1(tmp_path):
    store = ParquetStore(root=str(tmp_path / "pc1" / "data"))
    _write(store, [_daily("KRX:005930", OUTSIDE, 100, "KIS", "old_run", 1)], "old_run")
    _write(store, [_daily("KRX:005930", D1, 101, PROVISIONAL_SOURCE, PROV_RUN, 0)], PROV_RUN)
    _write(store, [_daily("KRX:005930", D1, 102, "KIS", FINAL_RUN, 1)], FINAL_RUN)
    _write(store, [_daily("KRX:005930", D2, 103, PROVISIONAL_SOURCE, PROV2_RUN, 0)], PROV2_RUN)
    return store


def _latest(store, start, end):
    import pyarrow.dataset as ds
    tbl = store.read_arrow(
        "silver", "daily_bars", columns=["security_id", "trading_date", "close", "source"],
        filters=(ds.field("trading_date") >= start) & (ds.field("trading_date") <= end),
        latest_by=DAILY_BAR_LOGICAL_KEY)
    return sorted(tbl.to_pylist(), key=lambda r: (r["security_id"], r["trading_date"]))


def _export(store, tmp_path, start=D1, end=D2):
    path, manifest = export_package(start, end, tables=["daily_bars"],
                                    out_dir=str(tmp_path / "DOWNLOAD"), store=store,
                                    with_status=False, log=None)
    return path, manifest


def test_파티션_경로가_구간과_겹치는지():
    rng = (date(2026, 10, 27), date(2026, 11, 3))
    assert _overlaps(_parts("market=KRX/year=2026/month=11"), *rng)
    assert _overlaps(_parts("market=KRX/year=2026/month=10"), *rng)
    assert not _overlaps(_parts("market=KRX/year=2026/month=09"), *rng)
    assert not _overlaps(_parts("year=2025"), *rng)
    assert _overlaps(_parts("dataset=minute/year=2026"), *rng)
    assert _overlaps(_parts("market=KOSPI"), *rng)       # 연도 없는 파티션은 읽는다


def test_내보내기는_구간_행만_리비전째_담는다(pc1, tmp_path):
    path, manifest = _export(pc1, tmp_path)
    entry = manifest["tables"]["daily_bars"]
    assert entry["rows"] == 3                             # 10/30은 빠진다
    assert entry["rows_by_date"] == {"2026-11-02": 2, "2026-11-03": 1}
    assert entry["daily_kinds"] == {"2026-11-02": {"provisional": 1, "final": 1},
                                    "2026-11-03": {"provisional": 1, "final": 0}}
    assert read_package(path)["package_id"] == manifest["package_id"]


def test_가져오면_PC1과_같은_최신_봉을_읽는다(pc1, tmp_path):
    path, _ = _export(pc1, tmp_path)
    pc2 = ParquetStore(root=str(tmp_path / "pc2" / "data"))
    summary = import_package(path, store=pc2, log=None)
    assert summary["tables"]["daily_bars"]["new_rows"] == 3
    assert _latest(pc2, D1, D2) == _latest(pc1, D1, D2)
    got = {r["trading_date"]: r["source"] for r in _latest(pc2, D1, D2)}
    assert got == {D1: "KIS", D2: PROVISIONAL_SOURCE}     # 11/2는 확정이 잠정을 이긴다
    assert os.path.exists(os.path.join(pc2.root, summary["record"]))


def test_같은_묶음을_다시_가져오면_0행(pc1, tmp_path):
    path, _ = _export(pc1, tmp_path)
    pc2 = ParquetStore(root=str(tmp_path / "pc2" / "data"))
    import_package(path, store=pc2, log=None)
    files = pc2.files_of("silver", "daily_bars")
    again = import_package(path, store=pc2, log=None)
    assert again["already_imported"]
    assert again["tables"]["daily_bars"]["new_rows"] == 0
    assert pc2.files_of("silver", "daily_bars") == files  # 새 파일 없음
    assert len(pc2.read("silver", "daily_bars", dedupe=False)) == 3


def test_이미_있는_행은_빼고_없는_것만_쓴다(pc1, tmp_path):
    pc2 = ParquetStore(root=str(tmp_path / "pc2" / "data"))
    # PC2는 11/2 잠정 봉까지만 받아 둔 상태
    _write(pc2, [_daily("KRX:005930", D1, 101, PROVISIONAL_SOURCE, PROV_RUN, 0)], PROV_RUN)
    path, _ = _export(pc1, tmp_path)
    summary = import_package(path, store=pc2, log=None)
    res = summary["tables"]["daily_bars"]
    assert (res["new_rows"], res["skipped_rows"]) == (2, 1)
    assert _latest(pc2, D1, D2) == _latest(pc1, D1, D2)


def test_확인만_하면_쓰지_않는다(pc1, tmp_path):
    path, _ = _export(pc1, tmp_path)
    pc2 = ParquetStore(root=str(tmp_path / "pc2" / "data"))
    summary = import_package(path, store=pc2, dry_run=True, log=None)
    assert summary["tables"]["daily_bars"]["new_rows"] == 3
    assert pc2.files_of("silver", "daily_bars") == []
    assert "record" not in summary


def test_손상된_묶음은_거부한다(pc1, tmp_path):
    path, manifest = _export(pc1, tmp_path)
    member = manifest["tables"]["daily_bars"]["files"][0]["member"]
    broken = str(tmp_path / "broken.zip")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(broken, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            dst.writestr(info, data[:-8] + b"\0" * 8 if info.filename == member else data)
    with pytest.raises(PackageError, match="해시"):
        read_package(broken)
    pc2 = ParquetStore(root=str(tmp_path / "pc2" / "data"))
    with pytest.raises(PackageError):
        import_package(broken, store=pc2, log=None)
    assert pc2.files_of("silver", "daily_bars") == []


def test_종료일이_시작일보다_앞이면_오류(pc1, tmp_path):
    with pytest.raises(ValueError):
        _export(pc1, tmp_path, start=D2, end=D1)


# ── 적재 장부 ─────────────────────────────────────────────────

CODES = ["KRX:005930"]
NOW = datetime(2026, 11, 6, 9, 0, tzinfo=KST)       # 11/5까지 애프터마켓 확정이 지났다
D3, D4 = date(2026, 11, 4), date(2026, 11, 5)


def _ledger_of(store):
    return L.load_state(os.path.join(store.manifest_dir, "data_load_state.json"))


def _manifest(start, end, days=None, **extra):
    days = {d.isoformat(): 1 for d in (days or [])}
    return {"package_id": "bars_시험", "source_host": "PC1", "start": start.isoformat(),
            "end": end.isoformat(),
            "tables": {"daily_bars": {"rows_by_date": days, "daily_kinds": {}}}, **extra}


@pytest.fixture
def pc2(tmp_path):
    return ParquetStore(root=str(tmp_path / "pc2" / "data"))


def _final(store, *days):
    _write(store, [_daily("KRX:005930", d, 100, "KIS", "f_run", 1) for d in days], "f_run")


def _provisional(store, day):
    _write(store, [_daily("KRX:005930", day, 100, PROVISIONAL_SOURCE, "p_run", 0)], "p_run")


def test_가져오면_장부가_확정된_마지막_날로_옮겨진다(pc1, pc2, tmp_path):
    path, _ = _export(pc1, tmp_path)
    summary = import_package(path, store=pc2, log=None, codes=CODES)
    # 11/2는 확정, 11/3은 잠정뿐이다 — 잠정은 confirmed_through를 옮기지 않는다
    assert summary["ledger"]["confirmed_through"] == "2026-11-02"
    assert summary["ledger"]["stopped_at"] == "2026-11-03"
    ledger = _ledger_of(pc2)
    assert ledger["confirmed_through"] == "2026-11-02"
    assert ledger["last_import"]["source_host"] == manifest_host(path)


def manifest_host(path):
    return read_package(path, verify=False)["source_host"]


def test_확인만_하면_장부를_쓰지_않는다(pc1, pc2, tmp_path):
    path, _ = _export(pc1, tmp_path)
    summary = import_package(path, store=pc2, dry_run=True, log=None, codes=CODES)
    assert "ledger" not in summary
    assert _ledger_of(pc2) == {}


def test_새_행이_0이어도_장부를_계산한다(pc1, pc2, tmp_path):
    path, _ = _export(pc1, tmp_path)
    import_package(path, store=pc2, log=None, codes=CODES)
    os.remove(os.path.join(pc2.manifest_dir, "data_load_state.json"))
    summary = import_package(path, store=pc2, log=None, codes=CODES)
    assert summary["tables"]["daily_bars"]["new_rows"] == 0
    assert _ledger_of(pc2)["confirmed_through"] == "2026-11-02"


def test_장부는_뒤로_가지_않는다(pc2):
    L.save_state({"confirmed_through": "2026-11-05"},
                 os.path.join(pc2.manifest_dir, "data_load_state.json"))
    _final(pc2, D1)
    got = update_ledger(pc2, _manifest(D1, D1, [D1]), codes=CODES, now=NOW)
    assert got["confirmed_through"] == "2026-11-05"
    assert _ledger_of(pc2)["confirmed_through"] == "2026-11-05"


def test_묶음_앞쪽에_빈_평일이_있으면_멈춘다(pc2):
    L.save_state({"confirmed_through": "2026-11-02"},
                 os.path.join(pc2.manifest_dir, "data_load_state.json"))
    _final(pc2, D3, D4)                                  # 11/3을 받지 않았다
    got = update_ledger(pc2, _manifest(D3, D4, [D3, D4]), codes=CODES, now=NOW)
    assert got["confirmed_through"] == "2026-11-02"
    assert got["stopped_at"] == "2026-11-03"


def test_묶음_안의_빈_평일은_휴장으로_보고_넘어간다(pc2):
    _final(pc2, D1, D3)                                  # 11/3은 묶음에도 행이 없다
    got = update_ledger(pc2, _manifest(D1, D3, [D1, D3]), codes=CODES, now=NOW)
    assert got["confirmed_through"] == "2026-11-04"
    assert got["stopped_at"] is None


def test_일부_구간이면_보낸_PC_장부값을_쓰지_않는다(pc2):
    _final(pc2, D1)
    source = {"confirmed_through": "2026-11-05", "last_final_run": "2026-11-06 08:55:00"}
    got = update_ledger(pc2, _manifest(D1, D1, [D1], source_ledger=source),
                        codes=CODES, now=NOW)
    assert got["confirmed_through"] == "2026-11-02"
    assert "last_final_run" not in _ledger_of(pc2)


def test_보낸_PC까지_따라잡으면_실행_시각도_가져온다(pc2):
    _final(pc2, D1, D2)
    _provisional(pc2, D3)
    source = {"confirmed_through": "2026-11-03", "last_final_run": "2026-11-04 08:55:59",
              "last_provisional_run": "2026-11-04 16:48:04"}
    manifest = _manifest(D1, D3, [D1, D2, D3], source_ledger=source)
    manifest["tables"]["daily_bars"]["daily_kinds"] = {
        "2026-11-04": {"provisional": 1, "final": 0}}
    update_ledger(pc2, manifest, codes=CODES, now=NOW)
    ledger = _ledger_of(pc2)
    assert ledger["confirmed_through"] == "2026-11-03"
    assert ledger["last_final_run"] == "2026-11-04 08:55:59"
    assert ledger["last_provisional_run"] == "2026-11-04 16:48:04"


def test_장중에_가져오면_오늘은_확정으로_치지_않는다(pc2):
    _final(pc2, D1)
    during = datetime(2026, 11, 2, 15, 0, tzinfo=KST)    # 그날 애프터마켓 확정 전
    got = update_ledger(pc2, _manifest(D1, D1, [D1]), codes=CODES, now=during)
    assert got["confirmed_through"] is None
    assert "confirmed_through" not in _ledger_of(pc2)


# ── 구성종목 이력 ─────────────────────────────────────────────

from data_transfer.package import universe_heads  # noqa: E402
from cvd_obv.ingestion.universe_history import (  # noqa: E402
    UniverseRepository, UniverseSnapshot,
)


def _universe(store, as_of, codes, run_id):
    snaps = [UniverseSnapshot("KOSPI200", date(2026, 11, 2), codes[:2], "a.json"),
             UniverseSnapshot("KOSPI200", as_of, codes, "b.json")]
    return UniverseRepository(store).import_snapshots(snaps, run_id)["universe_version"]


def _export_with_universe(store, tmp_path):
    return export_package(D1, D2, tables=["daily_bars"], out_dir=str(tmp_path / "DOWNLOAD"),
                          store=store, with_status=False, log=None)


def test_내보내기는_구성종목_이력의_최신_버전만_담는다(pc1, tmp_path):
    _universe(pc1, date(2026, 11, 3), ["005930", "000660"], "uni_old")
    newest = _universe(pc1, date(2026, 11, 4), ["005930", "000660", "035420"], "uni_new")
    _path, manifest = _export_with_universe(pc1, tmp_path)
    info = manifest["universe"]["indexes"]["KOSPI200"]
    assert info["universe_version"] == newest
    assert info["observed_to"] == "2026-11-04"
    assert info["rows"] == universe_heads(pc1)["KOSPI200"]["rows"]
    assert {f["index_id"] for f in manifest["universe"]["files"]} == {"KOSPI200"}


def test_가져오면_받는_PC가_같은_이력_버전을_읽는다(pc1, tmp_path):
    version = _universe(pc1, date(2026, 11, 4), ["005930", "000660", "035420"], "uni_new")
    path, _ = _export_with_universe(pc1, tmp_path)
    pc2 = ParquetStore(root=str(tmp_path / "pc2" / "data"))
    summary = import_package(path, store=pc2, log=None, codes=["KRX:005930"])
    assert summary["universe"]["KOSPI200"]["action"] == "write"
    assert universe_heads(pc2)["KOSPI200"]["universe_version"] == version
    repo1, repo2 = UniverseRepository(pc1), UniverseRepository(pc2)
    day = date(2026, 11, 4)
    assert repo2.get_members("KOSPI200", day)["members"] == \
        repo1.get_members("KOSPI200", day)["members"]
    again = import_package(path, store=pc2, log=None, codes=["KRX:005930"])
    assert again["universe"]["KOSPI200"]["action"] == "same"
    assert again["universe"]["KOSPI200"]["new_rows"] == 0


def test_받는_PC_이력이_더_최근이면_쓰지_않는다(pc1, tmp_path):
    _universe(pc1, date(2026, 11, 3), ["005930", "000660"], "uni_pc1")
    path, _ = _export_with_universe(pc1, tmp_path)
    pc2 = ParquetStore(root=str(tmp_path / "pc2" / "data"))
    mine = _universe(pc2, date(2026, 11, 4), ["005930", "000660", "035420"], "uni_pc2")
    summary = import_package(path, store=pc2, log=None, codes=["KRX:005930"])
    assert summary["universe"]["KOSPI200"]["action"] == "local_newer"
    assert summary["universe"]["KOSPI200"]["new_rows"] == 0
    assert universe_heads(pc2)["KOSPI200"]["universe_version"] == mine


def test_확인만_하면_이력도_쓰지_않는다(pc1, tmp_path):
    _universe(pc1, date(2026, 11, 4), ["005930", "000660"], "uni_new")
    path, _ = _export_with_universe(pc1, tmp_path)
    pc2 = ParquetStore(root=str(tmp_path / "pc2" / "data"))
    summary = import_package(path, store=pc2, dry_run=True, log=None)
    assert summary["universe"]["KOSPI200"]["new_rows"] > 0
    assert universe_heads(pc2)["KOSPI200"] is None


def test_이력이_없는_옛_묶음도_가져온다(pc1, tmp_path):
    path, manifest = export_package(D1, D2, tables=["daily_bars"],
                                    out_dir=str(tmp_path / "DOWNLOAD"), store=pc1,
                                    with_status=False, log=None, include_universe=False)
    assert "universe" not in manifest
    pc2 = ParquetStore(root=str(tmp_path / "pc2" / "data"))
    summary = import_package(path, store=pc2, log=None, codes=["KRX:005930"])
    assert summary["universe"] is None


# ── 종목 지정 내보내기(편입 종목 소급분) ─────────────────────

def test_종목을_지정하면_그_종목의_KRX_NXT_행만_담는다(pc1, tmp_path):
    _write(pc1, [_daily("KRX:000500", D1, 50, "KIS", "bf_run", 2),
                 _daily("NXT:000500", D1, 50, "KIS", "bf_run", 2),
                 _daily("KRX:000660", D1, 70, "KIS", "bf_run", 2)], "bf_run")
    path, manifest = export_package(D1, D2, tables=["daily_bars", "benchmark_bars"],
                                    out_dir=str(tmp_path / "DOWNLOAD"), store=pc1,
                                    with_status=False, log=None, codes=["000500"])
    assert manifest["codes"] == ["000500"]
    assert "_codes1_" in manifest["package_id"]
    assert list(manifest["tables"]) == ["daily_bars"]          # 지수 일봉은 뺀다
    assert manifest["tables"]["daily_bars"]["rows"] == 2       # 000660·005930은 빠진다
    pc2 = ParquetStore(root=str(tmp_path / "pc2" / "data"))
    import_package(path, store=pc2, log=None)
    got = {r["security_id"] for r in _latest(pc2, D1, D2)}
    assert got == {"KRX:000500", "NXT:000500"}
