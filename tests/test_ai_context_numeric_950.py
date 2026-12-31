"""Issue #950: 蓄積済みEDINET内訳・セグメント構成をAI文脈へ供給する。

- 財務系列の表に損益・貸借・CF内訳と特別損益の行を出す。
  会計基準で意味が違う項目（営業債権及びその他の債権等）は
  IFRS期間だけに出し、経常利益・特別損益は日本基準だけに出す。
- セグメント別外部売上は直近年度と前年度の構成比をプログラムで
  計算して出す。日本語名は蓄積に無いためメンバーキーのまま出し、
  その旨を明示する。開示が無い場合は単一セグメントと断定しない。
- 計算済み指標に売上総利益率・販管費率・経常利益率・流動比率・
  インタレスト・カバレッジ（営業利益÷利息支払額、CFの支払額で
  あることを明示）・実効税率を加える。入力が欠ければ不足明示。
数値は架空。
"""
from datetime import date, datetime, timezone

from app.core.ai_context_indicators import build_indicator_section
from app.core.ai_edinet_financials import format_financial_series

M = 1_000_000


def _period(end_year, standard="japanese", segment=None, **values):
    base = {
        "net_sales": 100_000 * M,
        "operating_income": 10_000 * M,
        "gross_profit": 40_000 * M,
        "selling_general_administrative_expenses": 30_000 * M,
        "ordinary_income": 11_000 * M,
        "profit_before_tax": 10_500 * M,
        "income_taxes": 3_150 * M,
        "current_assets": 60_000 * M,
        "current_liabilities": 30_000 * M,
        "interest_paid": -500 * M,  # CFの支払額は負の符号
        "inventories": 8_000 * M,
        "extraordinary_income": 200 * M,
        "extraordinary_loss": 100 * M,
    }
    base.update(values)
    period = {
        "period_start": date(end_year - 1, 4, 1),
        "period_end": date(end_year, 3, 31),
        "basis": "consolidated",
        "accounting_standard": standard,
        "values": base,
        "absent_items": [],
        "source": {"doc_id": "S100TEST",
                   "doc_description": "有価証券報告書",
                   "submit_datetime": datetime(
                       end_year, 6, 25, tzinfo=timezone.utc)},
    }
    if segment is not None:
        period["segment_sales"] = segment
    return period


def _segment():
    return {"total_external_sales": 100_000 * M, "segments": [
        {"member_key": "AlphaBusinessMember", "kind": "reportable",
         "external_sales": 60_000 * M},
        {"member_key": "BetaBusinessMember", "kind": "reportable",
         "external_sales": 35_000 * M},
        {"member_key": (
            "OperatingSegmentsNotIncludedInReportableSegmentsAndOther"
            "RevenueGeneratingBusinessActivitiesMember"),
         "kind": "other", "external_sales": 5_000 * M},
        {"member_key": "ReconcilingItemsMember",
         "kind": "reconciling", "external_sales": None},
    ]}


def _result(annual):
    return {"status": "ok", "reason": None, "stock_code": "9999",
            "annual": annual, "interim": None, "job": None,
            "qualitative_history": []}


def test_breakdown_rows_in_series_table():
    text = format_financial_series(_result([_period(2026)]))
    for label in ("売上総利益", "販管費", "経常利益", "税引前利益",
                  "法人税", "流動資産", "流動負債", "棚卸資産",
                  "利息支払額", "特別利益", "特別損失"):
        assert f"| {label} |" in text, label
    assert "| 売上総利益 | 40,000 |" in text


def test_ifrs_rows_split_by_standard():
    text = format_financial_series(_result([
        _period(2026, standard="ifrs",
                trade_and_other_receivables=9_000 * M)]))
    assert "営業債権及びその他の債権" in text
    # 経常利益・特別損益はIFRSに無い区分なので行を出さない。
    assert "| 経常利益 |" not in text
    assert "| 特別利益 |" not in text


def test_segment_composition_with_shares():
    prior = _period(2025, segment=_segment())
    latest = _period(2026, segment=_segment())
    text = format_financial_series(_result([prior, latest]))
    assert "セグメント別外部売上" in text
    assert "AlphaBusinessMember" in text
    assert "60.0%" in text  # 60,000 / 100,000 をプログラム計算
    assert "メンバーキー" in text  # 日本語名が無い旨
    assert "その他" in text  # other は利用者向け呼称で出す
    assert "調整額" in text


def test_segment_absent_is_not_asserted_single():
    text = format_financial_series(_result([
        _period(2026, segment={"total_external_sales": None,
                                "segments": []})]))
    assert "セグメント別外部売上" in text
    assert "単一セグメントとは断定" in text


def test_segment_legacy_cache_is_missing():
    text = format_financial_series(_result([_period(2026)]))
    assert "セグメント別外部売上" in text
    assert "不足" in text.split("セグメント別外部売上", 1)[1]


def _line(section, label):
    for line in section.splitlines():
        if label in line:
            return line
    raise AssertionError(f"{label} の行がありません:\n{section}")


def test_derived_indicators_from_breakdown():
    section = build_indicator_section(
        None, None, [_period(2025), _period(2026)])
    assert "40.00%" in _line(section, "売上総利益率")
    assert "30.00%" in _line(section, "販管費率")
    assert "11.00%" in _line(section, "経常利益率")
    assert "200.00%" in _line(section, "流動比率")
    coverage = _line(section, "インタレスト・カバレッジ")
    assert "20.00倍" in coverage
    assert "キャッシュフロー" in coverage
    assert "30.00%" in _line(section, "実効税率")


def test_derived_indicators_missing_inputs():
    period = _period(2026)
    for key in ("gross_profit", "interest_paid", "current_assets"):
        period["values"][key] = None
    section = build_indicator_section(None, None, [period])
    assert "不足" in _line(section, "売上総利益率")
    assert "不足" in _line(section, "インタレスト・カバレッジ")
    assert "不足" in _line(section, "流動比率")


def test_interest_coverage_zero_or_negative_paid():
    period = _period(2026, interest_paid=0)
    section = build_indicator_section(None, None, [period])
    assert "算出不可" in _line(section, "インタレスト・カバレッジ")
