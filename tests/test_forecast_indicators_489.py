"""Issue #489: 文脈の計算済み指標に予想から計算できるものを足す。

仕様（2026-12-16決定）:
- 対象は予想PER、予想配当性向、予想営業利益率、予想の前年比成長率
  （売上・営業利益・純利益・EPS）。
- 入力と式・出典・時点を添え、欠ける場合は不足を明示する。予想で
  あること、開示日、12週間遅延が分かる形にする。
- 実績はEDINETを正、予想・配当予想はJ-Quantsを正とする
  （#502）。予想配当性向で使う配当の出所を明示する。

契約:
- ``build_indicator_section(price, dividend, annual, forecast=None,
  forecast_reason=None)``。forecast は表示期間（当期／翌期）の
  構造化予想 {label, period_start, period_end, disc_date,
  dividend_disc_date, sales, operating_income, net_income, eps,
  dividend_annual}（金額は円、EPS・配当は円／株）か None。
- ``jquants_fins.forecast_inputs(row)`` が最新予想の行を表示期間の
  構造化予想へ変換し、``fetch_latest_forecast`` が ``forecast``
  キーで返す（取れない場合は None）。テキスト解析はしない。
- ``append_context_values`` はJ-Quantsの構造化予想（または取得
  できない理由）を計算済み指標へ渡す。
- 予想の前年比は、予想の対象期間の直前期間のEDINET実績を分母に
  する。直前期間が無い／単体で連結予想と比較できない場合は不足。
- 予想配当性向の配当は、予想EPSと同じ表示期間のJ-Quants年間
  配当予想を使い、無い場合だけ最新開示の配当予想へフォールバックして
  対象期間が一致するか確認できない旨を明示する。

実ネットワーク・実時刻には依存しない。フィクスチャの数値は架空。
"""
from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given, strategies as st

from app.core.ai_context_indicators import build_indicator_section

PRICE = {"value": 2000, "as_of": date(2026, 12, 11),
         "source": "現在値（夜間取得）"}
DIVIDEND = {"value": 50,
            "source": "日次スナップショット（J-Quantsの年間配当予想・会社予想、"
                      "開示日: 2026-07-31、無料枠は12週間遅延）"}


def _period(end_year, *, basis="consolidated", **values):
    base = {
        "net_sales": 120_000_000_000,
        "operating_income": 12_000_000_000,
        "profit_attributable_to_owners": 8_000_000_000,
        "shareholders_equity": 100_000_000_000,
        "total_assets": 250_000_000_000,
        "basic_eps": 100,
        "issued_shares": 80_000_000,
    }
    base.update(values)
    return {
        "period_start": date(end_year - 1, 4, 1),
        "period_end": date(end_year, 3, 31),
        "basis": basis,
        "accounting_standard": "japanese",
        "values": base,
        "absent_items": [],
    }


def _annual():
    return [_period(2025, net_sales=100_000_000_000,
                    operating_income=10_000_000_000,
                    profit_attributable_to_owners=6_400_000_000,
                    basic_eps=80),
            _period(2026)]


def _forecast(**overrides):
    forecast = {
        "label": "当期予想",
        "period_start": date(2026, 4, 1),
        "period_end": date(2027, 3, 31),
        "disc_date": date(2026, 7, 31),
        "dividend_disc_date": date(2026, 7, 31),
        "sales": 132_000_000_000,
        "operating_income": 13_200_000_000,
        "net_income": 8_800_000_000,
        "eps": 110,
        "dividend_annual": 55,
    }
    forecast.update(overrides)
    return forecast


def _line(section, label):
    for line in section.splitlines():
        if label in line:
            return line
    raise AssertionError(f"「{label}」の行がありません:\n{section}")


def _assert_missing(section, label, *words):
    line = _line(section, label)
    assert any(w in line for w in ("不足", "算出不可")), line
    for word in words:
        assert word in line, line
    return line


def test_forecast_indicators_with_formula_source_and_disclosure():
    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(), forecast=_forecast())

    # 予想PER = 現在値2,000円 ÷ 予想EPS110円 = 18.18倍
    per = _line(section, "予想PER")
    assert "18.18" in per and "倍" in per, per
    assert "2,000" in per and "110" in per, per
    assert "2026-12-11" in per, per            # 株価の時点
    assert "2026-07-31" in per, per            # 開示日
    assert "2027-03-31" in per, per            # 対象期間
    assert "J-Quants" in per and "12週間" in per, per
    assert "予想" in per, per
    # 実績PERの行とは別に残る
    assert "20.00" in _line(section, "PER（実績）")

    # 予想配当性向 = 同期間のJ-Quants年間配当予想55円 ÷ 予想EPS110円
    # = 50.00%（配当予想の正もJ-Quants、#502）
    payout = _line(section, "予想配当性向")
    assert "50.00%" in payout, payout
    assert "55" in payout and "110" in payout, payout
    assert "J-Quants" in payout and "2026-07-31" in payout, payout
    assert "Yahoo" not in payout, payout

    # 予想営業利益率 = 13,200百万円 ÷ 132,000百万円 = 10.00%
    margin = _line(section, "予想営業利益率")
    assert "10.00%" in margin, margin
    assert "13,200" in margin and "132,000" in margin, margin
    assert "J-Quants" in margin and "2026-07-31" in margin, margin

    # 予想の前年比: 売上+10%、営業利益+10%、純利益+10%、EPS+10%
    # （分母は直前期間のEDINET実績、期末2026-03-31）
    for label, forecast_text, actual_text in (
            ("予想売上高成長率", "132,000", "120,000"),
            ("予想営業利益成長率", "13,200", "12,000"),
            ("予想純利益成長率", "8,800", "8,000"),
            ("予想EPS成長率", "110", "100")):
        line = _line(section, label)
        assert "+10.00%" in line, line
        assert forecast_text in line and actual_text in line, line
        assert "EDINET" in line and "実績" in line, line
        assert "2026-03-31" in line, line
        assert "J-Quants" in line and "12週間" in line, line


def test_forecast_indicators_missing_without_forecast():
    section = build_indicator_section(PRICE, DIVIDEND, _annual())
    for label in ("予想PER", "予想配当性向", "予想営業利益率",
                  "予想売上高成長率", "予想営業利益成長率",
                  "予想純利益成長率", "予想EPS成長率"):
        _assert_missing(section, label, "予想")
    # 実績側の指標は従来どおり計算する
    assert "20.00" in _line(section, "PER（実績）")


def test_forecast_reason_is_shown_when_forecast_unavailable():
    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(), forecast=None,
        forecast_reason="この銘柄の業績予想は未蓄積です")
    _assert_missing(section, "予想PER", "未蓄積")


def test_forecast_per_missing_price_and_nonpositive_eps():
    section = build_indicator_section(
        None, DIVIDEND, _annual(), forecast=_forecast())
    _assert_missing(section, "予想PER", "現在値")
    # 現在値に依存しない予想指標は計算する
    assert "10.00%" in _line(section, "予想営業利益率")

    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(), forecast=_forecast(eps=0))
    _assert_missing(section, "予想PER", "0以下")
    _assert_missing(section, "予想配当性向", "0以下")

    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(), forecast=_forecast(eps=None))
    _assert_missing(section, "予想PER", "予想EPS")
    _assert_missing(section, "予想配当性向", "予想EPS")
    _assert_missing(section, "予想EPS成長率", "予想EPS")


def test_payout_uses_jquants_dividend_without_master():
    # 蓄積の予想が無くても同期間のJ-Quants年間配当予想55円で計算する
    # （55 ÷ 110 = 50.00%）。開示日と12週間遅延を明示する。
    section = build_indicator_section(
        PRICE, None, _annual(), forecast=_forecast())
    payout = _line(section, "予想配当性向")
    assert "50.00%" in payout, payout
    assert "55" in payout and "110" in payout, payout
    assert "J-Quants" in payout and "12週間" in payout, payout
    assert "2026-07-31" in payout, payout  # 配当予想の開示日


def test_payout_next_year_forecast_uses_same_period_dividend():
    # 翌期予想でも同期間のJ-Quants年間配当予想を使う。
    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(),
        forecast=_forecast(label="翌期予想",
                           period_start=date(2027, 4, 1),
                           period_end=date(2028, 3, 31)))
    payout = _line(section, "予想配当性向")
    assert "50.00%" in payout, payout
    assert "J-Quants" in payout, payout


def test_payout_missing_without_any_dividend():
    section = build_indicator_section(
        PRICE, None, _annual(),
        forecast=_forecast(dividend_annual=None))
    _assert_missing(section, "予想配当性向", "配当")


def test_forecast_margin_missing_and_nonpositive_sales():
    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(), forecast=_forecast(sales=None))
    _assert_missing(section, "予想営業利益率", "売上")
    _assert_missing(section, "予想売上高成長率", "売上")
    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(), forecast=_forecast(sales=0))
    _assert_missing(section, "予想営業利益率", "0以下")


def test_forecast_growth_needs_immediately_prior_actual():
    # 予想の対象期間の直前期間の実績が無い（系列が古い）場合は不足
    section = build_indicator_section(
        PRICE, DIVIDEND, [_period(2024)], forecast=_forecast())
    for label in ("予想売上高成長率", "予想EPS成長率"):
        _assert_missing(section, label, "直前")
    # 成長率以外は計算できる
    assert "18.18" in _line(section, "予想PER")

    # 系列自体が無い場合も不足として明示する
    section = build_indicator_section(
        PRICE, DIVIDEND, None, forecast=_forecast())
    _assert_missing(section, "予想売上高成長率", "実績")


def test_forecast_growth_rejects_non_consolidated_actual():
    annual = [_period(2025), _period(2026, basis="non_consolidated")]
    section = build_indicator_section(
        PRICE, DIVIDEND, annual, forecast=_forecast())
    _assert_missing(section, "予想売上高成長率", "単体")


def test_forecast_growth_nonpositive_prior_actual():
    annual = [_period(2025),
              _period(2026, operating_income=-1_000_000_000,
                      basic_eps=0)]
    section = build_indicator_section(
        PRICE, DIVIDEND, annual, forecast=_forecast())
    _assert_missing(section, "予想営業利益成長率", "0以下")
    _assert_missing(section, "予想EPS成長率", "0以下")
    assert "+10.00%" in _line(section, "予想売上高成長率")


def test_forecast_inputs_extracts_display_period():
    from app.jquants_fins import forecast_inputs, parse_fins_payload
    row = parse_fins_payload({"data": [{
        "DiscDate": "2026-07-31", "DiscTime": "15:45:00",
        "Code": "99990", "DiscNo": "202607310001",
        "CurFYSt": "2026-04-01", "CurFYEn": "2027-03-31",
        "NxtFYSt": "2027-04-01", "NxtFYEn": "2028-03-31",
        "FSales": "132000000000", "FOP": "13200000000",
        "FNP": "8800000000", "FEPS": "110", "FDivAnn": "55",
        "NxFSales": "140000000000", "NxFEPS": "120",
    }]})[0]
    forecast = forecast_inputs(row)
    assert forecast["label"] == "当期予想"
    assert forecast["period_start"] == date(2026, 4, 1)
    assert forecast["period_end"] == date(2027, 3, 31)
    assert forecast["disc_date"] == date(2026, 7, 31)
    assert forecast["sales"] == Decimal("132000000000")
    assert forecast["eps"] == Decimal("110")
    assert forecast["dividend_annual"] == Decimal("55")

    row = parse_fins_payload({"data": [{
        "DiscDate": "2026-05-15", "Code": "99990",
        "DiscNo": "202605150001",
        "CurFYSt": "2025-04-01", "CurFYEn": "2026-03-31",
        "NxtFYSt": "2026-04-01", "NxtFYEn": "2027-03-31",
        "NxFSales": "132000000000", "NxFEPS": "110",
        "NxFDivAnn": "55",
    }]})[0]
    forecast = forecast_inputs(row)
    assert forecast["label"] == "翌期予想"
    assert forecast["period_start"] == date(2026, 4, 1)
    assert forecast["sales"] == Decimal("132000000000")


def test_fetch_latest_forecast_returns_structured_forecast(monkeypatch):
    from app.core.ai_jquants_forecast import fetch_latest_forecast
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    result = fetch_latest_forecast("9999")
    assert result["status"] == "unavailable"
    assert result["forecast"] is None


def test_append_context_values_passes_forecast_to_indicators():
    from app.core.ai_context import append_context_values

    def jgb():
        return {"yield_percent": 1.234,
                "reference_date": date(2026, 12, 10),
                "source_url": "https://example.test/jgb"}

    def edinet(code):
        return {"status": "ok", "stock_code": code, "text": "EDINET本文",
                "series": {"annual": _annual(), "interim": None}}

    def jquants(code):
        return {"status": "ok", "reason": None,
                "text": "会社予想（開示日: 2026-07-31）",
                "forecast": _forecast()}

    ctx = append_context_values(
        "基本文脈", "9999", jgb_fetcher=jgb, edinet_fetcher=edinet,
        jquants_fetcher=jquants,
        indicator_inputs={"price": PRICE, "dividend": DIVIDEND})
    indicators = ctx.split("## 計算済み指標", 1)[1]
    assert "18.18" in _line(indicators, "予想PER")
    assert "+10.00%" in _line(indicators, "予想売上高成長率")


def test_append_context_values_forecast_failure_marks_indicators():
    from app.core.ai_context import append_context_values

    def jgb():
        return {"yield_percent": 1.234,
                "reference_date": date(2026, 12, 10),
                "source_url": "https://example.test/jgb"}

    def edinet(code):
        return {"status": "ok", "stock_code": code, "text": "EDINET本文",
                "series": {"annual": _annual(), "interim": None}}

    def no_data(code):
        return {"status": "no_data", "reason": "未蓄積",
                "text": "業績予想は未蓄積です。不足として明示し、"
                        "推測で補わないでください。",
                "forecast": None}

    ctx = append_context_values(
        "基本文脈", "9999", jgb_fetcher=jgb, edinet_fetcher=edinet,
        jquants_fetcher=no_data,
        indicator_inputs={"price": PRICE, "dividend": DIVIDEND})
    indicators = ctx.split("## 計算済み指標", 1)[1]
    _assert_missing(indicators, "予想PER", "未蓄積")
    # 実績側は計算できる
    assert "20.00" in _line(indicators, "PER（実績）")


@pytest.mark.property
@given(price=st.floats(min_value=1, max_value=1_000_000,
                       allow_nan=False, allow_infinity=False),
       eps=st.floats(min_value=0.01, max_value=100_000,
                     allow_nan=False, allow_infinity=False))
def test_forecast_per_property(price, eps):
    section = build_indicator_section(
        {"value": price, "as_of": date(2026, 12, 11),
         "source": "現在値（夜間取得）"},
        None, None, forecast=_forecast(eps=eps))
    assert f"{price / eps:.2f}倍" in _line(section, "予想PER")


def test_forecast_margin_missing_operating_income():
    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(),
        forecast=_forecast(operating_income=None))
    _assert_missing(section, "予想営業利益率", "営業利益")
    _assert_missing(section, "予想営業利益成長率", "営業利益")


def test_forecast_growth_unknown_period_and_length_mismatch():
    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(),
        forecast=_forecast(period_start=None, period_end=None))
    _assert_missing(section, "予想売上高成長率", "対象期間")
    # 対象期間の長さが直前期間と大きく違う予想は前年比にしない
    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(),
        forecast=_forecast(period_end=date(2026, 9, 30)))
    _assert_missing(section, "予想売上高成長率", "長さ")


def test_forecast_growth_missing_prior_actual_value():
    annual = [_period(2025), _period(2026, net_sales=None)]
    section = build_indicator_section(
        PRICE, DIVIDEND, annual, forecast=_forecast())
    _assert_missing(section, "予想売上高成長率", "実績")
    assert "+10.00%" in _line(section, "予想営業利益成長率")


def test_payout_falls_back_to_master_dividend_with_note():
    # 同期間の年間配当予想が無い場合は配当マスタ値で計算し、
    # 対象期間が一致するか確認できないため参考である旨を明示する。
    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(),
        forecast=_forecast(label="翌期予想", dividend_annual=None))
    payout = _line(section, "予想配当性向")
    assert "45.45%" in payout, payout  # 50 ÷ 110
    assert "参考" in payout and "対象期間" in payout, payout


def test_payout_ignores_negative_dividend_values():
    section = build_indicator_section(
        PRICE, {"value": -10, "source": "配当マスタ"},
        _annual(), forecast=_forecast())
    payout = _line(section, "予想配当性向")
    assert "50.00%" in payout and "J-Quants" in payout, payout
    section = build_indicator_section(
        PRICE, None, _annual(),
        forecast=_forecast(dividend_annual=-5))
    _assert_missing(section, "予想配当性向", "配当")


def test_append_context_values_jquants_error_marks_indicators():
    from app.core.ai_context import append_context_values

    def jgb():
        return {"yield_percent": 1.234,
                "reference_date": date(2026, 12, 10),
                "source_url": "https://example.test/jgb"}

    def edinet(code):
        return {"status": "ok", "stock_code": code, "text": "EDINET本文",
                "series": {"annual": _annual(), "interim": None}}

    def boom(code):
        raise RuntimeError("接続できません")

    ctx = append_context_values(
        "基本文脈", "9999", jgb_fetcher=jgb, edinet_fetcher=edinet,
        jquants_fetcher=boom,
        indicator_inputs={"price": PRICE, "dividend": DIVIDEND})
    indicators = ctx.split("## 計算済み指標", 1)[1]
    _assert_missing(indicators, "予想PER", "接続できません")
    assert "20.00" in _line(indicators, "PER（実績）")
