"""Issue #545: ミラー向け派生指標を文脈へプログラム計算で供給する。

仕様（Issue #545 本文＋定義決定・定義補正コメント 2026-12-19）:

- Debt-to-Capital: 直近年度末、有利子負債÷（有利子負債＋株主資本）
  ×100。日本基準は短期借入金・1年内返済予定長期借入金・長期借入金・
  1年内償還予定社債・社債の5区分の合計（行なし区分は0）。IFRSは
  有利子負債（流動）＋（非流動）。リース負債は含めない。全区分とも
  行なしでも、直近年度の株主資本が取れていれば貸借対照表に借入金・
  社債の行自体が無い形として有利子負債0で0.00%と計算し、「有利子
  負債の行が無いため0として計算」の旨を明記する（IFRSの集約2行が
  両方行なしの場合も同じ）。財務系列自体が無い・株主資本が取れない
  場合は不足、株主資本が0以下なら算出不可。入力金額も併記する。
- フリーキャッシュフロー: 営業CF＋投資CFの年次系列（そろう年度
  のみ）。1株当たりFCFは直近年度FCF÷発行済株式総数（自己株式を
  含む、期末）。
- 配当CAGR: 配当履歴系列（特別配当込み、分割調整済み水準）から
  直近5年と直近10年（始点はそれぞれ5年前・10年前の決算期）。
  始点・終点が0以下・無配・行なし、または年数が足りない期間は
  算出不可として理由付きで明示する。対象期間と特別配当込みを明記。
- P/S: 時価総額（日次スナップショット保存値、自己株式を除く。
  Issue #584 で現在値×発行済株式総数から変更）÷直近年度売上高。
  売上高が0以下なら算出不可。入力も併記する。
- インタレスト・カバレッジ: 支払利息を抽出していないため、不足
  として理由付きで明示する。

置き場所は既存の型に合わせ「## 計算済み指標」節
（build_indicator_section）に1指標1行で足す。入力が欠ける指標も
行を落とさず不足／算出不可として明示し、値を捏造しない。

行があって値が「－」の有利子負債区分は、行なし（0として扱う）と
区別し、0と断定せず不足として明示する（既存の「－は0と断定
しない」方針）。

ミラースキル文面・DBは対象外とし、文脈供給の振る舞いだけを固定
する。実時刻・実ネットワークには依存しない。数値は架空。
"""

from datetime import date, datetime, timezone

from app.core.ai_context_indicators import build_indicator_section

PRICE = {"value": 2000, "as_of": date(2026, 12, 11),
         "source": "現在値（株式相場表の終値）"}
DIVIDEND = {"value": 40, "source": "配当マスタ（会社予想）"}
SHARES = 80_000_000

# 年間配当（特別配当込み）の架空系列。直近2026年40円に対し
# 5年前2021年20円・10年前2016年10円で、どちらもCAGRは
# 2の5乗根−1＝約14.87%。
DPS = {2015: 8, 2016: 10, 2017: 12, 2018: 14, 2019: 16, 2020: 18,
       2021: 20, 2022: 24, 2023: 28, 2024: 32, 2025: 36, 2026: 40}
# FCF（百万円）の架空系列。営業CF＝FCF＋4,000、投資CF＝−4,000。
FCF_M = {2019: 1_000, 2020: 2_000, 2021: 3_000, 2022: 4_000,
         2023: 5_000, 2024: 6_000, 2025: 7_000, 2026: 8_000}


def _window(year, dps_map):
    entries = []
    for years_ago in (4, 3, 2, 1, 0):
        value = dps_map.get(year - years_ago, "absent")
        if value == "absent":
            entries.append({
                "years_ago": years_ago,
                "dividend_per_share": None,
                "interim_dividend_per_share": None,
                "absent_items": ["dividend_per_share",
                                 "interim_dividend_per_share"],
            })
        else:
            entries.append({
                "years_ago": years_ago,
                "dividend_per_share": value,
                "interim_dividend_per_share":
                    None if value is None else value / 2,
                "absent_items": [],
            })
    return entries


def _period(year, *, values=None, absent=(), standard="japanese",
            dps_map=None, window=True):
    merged = {
        "net_sales": 80_000_000_000,
        "operating_income": 8_000_000_000,
        "profit_attributable_to_owners": 5_000_000_000,
        "shareholders_equity": 75_000_000_000,
        "total_assets": 200_000_000_000,
        "basic_eps": 62.5,
        "issued_shares": SHARES,
        "operating_cash_flow": (FCF_M[year] + 4_000) * 1_000_000,
        "investing_cash_flow": -4_000_000_000,
        # 有利子負債（日本基準）合計25,000百万円。1年内償還予定
        # 社債は行なし（0として扱う）で、株主資本75,000百万円に
        # 対しDebt-to-Capitalは25.00%。
        "short_term_loans": 5_000_000_000,
        "current_portion_of_long_term_loans": 5_000_000_000,
        "long_term_loans": 10_000_000_000,
        "bonds_payable": 5_000_000_000,
        # IFRSの集約行も合計25,000百万円にそろえる。
        "interest_bearing_liabilities_current": 10_000_000_000,
        "interest_bearing_liabilities_noncurrent": 15_000_000_000,
    }
    merged.update(values or {})
    absent_items = ["current_portion_of_bonds", *absent]
    period = {
        "period_start": date(year - 1, 4, 1),
        "period_end": date(year, 3, 31),
        "basis": "consolidated",
        "accounting_standard": standard,
        "values": merged,
        "absent_items": absent_items,
        "source": {"doc_id": f"S100{year}",
                   "doc_description": "有価証券報告書",
                   "submit_datetime": datetime(
                       year, 6, 25, tzinfo=timezone.utc)},
    }
    if window:
        period["dividend_window"] = _window(
            year, DPS if dps_map is None else dps_map)
    return period


def _annual(years=range(2019, 2027), **kwargs):
    return [_period(year, **kwargs) for year in years]


# 保存時価総額（#584）。従来の現在値×発行済株式総数と同値に置く。
SAVED = {
    "pbr": None, "pbr_disc_date": None,
    "equity_ratio": None, "equity_ratio_disc_date": None,
    "market_cap_m": 160_000,
    "market_cap_disc_date": date(2026, 2, 12),
    "roe": None, "roe_disc_date": None,
}


def _section(annual=None, price=PRICE, saved=SAVED):
    annual = _annual() if annual is None else annual
    try:
        return build_indicator_section(
            price, DIVIDEND, annual, saved_indicators=saved)
    except TypeError as error:
        # #584 実装前は saved_indicators 未対応。従来呼び方へ落とし、
        # 仕様変更に触れる検証だけが赤になるようにする。
        if "unexpected keyword" in str(error) \
                and "saved_indicators" in str(error):
            return build_indicator_section(price, DIVIDEND, annual)
        raise


def _line(section, prefix):
    for line in section.splitlines():
        if line.startswith(prefix):
            return line
    raise AssertionError(f"「{prefix}」の行がありません:\n{section}")


def _assert_missing(section, prefix, *reason_words):
    line = _line(section, prefix)
    assert any(w in line for w in ("不足", "算出不可", "対象外")), line
    for word in reason_words:
        assert word in line, line
    return line


# ------------------------------------------------------- Debt-to-Capital

def test_debt_to_capital_japanese():
    line = _line(_section(), "- Debt-to-Capital:")
    assert "25.00%" in line, line
    # 入力金額（百万円）と定義・対象時点・出典を明示する。
    assert "25,000百万円" in line, line
    assert "75,000百万円" in line, line
    for word in ("短期借入金", "1年内返済予定長期借入金", "長期借入金",
                 "1年内償還予定社債", "社債", "リース負債は含め",
                 "2026-03-31", "EDINET"):
        assert word in line, line


def test_debt_to_capital_absent_component_is_zero():
    # 社債も行なしなら有利子負債20,000百万円で21.05%。
    annual = _annual()
    annual[-1] = _period(2026, absent=("bonds_payable",))
    line = _line(_section(annual), "- Debt-to-Capital:")
    assert "21.05%" in line, line
    assert "20,000百万円" in line, line


def test_debt_to_capital_all_components_absent_is_zero():
    # 定義補正（#545）: 株主資本が取れていれば、全区分行なしは
    # 貸借対照表に借入金・社債の行自体が無い形として0で計算する。
    annual = _annual()
    annual[-1] = _period(2026, absent=(
        "short_term_loans", "current_portion_of_long_term_loans",
        "long_term_loans", "bonds_payable"))
    line = _line(_section(annual), "- Debt-to-Capital:")
    assert "0.00%" in line, line
    assert "有利子負債の行が無いため0として計算しています" in line, line
    assert "有利子負債 0百万円" in line, line
    assert "75,000百万円" in line, line
    assert "不足" not in line, line


def test_debt_to_capital_all_absent_without_equity_is_missing():
    # 株主資本が取れない場合は、貸借対照表自体を確認できないため
    # 全区分行なしを0と断定せず不足のままにする。
    annual = _annual()
    annual[-1] = _period(2026, absent=(
        "short_term_loans", "current_portion_of_long_term_loans",
        "long_term_loans", "bonds_payable", "shareholders_equity"))
    _assert_missing(_section(annual), "- Debt-to-Capital:",
                    "不足", "株主資本")


def test_debt_to_capital_all_absent_nonpositive_equity():
    annual = _annual()
    annual[-1] = _period(
        2026, values={"shareholders_equity": 0}, absent=(
            "short_term_loans", "current_portion_of_long_term_loans",
            "long_term_loans", "bonds_payable"))
    _assert_missing(_section(annual), "- Debt-to-Capital:",
                    "算出不可", "株主資本")


def test_debt_to_capital_dash_with_rest_absent_is_missing():
    # 「－」（行あり値なし）の区分がある場合は、残りが全て行なしでも
    # 0と断定せず不足のままにする。
    annual = _annual()
    annual[-1] = _period(
        2026, values={"long_term_loans": None}, absent=(
            "short_term_loans", "current_portion_of_long_term_loans",
            "bonds_payable"))
    _assert_missing(_section(annual), "- Debt-to-Capital:",
                    "不足", "－", "0と断定しません")


def test_debt_to_capital_dash_component_is_missing():
    # 行があって「－」の区分は0と断定しない。
    annual = _annual()
    annual[-1] = _period(2026, values={"long_term_loans": None})
    _assert_missing(_section(annual), "- Debt-to-Capital:", "－")


def test_debt_to_capital_nonpositive_equity_is_not_calculable():
    annual = _annual()
    annual[-1] = _period(
        2026, values={"shareholders_equity": 0})
    _assert_missing(_section(annual), "- Debt-to-Capital:",
                    "算出不可", "株主資本")


def test_debt_to_capital_missing_equity_is_missing():
    annual = _annual()
    annual[-1] = _period(2026, absent=("shareholders_equity",))
    _assert_missing(_section(annual), "- Debt-to-Capital:",
                    "不足", "株主資本")


def test_debt_to_capital_ifrs():
    annual = _annual(standard="ifrs")
    line = _line(_section(annual), "- Debt-to-Capital:")
    assert "25.00%" in line, line
    assert "25,000百万円" in line, line
    for word in ("有利子負債（流動）", "有利子負債（非流動）",
                 "リース負債は含め", "EDINET"):
        assert word in line, line


def test_debt_to_capital_ifrs_one_absent_is_zero():
    annual = _annual(standard="ifrs")
    annual[-1] = _period(
        2026, standard="ifrs",
        absent=("interest_bearing_liabilities_noncurrent",))
    line = _line(_section(annual), "- Debt-to-Capital:")
    # 有利子負債10,000百万円÷（10,000＋75,000）＝11.76%。
    assert "11.76%" in line, line


def test_debt_to_capital_ifrs_both_absent_is_zero():
    # IFRSの集約2行が両方行なしの場合も、株主資本が取れていれば
    # 有利子負債0として0.00%と計算し、その旨を明記する。
    annual = _annual(standard="ifrs")
    annual[-1] = _period(2026, standard="ifrs", absent=(
        "interest_bearing_liabilities_current",
        "interest_bearing_liabilities_noncurrent"))
    line = _line(_section(annual), "- Debt-to-Capital:")
    assert "0.00%" in line, line
    assert "有利子負債の行が無いため0として計算しています" in line, line
    assert "有利子負債 0百万円" in line, line
    assert "不足" not in line, line


def test_debt_to_capital_ifrs_dash_with_other_absent_is_missing():
    annual = _annual(standard="ifrs")
    annual[-1] = _period(
        2026, standard="ifrs",
        values={"interest_bearing_liabilities_current": None},
        absent=("interest_bearing_liabilities_noncurrent",))
    _assert_missing(_section(annual), "- Debt-to-Capital:",
                    "不足", "－", "0と断定しません")


def test_debt_to_capital_without_annual_is_missing():
    _assert_missing(_section([]), "- Debt-to-Capital:", "不足")


# ------------------------------------------------- フリーキャッシュフロー

def test_free_cash_flow_series():
    line = _line(_section(), "- フリーキャッシュフロー:")
    for year, fcf_m in FCF_M.items():
        assert f"{year}-03-31 {fcf_m:,}百万円" in line, line
    for word in ("営業CF", "投資CF", "EDINET"):
        assert word in line, line


def test_free_cash_flow_excludes_incomplete_years():
    annual = _annual()
    annual[5] = _period(2024, absent=("investing_cash_flow",))
    line = _line(_section(annual), "- フリーキャッシュフロー:")
    assert "2024-03-31" not in line, line
    assert "2026-03-31 8,000百万円" in line, line


def test_free_cash_flow_without_complete_year_is_missing():
    annual = [_period(year, absent=("operating_cash_flow",))
              for year in range(2019, 2027)]
    _assert_missing(_section(annual), "- フリーキャッシュフロー:",
                    "不足")
    _assert_missing(_section([]), "- フリーキャッシュフロー:", "不足")


def test_free_cash_flow_per_share():
    line = _line(_section(), "- 1株当たりフリーキャッシュフロー:")
    # 直近年度FCF 8,000百万円÷発行済株式総数80,000,000株＝100円。
    assert "100円" in line, line
    for word in ("8,000百万円", "80,000,000株", "自己株式を含む",
                 "2026-03-31", "EDINET"):
        assert word in line, line


def test_free_cash_flow_per_share_latest_missing():
    # 過去年度がそろっていても直近年度が欠ければ不足。
    annual = _annual()
    annual[-1] = _period(2026, absent=("investing_cash_flow",))
    _assert_missing(_section(annual),
                    "- 1株当たりフリーキャッシュフロー:", "不足")


def test_free_cash_flow_per_share_shares_missing_or_zero():
    annual = _annual()
    annual[-1] = _period(2026, absent=("issued_shares",))
    _assert_missing(_section(annual),
                    "- 1株当たりフリーキャッシュフロー:",
                    "発行済株式総数")
    annual[-1] = _period(2026, values={"issued_shares": 0})
    _assert_missing(_section(annual),
                    "- 1株当たりフリーキャッシュフロー:",
                    "算出不可")


# ------------------------------------------------------------ 配当CAGR

def test_dividend_cagr_five_and_ten_years():
    line = _line(_section(), "- 配当CAGR:")
    assert "直近5年" in line and "+14.87%" in line, line
    assert "直近10年" in line, line
    # 対象期間（始点・終点の決算期と配当）と定義を明示する。
    for word in ("2021-03-31", "2016-03-31", "2026-03-31",
                 "20円", "10円", "40円", "特別配当込み",
                 "分割調整", "EDINET"):
        assert word in line, line


def test_dividend_cagr_ten_years_not_enough_history():
    # 2022〜2026年の有報の窓では2018年までしか遡れず10年に足りない。
    annual = _annual(years=range(2022, 2027))
    line = _line(_section(annual), "- 配当CAGR:")
    assert "直近5年" in line and "+14.87%" in line, line
    assert "直近10年" in line and "算出不可" in line, line


def test_dividend_cagr_start_zero_is_not_calculable():
    dps = {**DPS, 2021: 0}
    annual = _annual(dps_map=dps)
    line = _line(_section(annual), "- 配当CAGR:")
    assert "直近5年" in line and "算出不可" in line, line
    # 10年は始点2016年が正のため算出できる。
    assert "+14.87%" in line, line


def test_dividend_cagr_start_no_dividend_is_not_calculable():
    dps = {**DPS, 2021: None}
    annual = _annual(dps_map=dps)
    line = _line(_section(annual), "- 配当CAGR:")
    assert "算出不可" in line and "無配" in line, line


def test_dividend_cagr_start_absent_is_not_calculable():
    dps = {year: value for year, value in DPS.items() if year != 2021}
    annual = _annual(dps_map=dps)
    line = _line(_section(annual), "- 配当CAGR:")
    assert "算出不可" in line and "行なし" in line, line


def test_dividend_cagr_end_no_dividend_is_not_calculable():
    dps = {**DPS, 2026: None}
    annual = _annual(dps_map=dps)
    line = _line(_section(annual), "- 配当CAGR:")
    assert "算出不可" in line and "無配" in line, line
    assert "%" not in line.split("（")[0], line


def test_dividend_cagr_without_history():
    annual = _annual(window=False)
    _assert_missing(_section(annual), "- 配当CAGR:", "不足")
    _assert_missing(_section([]), "- 配当CAGR:", "不足")


def test_dividend_cagr_no_dividend_rows_is_out_of_scope():
    annual = _annual(dps_map={})
    _assert_missing(_section(annual), "- 配当CAGR:", "対象外")


# ------------------------------------------------------------------ P/S

def test_price_to_sales():
    line = _line(_section(), "- P/S")
    # 保存時価総額160,000百万円÷売上高80,000百万円＝2.00倍（#584）。
    assert "2.00倍" in line, line
    for word in ("160,000百万円", "80,000百万円", "保存値",
                 "自己株式を除く", "2026-02-12", "12週間遅延",
                 "2026-03-31", "EDINET"):
        assert word in line, line
    assert "自己株式を含む" not in line, line


def test_price_to_sales_nonpositive_sales():
    annual = _annual()
    annual[-1] = _period(2026, values={"net_sales": 0})
    _assert_missing(_section(annual), "- P/S", "算出不可", "売上高")


def test_price_to_sales_missing_inputs():
    annual = _annual()
    annual[-1] = _period(2026, absent=("net_sales",))
    _assert_missing(_section(annual), "- P/S", "不足", "売上高")
    # 現在値・発行済株式総数は保存時価総額を使うため不要（#584）
    assert "2.00倍" in _line(_section(price=None), "- P/S")
    annual[-1] = _period(2026, absent=("issued_shares",))
    assert "2.00倍" in _line(_section(annual), "- P/S")
    # 保存時価総額が無ければ現在値×株数へフォールバックしない
    _assert_missing(_section(saved=None), "- P/S", "不足", "保存値")
    _assert_missing(_section([]), "- P/S", "不足")


# --------------------------------------------- インタレスト・カバレッジ

def test_interest_coverage_is_missing_with_reason():
    for annual in (None, []):
        _assert_missing(_section(annual),
                        "- インタレスト・カバレッジ:",
                        "不足", "支払利息を抽出していない")


def test_all_new_lines_present_without_annual():
    section = _section([])
    for prefix in ("- Debt-to-Capital:", "- フリーキャッシュフロー:",
                   "- 1株当たりフリーキャッシュフロー:",
                   "- 配当CAGR:", "- P/S",
                   "- インタレスト・カバレッジ:"):
        _line(section, prefix)


def test_debt_to_capital_negative_total_is_not_calculable():
    annual = _annual()
    annual[-1] = _period(
        2026, values={"short_term_loans": -100_000_000_000},
        absent=("current_portion_of_long_term_loans", "long_term_loans",
                "bonds_payable"))
    _assert_missing(_section(annual), "- Debt-to-Capital:", "算出不可")


def test_price_to_sales_zero_shares_still_uses_saved_cap():
    # 発行済株式総数が0でも、P/S は保存時価総額から出す（#584）
    annual = _annual()
    annual[-1] = _period(2026, values={"issued_shares": 0})
    assert "2.00倍" in _line(_section(annual), "- P/S")
