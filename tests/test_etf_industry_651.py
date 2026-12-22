"""Issue #651: ETFを業種「ETF」として扱う。

仕様:
- 相場表の証券種類「内国投資信託受益証券」「外国投資信託受益証券」
  「株価指数連動型投資信託」「証券投資信託受益証券」は業種「ETF」
  とする（REIT系カテゴリが業種「REIT」になるのと同じ方式）。
  出資証券・新投資口予約権証券・新株予約権証券は従来どおり業種なし。
- 既存stocksの業種が空欄・「その他」のETF行も「ETF」へ寄せる。
  相場表取り込み時の業種反映と、夜間反映（apply_jquants_updates）
  のどちらでも拾う。夜間反映ではJ-Quants側の業種「その他」
  （空扱い）より相場表由来の「ETF」を優先し、「その他」で
  上書き・温存しない。相場表由来の業種が無い場合は従来どおり
  既存業種を消さない。
- サマリーの業種別グラフでは「ETF」に固定枠・固定色を持たせる。
  固定枠は東証33業種＋「REIT」の直後（位置34）で、REITの色は
  変えない。保有の顔ぶれ（リスト外の業種の有無）でETFの色は
  変わらない。
"""
import asyncio
from datetime import date

import pytest

from app import services
from app.quotations import parse as qparse
from app.quotations import store as qstore

SNAP = date(2026, 12, 17)

ETF_CATEGORIES = [
    ("1306", "内国投資信託受益証券"),
    ("7890", "外国投資信託受益証券"),
    ("1357", "株価指数連動型投資信託"),
    ("1553", "証券投資信託受益証券"),
]


def _session_row(code, name, close=1000):
    prices = " ".join([str(close)] * 8)
    return f"{code} 100{name} {prices} － +0 1000.0000 1.0 100"


def _tse_text(lines):
    return "\n".join([
        "2026年12月17日(木曜日) 1-1",
        "Stock Quotations",
        "立 会 市 場 普 通 取 引",
        *lines,
    ]) + "\n"


def _seed_stock(db, code, name="テスト銘柄", market="東証", industry=None):
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, %s, %s, %s)", (code, name, market, industry))
    db.commit()


def _seed_quotation_master(db, code, category, industry, market="東証"):
    db.execute(
        "INSERT INTO quotation_master(code, market, segment, category,"
        " industry, short_name, snap_date)"
        " VALUES (%s, %s, NULL, %s, %s, '略称', %s)",
        (code, market, category, industry, SNAP))
    db.commit()


def _seed_jquants_master(db, entries):
    """entries: (code, name, market_name, sector33_name) の一覧。"""
    from app.jquants_master import (
        ensure_master_schema, parse_master_payload, store_master_rows)
    ensure_master_schema(db)
    payload = {"data": [
        {"Date": "2026-09-25", "Code": f"{code}0", "CoName": name,
         "MktNm": market_name, "S33Nm": sector}
        for code, name, market_name, sector in entries]}
    store_master_rows(db, parse_master_payload(payload))
    db.commit()


def _industry(db, code):
    row = db.execute(
        "SELECT industry FROM stocks WHERE code = %s", (code,)).fetchone()
    return row["industry"]


# ------------------------------------------------------------------ 解析

def test_parse_etf_categories_get_etf_industry():
    lines = []
    for code, category in ETF_CATEGORIES:
        lines += [category, _session_row(code, f"投信{code}")]
    _snap_date, rows = qparse.parse_quotations("東証", _tse_text(lines))
    by = {r.code: r for r in rows}
    for code, category in ETF_CATEGORIES:
        assert by[code].category == category
        assert by[code].industry == "ETF", category
        assert by[code].segment is None


def test_parse_non_etf_fund_categories_keep_no_industry():
    # ETF化の対象は仕様の4種類だけ。出資証券等は業種なしのまま
    lines = [
        "出資証券", _session_row("9012", "出資テスト"),
        "新投資口予約権証券", _session_row("9023", "新投資口テスト"),
        "新株予約権証券", _session_row("9034", "新株予約権テスト"),
    ]
    _snap_date, rows = qparse.parse_quotations("東証", _tse_text(lines))
    by = {r.code: r for r in rows}
    assert by["9012"].industry is None
    assert by["9023"].industry is None
    assert by["9034"].industry is None


# ------------------------------------------------------- 相場表取り込み反映

@pytest.mark.parametrize("existing", [None, "", "その他"])
def test_quotation_import_reflects_etf_to_existing_stock(db, existing):
    # 既存業種が空欄・「その他」のETF行は、相場表取り込み時の
    # 業種反映で「ETF」へ寄せる。相場表由来マスタにも「ETF」が残る
    _seed_stock(db, "1306", industry=existing)
    _snap_date, rows = qparse.parse_quotations("東証", _tse_text([
        "内国投資信託受益証券", _session_row("1306", "ＮＦＴＯＰＩＸ"),
    ]))
    qstore.store_rows(db, "東証", SNAP, rows)
    db.commit()
    assert _industry(db, "1306") == "ETF"
    master = db.execute(
        "SELECT category, industry FROM quotation_master"
        " WHERE code = '1306' AND market = '東証'").fetchone()
    assert tuple(master.values()) == ("内国投資信託受益証券", "ETF")


# ------------------------------------------------------------------ 夜間反映

@pytest.mark.parametrize("existing", [None, "", "その他"])
def test_night_apply_prefers_quotation_etf_over_jquants_other(
        db, existing):
    # J-Quantsの業種「その他」は空扱い。相場表由来の「ETF」が
    # あれば、既存が空欄・「その他」でも夜間反映で「ETF」になる
    # （「その他」で上書き・温存しない）
    from app.jquants_apply import apply_jquants_updates
    _seed_stock(db, "1306", industry=existing)
    _seed_quotation_master(db, "1306", "内国投資信託受益証券", "ETF")
    _seed_jquants_master(db, [("1306", "ＮＦＴＯＰＩＸ", "その他", "その他")])
    result = apply_jquants_updates(db, db)
    assert result["ok"] == 1
    assert _industry(db, "1306") == "ETF"


def test_night_apply_keeps_existing_industry_without_quotation_industry(db):
    # 相場表由来の業種が無い銘柄は、J-Quants「その他」でも従来どおり
    # 既存業種（REIT・通常業種）を消さない
    from app.jquants_apply import apply_jquants_updates
    _seed_stock(db, "8951", industry="REIT")
    _seed_stock(db, "9999", industry="銀行業")
    _seed_quotation_master(db, "9999", "出資証券", None)
    _seed_jquants_master(db, [
        ("8951", "テストＲＥＩＴ", "その他", "その他"),
        ("9999", "テスト銘柄", "その他", "その他"),
    ])
    result = apply_jquants_updates(db, db)
    assert result["ok"] == 2
    assert _industry(db, "8951") == "REIT"
    assert _industry(db, "9999") == "銀行業"


# ------------------------------------------------------------ 新規登録の解決

def test_resolve_prefers_quotation_etf_over_other(db, monkeypatch):
    # 既存業種「その他」・J-Quants業種「その他」はどちらも空扱いで、
    # 相場表由来の「ETF」が解決結果の業種になる
    from conftest import use_real_resolve_stock_info

    from app import stock_resolve

    class _Ctx:
        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(stock_resolve, "_analysis_db", lambda: _Ctx())
    monkeypatch.setattr(stock_resolve, "_main_db", lambda: _Ctx())
    use_real_resolve_stock_info(monkeypatch)
    _seed_stock(db, "1306", industry="その他")
    _seed_quotation_master(db, "1306", "内国投資信託受益証券", "ETF")
    _seed_jquants_master(db, [("1306", "ＮＦＴＯＰＩＸ", "その他", "その他")])
    market, _name, _price, fields = asyncio.run(
        stock_resolve.resolve_stock_info("1306", allow_no_price=True))
    assert market == "東証"
    assert fields.get("業種") == "ETF"


# ------------------------------------------------------- 業種別グラフの固定色

def test_industry_colors_etf_fixed_slot_after_reit():
    # 固定枠は東証33業種（位置0-32）＋REIT（位置33）の直後（位置34）。
    # パレット10色を位置順に繰り返すため ETF は palette[4]。
    # リスト外の業種が混ざってもETF・REITの色は変わらず、
    # リスト外はETFの後、未分類は最後に置く
    assert services.industry_colors(["ETF"]) == ["#2e8b8b"]
    assert services.industry_colors(["REIT"]) == ["#7ba7cc"]
    assert services.industry_colors(
        ["ETF", "REIT", "AAA業種", "未分類"]) == [
            "#2e8b8b", "#7ba7cc", "#66a03c", "#d99a2b"]
    assert services.industry_colors(
        ["銀行業", "ETF", "サービス業"]) == [
            "#b0562f", "#2e8b8b", "#4a7fb5"]


def test_breakdown_groups_etf_as_its_own_industry(db):
    # 業種「ETF」の保有は未分類へ寄せず、ETFとして1枠にまとめる
    for code, price in (("1306", 1000), ("1553", 2000)):
        _seed_stock(db, code, industry="ETF")
        db.execute(
            "INSERT INTO holdings(code, account_type, avg_price, shares)"
            " VALUES (%s, '特定', 500, 100)", (code,))
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " prev_close) VALUES (%s, CURRENT_DATE, %s, %s)",
            (code, price, price))
    _seed_stock(db, "2001", industry=None)
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('2001', '特定', 500, 100)")
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('2001', CURRENT_DATE, 800, 800)")
    db.commit()
    got = {r["industry"]: (float(r["value"]), r["count"])
           for r in services.industry_breakdown(db)}
    assert got == {"ETF": (300000.0, 2), "未分類": (80000.0, 1)}
