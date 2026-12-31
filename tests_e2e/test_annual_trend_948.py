"""Issue #948: 銘柄詳細「年次推移」の表示スモーク。

直近の指標5枚の並び、グラフ10枚の描画、「？」を開いて句点
改行で説明が出ること（出典依存の文言が無いこと）、欠損年が
数値表で「―」になることを実ブラウザで確認する。
"""
import json
import sys
from pathlib import Path

import psycopg
from playwright.sync_api import expect
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web"))

_VALUES = {
    "net_sales": 100_000_000_000,
    "operating_income": 10_000_000_000,
    "gross_profit": 40_000_000_000,
    "profit_attributable_to_owners": 8_000_000_000,
    "operating_cash_flow": 12_000_000_000,
    "investing_cash_flow": -5_000_000_000,
    "financing_cash_flow": -4_000_000_000,
    "dividend_per_share": 50,
    "basic_eps": 100,
    "dividends_paid": -4_000_000_000,
    "treasury_stock_purchase": -1_000_000_000,
    "cash_and_cash_equivalents": 30_000_000_000,
    "shareholders_equity": 60_000_000_000,
    "valuation_and_translation_adjustments": 5_000_000_000,
    "total_assets": 100_000_000_000,
    "issued_shares": 100_000_000,
    "treasury_shares": 10_000_000,
    "current_assets": 50_000_000_000,
    "current_liabilities": 25_000_000_000,
}

_SEGMENT = {
    "total_external_sales": 100_000_000_000,
    "segments": [
        {"member_key": "AlphaBusinessMember", "kind": "reportable",
         "external_sales": 60_000_000_000},
        {"member_key": "BetaBusinessMember", "kind": "reportable",
         "external_sales": 40_000_000_000},
    ],
}


def _seed_annual(db_url):
    from app.edinet_financial_store import ensure_financial_schema
    from app.jquants_fins import (
        ensure_jquants_schema, parse_fins_payload, store_rows)

    with psycopg.connect(db_url, row_factory=dict_row) as conn:
        ensure_financial_schema(conn)
        ensure_jquants_schema(conn)
        conn.execute(
            "DELETE FROM edinet_financial_series"
            " WHERE stock_code = '1111'")
        conn.execute(
            "DELETE FROM jquants_fins_summary"
            " WHERE stock_code = '1111'")
        # 2025年3月期は欠損年として系列自体を入れない
        for year in (2024, 2026):
            conn.execute(
                "INSERT INTO edinet_financial_series(stock_code,"
                " period_kind, period_start, period_end, basis,"
                " accounting_standard, values, segment_sales,"
                " absent_items) VALUES ('1111', 'annual', %s, %s,"
                " 'consolidated', 'japanese', %s, %s, '[]')",
                (f"{year - 1}-04-01", f"{year}-03-31",
                 json.dumps(_VALUES),
                 json.dumps(_SEGMENT) if year == 2026 else None))
        store_rows(conn, parse_fins_payload({"data": [{
            "DiscDate": "2026-11-10", "DiscTime": "15:45:00",
            "Code": "11110", "DiscNo": "9480001",
            "DocType": "2QFinancialStatements_Consolidated_JP",
            "CurPerType": "2Q", "CurFYSt": "2026-04-01",
            "CurFYEn": "2027-03-31", "CurPerSt": "2026-04-01",
            "CurPerEn": "2026-09-30", "NxtFYSt": "", "NxtFYEn": "",
            "FSales": "110000000000", "FOP": "11000000000",
            "FNP": "8800000000", "FEPS": "110",
            "FDivAnn": "55", "FDivFY": "27.5",
            "NxFSales": "", "NxFOP": "", "NxFNp": "",
            "NxFEPS": "", "NxFDivAnn": "", "NxFDivFY": "",
        }]}))
        conn.execute(
            "UPDATE daily_snapshots SET per = 9.09,"
            " per_disc_date = DATE '2026-11-10', pbr = 1.25,"
            " pbr_disc_date = DATE '2026-06-26',"
            " equity_ratio = 65.0,"
            " equity_ratio_disc_date = DATE '2026-06-26',"
            " market_cap_m = 90000,"
            " market_cap_disc_date = DATE '2026-06-26',"
            " roe = 12.3, roe_disc_date = DATE '2026-06-26'"
            " WHERE code = '1111'")
        conn.commit()


def test_annual_trend_display(page, app_server, db_url):
    _seed_annual(db_url)
    page.goto(f"{app_server}/stocks/1111")
    section = page.locator("#stock-annual-trend-section")
    expect(section).to_be_visible()
    # 直近の指標5枚の並び
    labels = section.locator(".annual-latest-card .k").all_inner_texts()
    assert labels == ["時価総額", "自己資本比率", "PBR",
                      "PER（会社予想）", "ROE"]
    # グラフ10枚が描画される（canvasに大きさがある）
    canvases = section.locator(".annual-panel canvas")
    expect(canvases).to_have_count(10)
    for i in range(10):
        box = canvases.nth(i).bounding_box()
        assert box and box["width"] > 100 and box["height"] > 50
    # セグメントは汎用名で出す
    expect(section).to_contain_text("セグメント1")
    # 数値表を開くと欠損年（2025年3月期）が「―」で出る
    section.locator("details.annual-table summary").click()
    table = section.locator("details.annual-table table")
    expect(table).to_contain_text("2025年3月期")
    expect(table).to_contain_text("―")
    expect(table).to_contain_text("2027年3月期（会社予想）")
    # 「？」を開くと句点改行の説明が出て、出典依存の文言は無い
    page.locator(
        "#stock-annual-trend-section .annual-latest-head .help"
    ).hover()
    popover = page.locator("#tooltip-popover")
    expect(popover).to_be_visible()
    text = popover.inner_text()
    assert "データがない" in text or "「―」" in text
    assert "\n" in text
    body = page.locator("body").inner_text()
    assert "J-Quants" not in body
    assert "12週間" not in body
