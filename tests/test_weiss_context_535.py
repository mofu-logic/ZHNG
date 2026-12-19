"""Issue #535: ワイス試行で不足とされた指標を文脈へプログラム計算で供給する。

仕様（Issue #535 本文「文脈供給（プログラム計算）」）:

- 20日平均売買代金：株式相場表の日次データ（終値×出来高）の直近
  20営業日平均。対象期間と営業日数を明示し、不足時は不足と明示する。
- DOE（株主資本配当率）の年次系列：各期の配当と株主資本系列から計算。
  定義（期末株主資本ベース等）と特別配当込みであることを明示する。
- 配当の増減年数：配当履歴から増配・減配・横ばい・無配の年数を
  数え上げ、直近の減配年も示す。特別配当込みであることを明示する。
- EPS増加年度数：財務系列から前年超えの年数を数え上げ、対象年数と
  分割調整の有無を明示する。
- いずれも決まった指標はモデルに考えさせずプログラムで計算して
  文脈に渡す既存方針（#472）に沿い、文脈の肥大化に注意する。

ワイスのスキル修正（ai_skills id=19、DB反映）は本ファイルの対象外
とし、文脈供給の振る舞いだけを固定する。

本ファイルが固定する命名・配置・定義の契約（実装担当への引き渡し）:

- 置き場所は既存の型に合わせ、「## 計算済み指標」節
  （``app.core.ai_context_indicators.build_indicator_section``）に
  1指標1行で足す。行のラベルは「20日平均売買代金」
  「DOE（株主資本配当率）」「配当の増減年数」「EPS増加年度数」。
  入力が欠ける指標も行を落とさず不足／算出不可として理由付きで
  明示し、値を捏造しない（#472 と同じ）。
- ``build_indicator_section(price, dividend, annual, forecast=None,
  forecast_reason=None, trading_days=None)`` とし、trading_days は
  ``{"snap_date": date, "close_price": 数値|None,
  "volume": 数値|None}`` の列か None／空列。順序は問わず日付順に
  扱う。既存の呼び方（trading_days なし）でも落ちず、売買代金だけ
  不足として明示する。
- 20日平均売買代金は、終値と出来高の両方がある日（出来高0の
  売買なし日を含む）を営業日として数え、直近20営業日の
  「終値×出来高」の平均（日ごとの積の平均で、平均終値×平均出来高
  ではない）。対象期間（開始日〜終了日、ISO日付）と「20営業日」、
  定義と出典（株式相場表）を明示する。使える日が20日に満たない
  場合は、少ない日数で平均して20日平均と称さず、不足として
  使える営業日数と必要な20営業日を示す。
- ``collect_indicator_inputs(conn, code)`` は既存の price／dividend
  に加えて ``"trading_days"`` を返す。daily_snapshots の当該銘柄で
  終値・出来高の両方がある行の直近20営業日分を古い順に
  ``{"snap_date", "close_price", "volume"}`` で返し、無ければ空list。
  相談作成経路はこれを従来どおり append_context_values へ渡す。
  ``append_context_values`` は indicator_inputs に trading_days が
  無い既存の形でも落ちず、売買代金を不足として明示する。EDINETが
  取れなくても売買代金はDBの事実から計算し、DOE・増減年数・
  EPS増加年度数は不足として明示する。
- DOEの定義は本ファイルで次のとおり固定する（Issueの「実装側で
  判断して記録する」に対する判断）：期末株主資本ベースで、
  DOE = 年間1株配当（特別配当込み、各期の有報の当期の値）×
  発行済株式総数（自己株式を含む、期末）÷ 期末株主資本 × 100。
  各期の値同士で水準をそろえるため、株式分割を跨いでも分割前の
  年度だけ分割倍率分ずれない（分割調整済み系列の1株配当に当時の
  発行済株式総数を掛ける組み合わせにしない）。ROEが期末株主資本
  ベースである既存の型とそろえ、
  配当金支払額（CF）は支払時期が配当の帰属年度とずれるため使わない。
  系列は決算期（YYYY-MM-DD）と値（%）の組を年ごとに示し、定義・
  特別配当込み・自己株式を含む旨・出典（EDINET）を同じ行に明示する。
  当期の配当と株主資本・発行済株式総数がそろう年度だけを出し、
  無配（「－」）・行なし・株主資本や発行済株式総数が無い／0以下の
  年度は0%と断定せず系列から除く。1年も出せなければ不足と明示する。
- 配当の増減年数は、配当履歴系列（build_dividend_history の
  分割調整済み水準。生の窓の値で数えて分割年に減配と誤らない）
  全体について数える。増配・減配・横ばいは前年と当年とも年間配当
  の値がある年同士の比較で数え、無配（「－」）の年は無配年数に
  数えて比較には入れず（0と断定しない）、行なしの年は無配にも
  比較にも入れない。対象期間（決算期の範囲と年数）・特別配当込み・
  出典（EDINET）を明示し、直近の減配は決算期で示す（無ければ
  「直近の減配: なし」の趣旨を明示する）。配当履歴が無い
  （窓自体が無い旧キャッシュ、配当の行が無い銘柄）場合は
  不足／対象外として明示する。
- EPS増加年度数は、年度系列の基本EPSが前年度を超えた年数。
  対象年数は比較できた年数（前年度があり、両年度ともEPSの値が
  あり、期末の隔たりが約1年で、連結／単体と会計基準が前年度と
  同じ年）として明示し、対象期間の決算期の範囲も示す。EPSが無い
  年・期間が飛んだ年・基準が変わった年は比較に入れない。
  分割調整は行わず、各期の有報のEPSをそのまま使うことを
  「分割調整」なし／未調整の趣旨で明示する（配当履歴のような
  比率調整はEPSには適用しない判断）。比較できる年が無ければ
  不足として明示する。

実時刻・実ネットワークには依存しない。フィクスチャの数値は架空。

Red の確認（想定）: 現行コードの計算済み指標に上記4行が無く、
build_indicator_section は trading_days を受け取らず、
collect_indicator_inputs は trading_days を返さないため、全件が
期待した理由で失敗する想定。セットアップ由来のエラーでは
失敗しないこと。
"""

import re
from datetime import date, datetime, timedelta, timezone

import pytest

from app.core import ai_context
from app.core.ai_context_indicators import build_indicator_section
from conftest import seed_settings, seed_stock_holding

CODE = "9999"
BASE_CONTEXT = "## 基本情報\n銘柄名: テスト銘柄"
JGB_URL = "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv"
PRICE = {"value": 2000, "as_of": date(2026, 12, 11),
         "source": "現在値（株式相場表の終値）"}
DIVIDEND = {"value": 40, "source": "配当マスタ（会社予想）"}

# 年間配当（特別配当込み）の架空系列。2019年は無配（「－」）。
# 増配3年（2017・2022・2025）／減配1年（2023）／横ばい5年
# （2016・2018・2021・2024・2026）／無配1年（2019）、全12年分。
DPS = {2015: 10, 2016: 10, 2017: 15, 2018: 15, 2019: None,
       2020: 20, 2021: 20, 2022: 30, 2023: 25, 2024: 25,
       2025: 40, 2026: 40}
# 基本EPSの架空系列。前年超え4年（2020・2022・2024・2026）、
# 比較できた対象は7年。
EPS = {2019: 50, 2020: 60, 2021: 55, 2022: 70, 2023: 70,
       2024: 80, 2025: 75, 2026: 90}
# 期末株主資本（百万円）。発行済株式総数80,000,000株と合わせて
# DOEは 2020:3.20%／2021:2.50%／2022:3.00%／2023:2.50%／
# 2024:2.50%／2025:3.20%／2026:3.20%（2019は無配で系列外）。
EQUITY_M = {2019: 40_000, 2020: 50_000, 2021: 64_000, 2022: 80_000,
            2023: 80_000, 2024: 80_000, 2025: 100_000, 2026: 100_000}
SHARES = 80_000_000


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


def _period(year, *, dps_map=None, eps=None, equity_m=None,
            shares=SHARES, absent=(), basis="consolidated",
            standard="japanese", window=True, window_map=None):
    values = {
        "net_sales": 120_000_000_000,
        "operating_income": 12_000_000_000,
        "profit_attributable_to_owners": 8_000_000_000,
        "shareholders_equity": (EQUITY_M[year] if equity_m is None
                                else equity_m) * 1_000_000,
        "total_assets": 250_000_000_000,
        "basic_eps": EPS[year] if eps is None else eps,
        "diluted_eps": 76,
        "issued_shares": shares,
    }
    period = {
        "period_start": date(year - 1, 4, 1),
        "period_end": date(year, 3, 31),
        "basis": basis,
        "accounting_standard": standard,
        "values": values,
        "absent_items": list(absent),
        "source": {"doc_id": f"S100{year}",
                   "doc_description": "有価証券報告書",
                   "submit_datetime": datetime(
                       year, 6, 25, tzinfo=timezone.utc)},
    }
    if window:
        period["dividend_window"] = _window(
            year, window_map if window_map is not None
            else (DPS if dps_map is None else dps_map))
    return period


def _annual(*, dps_map=None, absent_by_year=None, window=True):
    absent_by_year = absent_by_year or {}
    return [_period(year, dps_map=dps_map, window=window,
                    absent=absent_by_year.get(year, ()))
            for year in range(2019, 2027)]


def _weekdays(count, start=date(2026, 11, 9)):
    days = []
    day = start
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def _trading_days(count=25):
    """終値と出来高が逆向きに動く架空の日次データ（古い順）。

    25日分の直近20営業日（2026-11-16〜2026-12-11）の
    終値×出来高の平均は22,400,000円。平均終値×平均出来高とは
    一致しないため、日ごとの積の平均であることを区別できる。
    """
    return [{"snap_date": day, "close_price": 1000 + 100 * i,
             "volume": 1000 * (25 - i)}
            for i, day in enumerate(_weekdays(count))]


_DEFAULT = object()


def _section(*, price=PRICE, dividend=DIVIDEND, annual=_DEFAULT,
             trading_days=_DEFAULT):
    kwargs = {}
    if trading_days is not _DEFAULT:
        kwargs["trading_days"] = trading_days
    try:
        return build_indicator_section(
            price, dividend,
            _annual() if annual is _DEFAULT else annual, **kwargs)
    except TypeError as error:
        if "trading_days" in str(error):
            pytest.fail(
                "build_indicator_section が trading_days を"
                f"受け取りません: {error}")
        raise


def _line(section, label):
    marker = "## 計算済み指標"
    if marker in section:
        section = section.split(marker, 1)[1]
    for line in section.splitlines():
        if label in line:
            return line
    raise AssertionError(f"「{label}」の行がありません:\n{section}")


def _assert_missing(section, label, *reason_words):
    line = _line(section, label)
    assert any(w in line for w in ("不足", "算出不可", "対象外")), line
    for word in reason_words:
        assert word in line, line
    return line


def _assert_count(line, label, count):
    assert re.search(rf"{label}\D{{0,4}}{count}\s*年", line), line


# ------------------------------------------------- 20日平均売買代金

def test_trading_value_average_uses_latest_20_days():
    # 順序を逆にして渡しても日付順の直近20営業日で計算する
    section = _section(trading_days=list(reversed(_trading_days(25))))
    line = _line(section, "20日平均売買代金")
    assert "22,400,000" in line and "円" in line, line
    # 対象期間（直近20営業日の開始日〜終了日）と営業日数を明示
    assert "2026-11-16" in line and "2026-12-11" in line, line
    assert "20営業日" in line, line
    # 定義（終値×出来高）と出典（株式相場表）を明示
    assert "終値" in line and "出来高" in line, line
    assert "株式相場表" in line, line


def test_trading_value_insufficient_below_20_usable_days():
    rows = _trading_days(19) + [
        {"snap_date": date(2026, 12, 14), "close_price": None,
         "volume": 10_000},
        {"snap_date": date(2026, 12, 15), "close_price": 1000,
         "volume": None},
    ]
    section = _section(trading_days=rows)
    line = _assert_missing(section, "20日平均売買代金", "19", "20")
    # 少ない日数で平均した値を20日平均として出さない
    assert "円" not in line or "不足" in line, line
    assert not re.search(r"[\d,]{7,}\s*円", line), line


def test_trading_value_counts_zero_volume_and_ignores_null_rows():
    rows = [{"snap_date": day, "close_price": 1000, "volume": 10_000}
            for day in _weekdays(20)]
    rows[3]["volume"] = 0  # 売買なし日も営業日として数える
    rows.append({"snap_date": date(2026, 12, 7), "close_price": None,
                 "volume": None})
    section = _section(trading_days=rows)
    line = _line(section, "20日平均売買代金")
    # (19日×10,000,000円 + 0円) ÷ 20日 = 9,500,000円
    assert "9,500,000" in line, line
    assert "2026-11-09" in line and "2026-12-04" in line, line
    assert "2026-12-07" not in line, line


# ---------------------------------------------------------------- DOE

def test_doe_series_uses_period_end_equity_and_includes_special():
    section = _section(trading_days=_trading_days())
    line = _line(section, "DOE")
    assert "株主資本配当率" in line, line
    # 定義と特別配当込み・自己株式を含む旨・出典を明示
    assert "期末株主資本" in line, line
    assert "特別配当込み" in line, line
    assert "発行済株式総数" in line and "自己株式を含む" in line, line
    assert "EDINET" in line, line
    # 年次系列（決算期と値の組）。期末株主資本ベースの値と一致する
    for year, value in ((2020, "3.20"), (2021, "2.50"),
                        (2022, "3.00"), (2023, "2.50"),
                        (2024, "2.50"), (2025, "3.20"),
                        (2026, "3.20")):
        assert re.search(rf"{year}-03-31\D{{0,6}}{value}\s*%", line), line
    # 無配の2019年を0%と断定せず、株主資本系列の無い2015年も出さない
    assert "2019-03-31" not in line, line
    assert "2015" not in line, line


def test_doe_excludes_years_without_dividend_or_equity():
    dps = {**DPS, 2024: "absent"}
    annual = _annual(dps_map=dps,
                     absent_by_year={2025: ("shareholders_equity",)})
    section = _section(annual=annual, trading_days=_trading_days())
    line = _line(section, "DOE")
    # 行なしの2024年・株主資本の無い2025年は系列から除き、
    # そろう年度（2026年等）は通常どおり出す
    assert "2024-03-31" not in line, line
    assert "2025-03-31" not in line, line
    assert re.search(r"2026-03-31\D{0,6}3\.20\s*%", line), line
    assert re.search(r"2023-03-31\D{0,6}2\.50\s*%", line), line


def test_doe_no_step_across_stock_split():
    # 2分割が2023年決算の有報から反映される想定。分割前の有報の
    # 窓は年間配当100円・発行済株式総数1,000万株、分割後は
    # 50円・2,000万株で、配当総額は毎年10億円、期末株主資本は
    # 毎年1,000億円で一定。分割調整済みの1株配当に当時の株数を
    # 掛けると分割前だけ半分になるため、各期の値同士で水準を
    # そろえ、DOEは全期間1.00%で段差にならないこと。
    annual = []
    for year in range(2019, 2027):
        dps = 100 if year <= 2022 else 50
        annual.append(_period(
            year, eps=100, equity_m=100_000,
            shares=10_000_000 if year <= 2022 else 20_000_000,
            window_map={y: dps for y in range(year - 4, year + 1)}))
    section = _section(annual=annual, trading_days=_trading_days())
    line = _line(section, "DOE")
    for year in range(2019, 2027):
        assert re.search(rf"{year}-03-31\D{{0,6}}1\.00\s*%", line), line
    assert "0.50%" not in line, line
    # 定義は各期の値同士で水準をそろえる旨を示す
    assert "各期" in line, line


# ------------------------------------------------------- 配当の増減年数

def test_dividend_change_counts_and_latest_cut():
    section = _section(trading_days=_trading_days())
    line = _line(section, "配当の増減年数")
    _assert_count(line, "増配", 3)
    _assert_count(line, "減配", 1)
    _assert_count(line, "横ばい", 5)
    _assert_count(line, "無配", 1)
    # 直近の減配年（2023年3月期）と対象期間・年数を明示
    assert re.search(r"直近の減配[^0-9]{0,12}2023", line), line
    assert "2015-03-31" in line and "2026-03-31" in line, line
    assert re.search(r"12\s*年", line), line
    assert "特別配当込み" in line, line
    assert "EDINET" in line, line


def test_dividend_counts_use_split_adjusted_history_and_no_cut():
    # 株式分割（2分割）前の窓は20円、分割後の窓は調整済み10円。
    # 分割調整済み系列で数えれば全期間横ばいで、減配にはならない。
    annual = [
        _period(2024, eps=70, equity_m=80_000,
                window_map={y: 20 for y in range(2020, 2025)}),
        _period(2025, eps=75, equity_m=100_000,
                window_map={y: 10 for y in range(2021, 2026)}),
        _period(2026, eps=90, equity_m=100_000,
                window_map={y: 10 for y in range(2022, 2027)}),
    ]
    section = _section(annual=annual, trading_days=_trading_days())
    line = _line(section, "配当の増減年数")
    _assert_count(line, "増配", 0)
    _assert_count(line, "減配", 0)
    _assert_count(line, "横ばい", 6)
    _assert_count(line, "無配", 0)
    assert re.search(r"直近の減配[^0-9]{0,12}なし", line), line
    assert "特別配当込み" in line, line


def test_dividend_counts_exclude_absent_year_transitions():
    # 2024年が行なしなら、その前後の比較（2024年・2025年）は
    # 数えず、行なしを無配にも数えない
    dps = {**DPS, 2024: "absent"}
    section = _section(annual=_annual(dps_map=dps),
                       trading_days=_trading_days())
    line = _line(section, "配当の増減年数")
    _assert_count(line, "増配", 2)    # 2017・2022（2025は比較外）
    _assert_count(line, "減配", 1)    # 2023
    _assert_count(line, "横ばい", 4)  # 2016・2018・2021・2026
    _assert_count(line, "無配", 1)    # 2019のみ


# ------------------------------------------------------- EPS増加年度数

def test_eps_increase_years_with_target_and_split_note():
    section = _section(trading_days=_trading_days())
    line = _line(section, "EPS増加年度数")
    assert re.search(r"4\s*年", line), line
    # 対象年数（比較できた7年）と対象期間を明示
    assert re.search(r"(対象|比較)[^0-9]{0,8}7\s*年", line), line
    assert "2019-03-31" in line and "2026-03-31" in line, line
    # 分割調整の有無（行っていないこと）を明示
    assert "分割調整" in line, line
    assert any(w in line for w in
               ("未調整", "調整していない", "調整なし",
                "調整は行っていない")), line
    assert "EDINET" in line, line


def test_eps_increase_excludes_missing_eps_years():
    annual = _annual(absent_by_year={2024: ("basic_eps",)})
    section = _section(annual=annual, trading_days=_trading_days())
    line = _line(section, "EPS増加年度数")
    # 2024年とその翌年の比較を除く：前年超え3年、対象5年
    assert re.search(r"(?<!\d)3\s*年", line), line
    assert re.search(r"(対象|比較)[^0-9]{0,8}5\s*年", line), line


@pytest.mark.parametrize("annual", [
    # 期末が2年飛んだ期間同士は前年比として数えない
    [_period(2024), _period(2026)],
    # 会計基準が変わった年は比較に入れない
    [_period(2025), _period(2026, standard="ifrs")],
    # 連結／単体が変わった年は比較に入れない
    [_period(2025), _period(2026, basis="non_consolidated")],
])
def test_eps_increase_not_counted_across_incomparable_years(annual):
    section = _section(annual=annual, trading_days=_trading_days())
    line = _assert_missing(section, "EPS増加年度数")
    assert not re.search(r"前年超え\D{0,4}1\s*年", line), line


# ------------------------------------------------------------- 不足明示

@pytest.mark.parametrize("annual", [None, []])
def test_missing_annual_marks_series_indicators_missing(annual):
    section = _section(annual=annual, trading_days=_trading_days())
    for label in ("DOE", "配当の増減年数", "EPS増加年度数"):
        _assert_missing(section, label)
    # 財務系列に依存しない指標は計算する
    assert "22,400,000" in _line(section, "20日平均売買代金")
    assert "2.00%" in _line(section, "配当利回り")


def test_without_trading_days_marks_trading_missing_only():
    # 既存の呼び方（trading_days なし）でも落ちず、不足を明示する
    section = _section()
    _assert_missing(section, "20日平均売買代金", "20")
    assert re.search(r"2026-03-31\D{0,6}3\.20\s*%",
                     _line(section, "DOE"))
    _assert_count(_line(section, "配当の増減年数"), "増配", 3)
    assert re.search(r"4\s*年", _line(section, "EPS増加年度数"))


def test_annual_without_dividend_window_marks_doe_and_counts_missing():
    # 旧キャッシュ（配当の窓自体が無い）では対象外と断定せず不足
    section = _section(annual=_annual(window=False),
                       trading_days=_trading_days())
    _assert_missing(section, "DOE")
    _assert_missing(section, "配当の増減年数")
    # EPS増加年度数は窓に依存しないため計算する
    assert re.search(r"4\s*年", _line(section, "EPS増加年度数"))


def test_no_dividend_rows_marks_doe_and_counts_missing():
    # 配当の行がどの窓にも無い銘柄（REIT等）は不足／対象外を明示
    section = _section(annual=_annual(dps_map={}),
                       trading_days=_trading_days())
    _assert_missing(section, "DOE")
    _assert_missing(section, "配当の増減年数")


# ------------------------------------------------- DB からの入力収集

def test_collect_inputs_includes_latest_20_trading_days(db):
    for row in _trading_days(25):
        db.execute(
            "INSERT INTO daily_snapshots"
            "(code, snap_date, close_price, volume)"
            " VALUES (%s, %s, %s, %s)",
            (CODE, row["snap_date"], row["close_price"], row["volume"]))
    # 終値・出来高の欠けた行と他銘柄の行は営業日に数えない
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price, volume)"
        " VALUES (%s, '2026-12-14', NULL, 10000),"
        " (%s, '2026-12-15', 1000, NULL),"
        " ('8888', '2026-12-16', 1000, 10000)",
        (CODE, CODE))
    db.commit()
    inputs = ai_context.collect_indicator_inputs(db, CODE)
    assert "price" in inputs and "dividend" in inputs
    rows = inputs.get("trading_days")
    assert rows is not None, "collect_indicator_inputs が trading_days を返しません"
    assert len(rows) == 20
    # 古い順で、直近20営業日（2026-11-16〜2026-12-11）だけを返す
    assert [str(r["snap_date"])[:10] for r in rows] == [
        day.isoformat() for day in _weekdays(25)[5:]]
    assert float(rows[0]["close_price"]) == 1500
    assert int(rows[0]["volume"]) == 20_000
    assert float(rows[-1]["close_price"]) == 3400
    assert int(rows[-1]["volume"]) == 1_000


def test_collect_inputs_trading_days_empty_when_no_snapshots(db):
    inputs = ai_context.collect_indicator_inputs(db, CODE)
    assert inputs.get("trading_days") == []


# ------------------------------------------------------- 文脈への組み込み

def _jgb_ok():
    return lambda: {"reference_date": date(2026, 12, 10),
                    "yield_percent": 1.234, "source_url": JGB_URL,
                    "fallback": False}


def _edinet_ok(annual=None):
    def fake(code, **kwargs):
        return {"status": "ok", "stock_code": code,
                "text": "銘柄コード 9999 の開示書類の財務系列"
                        "（出典: EDINET、単位: 百万円）",
                "reason": None,
                "series": {"annual": _annual() if annual is None
                           else annual,
                           "interim": None}}
    return fake


def _jquants_no_data(code, **kwargs):
    return {"status": "no_data", "reason": "未蓄積", "forecast": None,
            "text": "業績予想（J-Quants）を取得できませんでした。"
                    "この情報は不足として明示し、"
                    "推測で補わないでください。"}


def _append(*, edinet=None, indicator_inputs=_DEFAULT):
    if indicator_inputs is _DEFAULT:
        indicator_inputs = {"price": PRICE, "dividend": DIVIDEND,
                            "trading_days": _trading_days(25)}
    return ai_context.append_context_values(
        BASE_CONTEXT, CODE, jgb_fetcher=_jgb_ok(),
        edinet_fetcher=edinet or _edinet_ok(),
        jquants_fetcher=_jquants_no_data,
        indicator_inputs=indicator_inputs)


def test_append_adds_new_indicators():
    ctx = _append()
    assert ctx.startswith(BASE_CONTEXT)
    assert "22,400,000" in _line(ctx, "20日平均売買代金")
    assert re.search(r"2026-03-31\D{0,6}3\.20\s*%",
                     _line(ctx, "DOE"))
    _assert_count(_line(ctx, "配当の増減年数"), "減配", 1)
    assert re.search(r"4\s*年", _line(ctx, "EPS増加年度数"))


def test_append_edinet_missing_still_computes_trading_value():
    def pending(code, **kwargs):
        return {"status": "pending", "stock_code": code,
                "text": "開示書類の財務系列は準備中です。"
                        "この情報は不足として明示し、"
                        "推測で補わないでください。",
                "reason": "準備中", "series": None}
    ctx = _append(edinet=pending)
    # 売買代金はDBの事実から計算し、系列依存の指標は不足と明示
    assert "22,400,000" in _line(ctx, "20日平均売買代金")
    for label in ("DOE", "配当の増減年数", "EPS増加年度数"):
        _assert_missing(ctx, label)


def test_append_without_trading_days_key_marks_trading_missing():
    # trading_days の無い既存の indicator_inputs でも落ちない
    ctx = _append(indicator_inputs={"price": PRICE,
                                    "dividend": DIVIDEND})
    _assert_missing(ctx, "20日平均売買代金", "20")
    assert re.search(r"2026-03-31\D{0,6}3\.20\s*%",
                     _line(ctx, "DOE"))


# ------------------------------------------------- 相談作成時の文脈

def test_consultation_creation_stores_context_with_new_indicators(
        client, db, monkeypatch):
    monkeypatch.setattr(ai_context, "fetch_latest_jgb_10y_yield",
                        _jgb_ok(), raising=False)
    monkeypatch.setattr(ai_context, "fetch_financial_series",
                        _edinet_ok(), raising=False)
    monkeypatch.setattr(ai_context, "fetch_latest_forecast",
                        _jquants_no_data, raising=False)
    import app.routes.ai_consultations as routes
    monkeypatch.setattr(routes, "run_consultation", lambda cid: None)

    seed_stock_holding(db, code=CODE, price=1000, dividend=40)
    seed_settings(db)
    # 20営業日分の日次データ（平均売買代金26,900,000円）
    for row in _trading_days(20):
        db.execute(
            "INSERT INTO daily_snapshots"
            "(code, snap_date, close_price, volume)"
            " VALUES (%s, %s, %s, %s)",
            (CODE, row["snap_date"], row["close_price"], row["volume"]))
    conn = db.execute(
        "INSERT INTO ai_connections(name, endpoint, model)"
        " VALUES ('テスト接続', 'https://ai.example.test/v1', 'm1')"
        " RETURNING id").fetchone()
    skill = db.execute(
        "INSERT INTO ai_skills(markdown) VALUES (%s) RETURNING id",
        ("---\nname: s\ndescription: d\n---\n\nスキル本文\n",)).fetchone()
    db.commit()

    r = client.post("/api/v1/ai-consultations", json={
        "code": CODE, "skill_id": skill["id"],
        "connection_id": conn["id"], "request": ""})
    assert r.status_code in (200, 201), r.text
    ctx = r.json()["context"]
    assert "26,900,000" in _line(ctx, "20日平均売買代金"), ctx
    assert re.search(r"2026-03-31\D{0,6}3\.20\s*%",
                     _line(ctx, "DOE")), ctx
    _assert_count(_line(ctx, "配当の増減年数"), "増配", 3)
    assert re.search(r"4\s*年", _line(ctx, "EPS増加年度数")), ctx
