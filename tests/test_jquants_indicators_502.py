"""Issue #502/#585: PBR・自己資本比率・時価総額・ROEの反映経路。

当初（#502）はJ-Quants財務サマリーの実績項目から計算していたが、
#585で計算元はEDINET財務系列の直近年度と最新終値へ変わり、
J-Quants依存は予想系（配当予想）だけになった。指標の定義・
入力欠落・IFRS分岐の検証は tests/test_indicator_edinet_585.py が
正で、本ファイルは反映経路（夜間反映・銘柄解決・候補登録・
画面・CSV・API）が保存値を運ぶことを固定する。

- 夜間反映（apply_jquants_updates）は配当予想の有無にかかわらず
  登録銘柄全体の最新日次スナップショットへ指標を反映し、計算
  できない項目はNULLへ上書きする（古い値を引き継がない）。
- 新規登録時の銘柄解決（stock_resolve.resolve_stock_info）でも
  最新終値で同じ指標と根拠開示日（使った年度の提出日）を
  fields に入れる。候補登録ではスナップショットへ保存される。
- 購入候補一覧・CSVに根拠開示日列は出さない（#604。APIには
  残る）。銘柄詳細では指標と各根拠開示日・出典（EDINET）を出す。
"""
import asyncio
import csv
import io
import re
from datetime import date

import pytest
from psycopg.types.json import Jsonb

from conftest import use_real_resolve_stock_info
from test_jquants_487 import _row

OLD = dict(pbr=9.9, equity_ratio=88.8, market_cap_m=777777)
NO_DIV = dict(FDivAnn="", FDivFY="", NxFDivAnn="", NxFDivFY="")
EMPTY_IND = dict(BPS="", EqAR="", Eq="", TA="", ShOutFY="", TrShFY="")
FULL_IND = dict(
    BPS="550", EqAR="0.425", Eq="42500000000", TA="100000000000",
    ShOutFY="10000000", TrShFY="1000000",
)
# EDINET直近年度（日本基準）。自己資本 = 34,000 + 10,000 =
# 44,000百万円、総資産110,000百万円、純利益2,376百万円、
# 発行済10,000,000株、自己株式2,000,000株。終値1,100円で
# PBR 0.2倍・自己資本比率40%・時価総額8,800百万円・ROE 5.4%。
EDINET_VALUES = {
    "shareholders_equity": 34_000_000_000,
    "valuation_and_translation_adjustments": 10_000_000_000,
    "total_assets": 110_000_000_000,
    "profit_attributable_to_owners": 2_376_000_000,
    "issued_shares": 10_000_000,
    "treasury_shares": 2_000_000,
}
DISC = date(2026, 9, 24)


def _seed_fins(db, rows):
    from app.jquants_fins import (
        ensure_jquants_schema, parse_fins_payload, store_rows)
    ensure_jquants_schema(db)
    store_rows(db, parse_fins_payload({"data": rows}))
    db.commit()


def _fin(code="9999", disc_no="202609240001", disc_date="2026-09-24",
         disc_time="15:45:00", **overrides):
    row = _row(disc_no=disc_no, code=f"{code}0", disc_date=disc_date,
               DiscTime=disc_time, **NO_DIV, **EMPTY_IND)
    row.update(overrides)
    return row


def _seed_edinet(db, code="9999", *, values=None):
    from app.edinet_financials import ensure_financial_schema
    ensure_financial_schema(db)
    merged = dict(EDINET_VALUES)
    if values:
        merged.update(values)
    db.execute(
        "INSERT INTO edinet_financial_series"
        "(stock_code, period_kind, period_start, period_end, basis,"
        " accounting_standard, values, absent_items, source_doc_id,"
        " source_doc_description, source_submit_datetime)"
        " VALUES (%s, 'annual', '2025-04-01', '2026-03-31',"
        " 'consolidated', 'japanese', %s, %s, 'S100TEST1',"
        " '有価証券報告書', '2026-09-24 15:00:00+09')"
        " ON CONFLICT (stock_code, period_kind, period_end)"
        " DO UPDATE SET values = EXCLUDED.values,"
        " absent_items = EXCLUDED.absent_items",
        (code, Jsonb(merged), Jsonb([])))
    db.commit()


def _seed_stock(db, code="9999", *, kind="holding", close=1100,
                snap_date="2026-12-17", prev_close=1000, old=True):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT (code) DO NOTHING", (code, f"銘柄{code}"))
    if kind == "holding":
        db.execute(
            "INSERT INTO holdings(code, account_type, avg_price, shares)"
            " VALUES (%s, '特定', 800, 100)", (code,))
    elif kind == "candidate":
        db.execute("INSERT INTO candidates(code) VALUES (%s)", (code,))
    values = OLD if old else dict(
        pbr=None, equity_ratio=None, market_cap_m=None)
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, pbr, equity_ratio, market_cap_m, roe)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (code, snap_date, close, prev_close, values["pbr"],
         values["equity_ratio"], values["market_cap_m"],
         66.6 if old else None))
    db.commit()


def _apply(db):
    from app.jquants_apply import apply_jquants_updates
    result = apply_jquants_updates(db, db)
    assert result["ng"] == 0, result
    return result


def _snap(db, code="9999", snap_date=None):
    if snap_date is None:
        return db.execute(
            "SELECT * FROM daily_snapshots WHERE code = %s"
            " ORDER BY snap_date DESC LIMIT 1", (code,)).fetchone()
    return db.execute(
        "SELECT * FROM daily_snapshots WHERE code = %s"
        " AND snap_date = %s", (code, snap_date)).fetchone()


def _assert_indicators(snap, pbr, equity, market_cap, roe, disc):
    for key, expected in (("pbr", pbr), ("equity_ratio", equity),
                          ("market_cap_m", market_cap), ("roe", roe)):
        if expected is None:
            assert snap[key] is None, (key, snap[key])
        else:
            assert float(snap[key]) == pytest.approx(expected), key
    for value_key, date_key in (
            ("pbr", "pbr_disc_date"),
            ("equity_ratio", "equity_ratio_disc_date"),
            ("market_cap_m", "market_cap_disc_date"),
            ("roe", "roe_disc_date")):
        expected = disc if snap[value_key] is not None else None
        assert snap.get(date_key) == expected, date_key


# ------------------------------------------------------------ 前提

def test_payload_keeps_indicator_fields(db):
    """payload項目が蓄積後もそのまま読める前提を確認する。"""
    _seed_fins(db, [_fin(**FULL_IND)])
    row = db.execute(
        "SELECT payload FROM jquants_fins_summary").fetchone()
    payload = row["payload"]
    for key, expected in FULL_IND.items():
        assert payload[key] == expected, key


def test_snapshot_has_indicator_columns(db):
    rows = db.execute(
        "SELECT column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'public'"
        " AND table_name = 'daily_snapshots'").fetchall()
    columns = {r["column_name"]: r["data_type"] for r in rows}
    for name in ("pbr_disc_date", "equity_ratio_disc_date",
                 "market_cap_disc_date", "roe_disc_date"):
        assert columns.get(name) == "date", name
    assert columns.get("roe") == "numeric"


# ------------------------------------------------------------ 反映の基本

def test_apply_indicators_without_dividend_forecast(db):
    """配当予想が無くても登録銘柄全体の最新行へ指標を反映する。"""
    for code, kind in (("9999", "holding"), ("8888", "candidate"),
                       ("7777", None)):
        _seed_stock(db, code, kind=kind)
        _seed_edinet(db, code)
    # 最新行より古い行は触らない
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " pbr, equity_ratio, market_cap_m)"
        " VALUES ('9999', '2026-12-16', 1000, 1.1, 11.1, 111)")
    db.commit()
    _apply(db)
    for code in ("9999", "8888", "7777"):
        _assert_indicators(_snap(db, code), 0.2, 40.0, 8800, 5.4, DISC)
    old_row = _snap(db, "9999", "2026-12-16")
    assert float(old_row["pbr"]) == pytest.approx(1.1)
    assert float(old_row["market_cap_m"]) == pytest.approx(111)


def test_apply_indicators_with_dividend_forecast(db):
    """配当予想（J-Quants）がある場合も指標と配当の両方を反映する。"""
    _seed_stock(db, "9999", kind="holding")
    _seed_edinet(db)
    _seed_fins(db, [_fin(FDivAnn="55", FEPS="110", **FULL_IND)])
    _apply(db)
    snap = _snap(db)
    _assert_indicators(snap, 0.2, 40.0, 8800, 5.4, DISC)
    assert float(snap["dividend_forecast"]) == pytest.approx(55)
    assert snap["dividend_disc_date"] == DISC


def test_apply_without_edinet_cache_overwrites_with_null(db):
    """EDINET蓄積が無い銘柄は古い値を残さずNULLへ上書きする。"""
    _seed_stock(db, "9999", kind="holding")
    _seed_stock(db, "8888", kind="candidate")
    _apply(db)
    _assert_indicators(_snap(db, "9999"), None, None, None, None, None)
    _assert_indicators(_snap(db, "8888"), None, None, None, None, None)


def test_apply_jquants_actuals_are_not_used(db):
    """J-Quants実績項目（NC系含む）では指標を補わない（#585）。"""
    _seed_stock(db, "9999", kind="holding")
    _seed_fins(db, [_fin(CurPerType="FY", ROE="0.054", **FULL_IND),
                    _fin(disc_no="202609240002", NCBPS="550",
                         NCEqAR="0.425", NCROE="0.054")])
    _apply(db)
    _assert_indicators(_snap(db), None, None, None, None, None)


def test_apply_without_close_price(db):
    """終値が無ければPBR・時価総額は空欄、自己資本比率・ROEは反映する。"""
    _seed_stock(db, "9999", kind="candidate", close=None)
    _seed_edinet(db)
    _apply(db)
    _assert_indicators(_snap(db), None, 40.0, None, 5.4, DISC)


# ------------------------------------------------------------ 新規登録時の解決

MASTER_PAYLOAD = {"data": [{
    "Date": "2026-09-25", "Code": "99990", "CoName": "テスト銘柄",
    "S33Nm": "情報･通信業", "MktNm": "プライム"}]}


def _seed_master(db):
    from app.jquants_master import (
        ensure_master_schema, parse_master_payload, store_master_rows)
    ensure_master_schema(db)
    store_master_rows(db, parse_master_payload(MASTER_PAYLOAD))
    db.commit()


def _conn(db):
    class _Ctx:
        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False
    return _Ctx()


def _resolve(db, monkeypatch):
    from app import stock_resolve
    monkeypatch.setattr(stock_resolve, "_analysis_db", lambda: _conn(db))
    monkeypatch.setattr(stock_resolve, "_main_db", lambda: _conn(db))
    use_real_resolve_stock_info(monkeypatch)
    return asyncio.run(
        stock_resolve.resolve_stock_info("9999", allow_no_price=True))


def test_resolve_fields_include_indicators(db, monkeypatch):
    _seed_master(db)
    _seed_edinet(db)
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('9999', '2026-12-17', 1100, 1000)")
    db.commit()
    _market, _name, price, fields = _resolve(db, monkeypatch)
    assert price == 1100.0
    assert fields["PBR（実績）"] == pytest.approx(0.2)
    assert fields["自己資本比率（実績）"] == pytest.approx(40.0)
    assert fields["時価総額"] == pytest.approx(8800)
    assert fields["ROE（実績）"] == pytest.approx(5.4)
    for key in ("PBR開示日", "自己資本比率開示日", "時価総額開示日",
                "ROE開示日"):
        assert fields[key] == DISC, key


def test_resolve_without_close_keeps_equity_and_roe(db, monkeypatch):
    _seed_master(db)
    _seed_edinet(db)
    _market, _name, price, fields = _resolve(db, monkeypatch)
    assert price is None
    assert fields.get("PBR（実績）") is None
    assert fields.get("時価総額") is None
    assert fields["自己資本比率（実績）"] == pytest.approx(40.0)
    assert fields["ROE（実績）"] == pytest.approx(5.4)
    assert fields["自己資本比率開示日"] == DISC
    assert fields["ROE開示日"] == DISC


def test_candidate_registration_saves_indicators(client, db, monkeypatch):
    """候補登録時に最新終値で計算した指標がスナップショットへ保存される。"""
    from app import stock_resolve
    _seed_master(db)
    _seed_edinet(db)
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, pbr, equity_ratio, market_cap_m)"
        " VALUES ('9999', '2026-12-17', 1100, 1000, 9.9, 88.8, 777777)")
    db.commit()
    monkeypatch.setattr(stock_resolve, "_analysis_db", lambda: _conn(db))
    monkeypatch.setattr(stock_resolve, "_main_db", lambda: _conn(db))
    use_real_resolve_stock_info(monkeypatch)
    response = client.post("/api/v1/candidates", json={"code": "9999"})
    assert response.status_code == 201, response.text
    _assert_indicators(_snap(db), 0.2, 40.0, 8800, 5.4, DISC)
    body = response.json()
    assert body["pbr"] == pytest.approx(0.2)
    assert body["equity_ratio"] == pytest.approx(40.0)
    assert body["pbr_disc_date"] == "2026-09-24"
    assert body["equity_ratio_disc_date"] == "2026-09-24"
    assert body["roe"] == pytest.approx(5.4)
    assert body["roe_disc_date"] == "2026-09-24"


# ------------------------------------------------------------ 画面・CSV

def _seed_candidate_with_indicators(db):
    """指標を反映済みの候補にする。"""
    _seed_stock(db, "9999", kind="candidate")
    _seed_edinet(db)
    _apply(db)


def test_candidates_page_hides_indicator_disc_dates(client, db):
    # Issue #604: 一覧から開示日列を削除（開示日は銘柄詳細で見る）。
    # API の開示日フィールドは残る。定義の補足は付けない（#585）。
    _seed_candidate_with_indicators(db)
    page = client.get("/candidates")
    assert page.status_code == 200, page.text[:400]
    assert "PBRの開示日" not in page.text
    assert "自己資本比率の開示日" not in page.text
    assert "ROEの開示日" not in page.text
    assert "2026-09-24" not in page.text
    # 出典依存の説明は出さない（#949）
    assert "EDINET" not in page.text
    assert "評価・換算差額等" not in page.text
    rows = client.get("/stocks/candidates/rows")
    assert rows.status_code == 200, rows.text[:400]
    assert "2026-09-24" not in rows.text
    assert "5.40%" in rows.text
    listed = client.get("/api/v1/candidates").json()
    assert listed[0]["pbr_disc_date"] == "2026-09-24"
    assert listed[0]["equity_ratio_disc_date"] == "2026-09-24"
    assert listed[0]["roe"] == pytest.approx(5.4)
    assert listed[0]["roe_disc_date"] == "2026-09-24"


def test_candidates_csv_excludes_indicator_disc_dates(client, db):
    # Issue #604: CSV の列は画面と揃えるため開示日列も消える。
    _seed_candidate_with_indicators(db)
    response = client.get("/stocks/candidates/export.csv")
    assert response.status_code == 200, response.text[:400]
    rows = list(csv.reader(io.StringIO(
        response.content.decode("utf-8-sig"), newline="")))
    header, body = rows[0], rows[1:]
    assert "PBRの開示日" not in header
    assert "自己資本比率の開示日" not in header
    assert "ROE" in header
    assert "ROEの開示日" not in header
    assert len(body[0]) == len(header)
    row = dict(zip(header, body[0]))
    assert row["ROE"] == "5.40%"


def test_stock_detail_shows_indicators_and_disc_dates(client, db):
    _seed_candidate_with_indicators(db)
    page = client.get("/stocks/9999")
    assert page.status_code == 200, page.text[:400]
    text = re.sub(r"<[^>]+>", " ", page.text)
    assert re.search(r"PBR[^0-9]{0,40}0\.2\b", text), text
    assert re.search(r"自己資本比率[^0-9]{0,40}40\.00%", text), text
    assert re.search(r"時価総額[^0-9]{0,40}8,800\s*百万円", text), text
    assert re.search(r"ROE[^0-9]{0,40}5\.40%", text), text
    assert "2026-09-24" in text
    # 出典依存の説明は出さない（#948）。定義は「？」に残る。
    assert "EDINET" not in text
    assert "評価・換算差額等" in page.text
