"""Issue #472 続き: 決まった指標はプログラムで計算して文脈に渡す。

仕様（Issue #472 コメント「決まった指標はプログラムで計算して文脈に
渡す（2026-12-15、会話で決定）」）:

- 今の文脈のデータから作れる指標をプログラムで計算し、文脈の数値
  として渡す。対象は PER、PBR、配当利回り、ROE、自己資本比率、
  売上・利益の成長率、時価総額など、既存データで決定的に作れる
  もの。
- 計算の入力（株価の時点、EPS の期、配当の出所など）と式を明示し、
  出典・時点付きで渡す。入力が欠ける指標は不足として明示し、
  推測で補わない。
- 自己株式を含む発行済株式総数を使う指標は、その旨を明示する。
- 文脈の数値を使う指示は既存のまま。calculate ツールは残す。

既存データで決定的に作れる範囲（本ファイルで確定する指標）:

  現在値（daily_snapshots の最新終値）・
  最新開示の配当予想・EDINET 財務系列の直近年度（と前年度）から、
  PER（実績）／PBR／配当利回り／ROE（期末株主資本ベース）／
  自己資本比率／営業利益率／売上高・営業利益・純利益の前年比
  成長率／時価総額 を計算する。

Issue #584 で、PBR・自己資本比率・時価総額・ROE は EDINET 財務
系列からの再計算ではなく、日次スナップショット保存値
（current_indicators、J-Quants財務サマリーから反映・無料枠12週間
遅延）をそのまま使う形に変わった。保存値が無い項目は不足として
明示し、EDINET再計算へフォールバックしない（詳細な検証は
tests/test_indicator_unify_584.py）。本ファイルの保存値フィクスチャは
従来の再計算値と同値に置き、数値の検証自体は落とさない。

作れないものは不足明示にする:

  予想PER（予想EPSが文脈に無い場合。予想がある場合の計算は #489）。入力が欠けた指標・
  EPS が0以下で倍率に意味が無い PER・前年度が0以下や前年度でない
  （期間が約1年でない、連結／単体や会計基準が変わった）成長率は、
  値を捏造せず不足／算出不可として理由付きで明示する。中間期は
  年度指標の入力に使わない（直近年度を使う）。

本ファイルが固定する命名・配置の契約（実装担当への引き渡し）:

- 純粋な計算と文面組み立ては新モジュール
  ``app.core.ai_context_indicators.build_indicator_section
  (price, dividend, annual)`` が担い、「## 計算済み指標」から始まる
  文字列を返す。price は ``{"value": 円, "as_of": date/datetime,
  "source": 出所の文言}`` か None、dividend は
  ``{"value": 円, "source": 出所の文言}`` か None、annual は
  ``get_cached_series`` の annual と同じ形の期間 dict の列
  （古い順、values は円・EPS は円／株・発行済株式総数は株）か
  None／空列。各指標は1行で、値・式（入力の数値）・出典・時点を
  含む。入力が欠ける指標も行を落とさず不足として明示する。
- ``app.core.ai_context.collect_indicator_inputs(conn, code)`` が
  DB の事実から ``{"price": ..., "dividend": ...}`` を返す。
  現在値は build_context と同じく daily_snapshots の最新終値で、
  時点（snap_date の15:30 JST）と出所を付ける。1株配当は
  最新開示の配当予想で、出所に明示する。無いものは None。
- EDINET の構造化データは、テキストを解析し直さずに渡す。
  ``fetch_financial_series`` の返却 dict に ``"series"`` を足し、
  取得できた場合（ok／stale）は ``{"annual": [...],
  "interim": ...}``、取れなかった場合は None とする。既存の
  status／text／reason は変えない。
- ``append_context_values`` は ``indicator_inputs=None`` を受け取り、
  国債利回り・財務系列に加えて計算済み指標の節を文脈へ足す。
  EDINET が取れなくても、現在値と配当だけで作れる指標
  （配当利回り）は計算し、残りは不足として明示する。
  indicator_inputs が None の既存の呼び方でも落ちず、現在値・
  配当に依存する指標は不足として明示する。
- 相談作成ルートは、DB 接続のある間に collect_indicator_inputs で
  入力を集め、append_context_values へ渡して、指標入りの文脈を
  控えとして保存する。

実ネットワーク・実時刻には依存しない。フィクスチャの数値は架空。

Red の確認（想定）: 現行コードには ai_context_indicators も
collect_indicator_inputs も無く、fetch_financial_series は series を
返さず、文脈に計算済み指標の節が無いため、回帰ガード
（calculate ツール存続・文脈の数値を使う指示）を除いて失敗する
想定。セットアップ由来のエラーでは失敗しないこと。
"""

import importlib
from datetime import date, datetime, timezone

import pytest

from app.core import ai_context, ai_edinet_financials
from app.core.ai_prompt import build_messages
from app.core.ai_tool_definitions import TOOL_DEFINITIONS
from conftest import seed_dividend, seed_settings, seed_stock_holding

CODE = "9999"
BASE_CONTEXT = "## 基本情報\n銘柄名: テスト銘柄"
JGB_URL = "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv"

PRICE = {"value": 2000, "as_of": date(2026, 12, 11),
         "source": "現在値（夜間取得）"}
DIVIDEND = {"value": 50,
            "source": "日次スナップショット（J-Quantsの年間配当予想・会社予想）"}
# 日次スナップショット保存値（#584）。従来の EDINET 再計算値
# （PBR 1.60倍・自己資本比率 40.00%・ROE 8.00%・時価総額
# 160,000百万円）と同値に置く。
SAVED = {
    "pbr": 1.6, "pbr_disc_date": date(2026, 2, 10),
    "equity_ratio": 40.0, "equity_ratio_disc_date": date(2026, 2, 11),
    "market_cap_m": 160_000,
    "market_cap_disc_date": date(2026, 2, 12),
    "roe": 8.0, "roe_disc_date": date(2026, 2, 13),
}


def _period(end_year, *, basis="consolidated", standard="japanese",
            absent=(), **values):
    base = {
        "net_sales": 100_000_000_000,
        "operating_income": 10_000_000_000,
        "profit_attributable_to_owners": 6_400_000_000,
        "shareholders_equity": 90_000_000_000,
        "total_assets": 240_000_000_000,
        "basic_eps": 80,
        "diluted_eps": 76,
        "issued_shares": 80_000_000,
    }
    base.update(values)
    return {
        "period_start": date(end_year - 1, 4, 1),
        "period_end": date(end_year, 3, 31),
        "basis": basis,
        "accounting_standard": standard,
        "values": base,
        "absent_items": list(absent),
        "source": {"doc_id": "S100TEST",
                   "doc_description": "有価証券報告書",
                   "submit_datetime": datetime(
                       end_year, 6, 25, tzinfo=timezone.utc)},
    }


def _annual():
    """前年度（2025年3月期）と直近年度（2026年3月期）の架空系列。"""
    prior = _period(2025)
    latest = _period(
        2026,
        net_sales=120_000_000_000,
        operating_income=12_000_000_000,
        profit_attributable_to_owners=8_000_000_000,
        shareholders_equity=100_000_000_000,
        total_assets=250_000_000_000,
        basic_eps=100,
        diluted_eps=95,
    )
    return [prior, latest]


_ANNUAL_DEFAULT = object()


def _require_section(price=PRICE, dividend=DIVIDEND,
                     annual=_ANNUAL_DEFAULT, saved=SAVED):
    try:
        module = importlib.import_module("app.core.ai_context_indicators")
    except ModuleNotFoundError:
        pytest.fail(
            "app.core.ai_context_indicators がありません"
            "（計算済み指標の組み立て）")
    func = getattr(module, "build_indicator_section", None)
    assert callable(func), "build_indicator_section がありません"
    annual = _annual() if annual is _ANNUAL_DEFAULT else annual
    try:
        return func(price, dividend, annual, saved_indicators=saved)
    except TypeError as error:
        # #584 実装前は saved_indicators 未対応。従来呼び方へ落とし、
        # 仕様変更に触れる検証だけが赤になるようにする。
        if "unexpected keyword" in str(error) \
                and "saved_indicators" in str(error):
            return func(price, dividend, annual)
        raise


def _line(section, label):
    # 文脈全体を渡された場合は計算済み指標の節の中だけを見る
    # （既存の配当・優待の節にも配当利回りの行があるため）。
    marker = "## 計算済み指標"
    if marker in section:
        section = section.split(marker, 1)[1]
    for line in section.splitlines():
        if label in line:
            return line
    raise AssertionError(f"「{label}」の行がありません:\n{section}")


def _assert_missing(section, label, *reason_words):
    line = _line(section, label)
    assert any(w in line for w in ("不足", "算出不可")), line
    for word in reason_words:
        assert word in line, line
    return line


# ------------------------------------------------------- 指標の計算

def test_section_lists_indicators_with_formula_source_and_date():
    section = _require_section()
    assert section.startswith("## 計算済み指標"), section
    # プログラム計算であることと、不足を推測で補わない旨
    assert "推測" in section, section

    # PER（実績）= 現在値2,000円 ÷ 直近年度EPS100円 = 20.00倍
    per = _line(section, "PER（実績）")
    assert "20.00" in per and "倍" in per, per
    assert "2,000" in per and "100" in per, per
    assert "2026-12-11" in per, per          # 株価の時点
    assert "2026-03-31" in per, per          # EPS の期
    assert "EDINET" in per, per

    # PBR は保存値1.60倍をそのまま使う（#584）。開示日と出典
    # （J-Quants財務サマリーから反映・12週間遅延）を明示する
    pbr = _line(section, "PBR")
    assert "1.60" in pbr and "倍" in pbr, pbr
    assert "保存値" in pbr and "J-Quants財務サマリー" in pbr, pbr
    assert "12週間遅延" in pbr and "2026-02-10" in pbr, pbr

    # 配当利回り = 1株配当50円 ÷ 現在値2,000円 = 2.50%
    yld = _line(section, "配当利回り")
    assert "2.50%" in yld, yld
    assert "50" in yld and "2,000" in yld, yld
    assert "日次スナップショット" in yld, yld           # 配当の出所
    assert "2026-12-11" in yld, yld

    # ROE・自己資本比率も保存値をそのまま使う（#584）
    roe = _line(section, "ROE")
    assert "8.00%" in roe, roe
    assert "保存値" in roe and "2026-02-13" in roe, roe

    ratio = _line(section, "自己資本比率")
    assert "40.00%" in ratio, ratio
    assert "保存値" in ratio and "2026-02-11" in ratio, ratio

    # 営業利益率 = 営業利益12,000 ÷ 売上高120,000 = 10.00%
    margin = _line(section, "営業利益率")
    assert "10.00%" in margin, margin
    assert "12,000" in margin and "120,000" in margin, margin

    # 成長率（前年比）: 売上+20%、営業利益+20%、純利益+25%
    sales = _line(section, "売上高成長率")
    assert "20.00%" in sales, sales
    assert "120,000" in sales and "100,000" in sales, sales
    assert "2026-03-31" in sales and "2025-03-31" in sales, sales
    assert "20.00%" in _line(section, "営業利益成長率")
    profit = _line(section, "純利益成長率")
    assert "25.00%" in profit, profit
    assert "8,000" in profit and "6,400" in profit, profit

    # 時価総額は保存値160,000百万円（自己株式を除く、ADR 022）
    cap = _line(section, "時価総額")
    assert "160,000" in cap and "百万円" in cap, cap
    assert "自己株式を除く" in cap, cap
    assert "自己株式を含む" not in cap, cap
    assert "保存値" in cap and "2026-02-12" in cap, cap


def test_forecast_per_is_missing_without_forecast_eps():
    # 予想EPSは文脈に無いので、予想PERは作らず不足として明示する
    section = _require_section()
    _assert_missing(section, "予想PER", "予想EPS")


def test_missing_price_marks_price_indicators_missing_only():
    section = _require_section(price=None)
    for label in ("PER（実績）", "配当利回り"):
        _assert_missing(section, label, "現在値")
    # 保存値の指標は現在値に依存せずそのまま出す（#584）
    assert "1.60" in _line(section, "PBR")
    assert "160,000" in _line(section, "時価総額")
    assert "8.00%" in _line(section, "ROE")
    assert "40.00%" in _line(section, "自己資本比率")
    assert "20.00%" in _line(section, "売上高成長率")


def test_missing_dividend_marks_yield_missing_only():
    section = _require_section(dividend=None)
    _assert_missing(section, "配当利回り", "配当")
    assert "20.00" in _line(section, "PER（実績）")


@pytest.mark.parametrize("annual", [None, []])
def test_missing_financial_series_marks_edinet_indicators_missing(annual):
    section = _require_section(annual=annual)
    for label in ("PER（実績）", "売上高成長率"):
        _assert_missing(section, label)
    # 保存値の指標は財務系列に依存せずそのまま出す（#584）
    assert "1.60" in _line(section, "PBR")
    assert "8.00%" in _line(section, "ROE")
    assert "40.00%" in _line(section, "自己資本比率")
    assert "160,000" in _line(section, "時価総額")
    # 現在値と配当だけで作れる配当利回りは計算する
    assert "2.50%" in _line(section, "配当利回り")


@pytest.mark.parametrize("absent,eps", [
    (("basic_eps",), 100),   # 行なし
    ((), None),              # 値が「－」
])
def test_missing_eps_marks_per_missing(absent, eps):
    annual = _annual()
    annual[-1] = _period(2026, absent=absent, basic_eps=eps,
                         net_sales=120_000_000_000)
    section = _require_section(annual=annual)
    line = _assert_missing(section, "PER（実績）", "EPS")
    assert "20.00" not in line, line


@pytest.mark.parametrize("eps", [0, -50])
def test_non_positive_eps_marks_per_not_calculable(eps):
    annual = _annual()
    annual[-1]["values"]["basic_eps"] = eps
    section = _require_section(annual=annual)
    line = _assert_missing(section, "PER（実績）", "EPS")
    # 負の倍率や無限大を値として出さない
    assert "-40" not in line and "inf" not in line.lower(), line


def test_missing_issued_shares_does_not_affect_saved_indicators():
    annual = _annual()
    annual[-1] = _period(2026, absent=("issued_shares",),
                         shareholders_equity=100_000_000_000,
                         total_assets=250_000_000_000,
                         profit_attributable_to_owners=8_000_000_000)
    section = _require_section(annual=annual)
    # PBR・時価総額は保存値のため発行済株式総数に依存しない（#584）
    assert "1.60" in _line(section, "PBR")
    assert "160,000" in _line(section, "時価総額")
    assert "8.00%" in _line(section, "ROE")


def test_missing_equity_does_not_affect_saved_indicators():
    annual = _annual()
    annual[-1] = _period(2026, absent=("shareholders_equity",),
                         total_assets=250_000_000_000,
                         profit_attributable_to_owners=8_000_000_000)
    section = _require_section(annual=annual)
    # 保存値の指標は株主資本に依存しない（#584）
    assert "1.60" in _line(section, "PBR")
    assert "8.00%" in _line(section, "ROE")
    assert "40.00%" in _line(section, "自己資本比率")
    assert "160,000" in _line(section, "時価総額")


def test_single_year_marks_growth_missing_only():
    section = _require_section(annual=_annual()[-1:])
    for label in ("売上高成長率", "営業利益成長率", "純利益成長率"):
        _assert_missing(section, label, "前年度")
    assert "20.00" in _line(section, "PER（実績）")
    assert "8.00%" in _line(section, "ROE")


def test_non_positive_prior_profit_marks_growth_not_calculable():
    annual = _annual()
    annual[0]["values"]["profit_attributable_to_owners"] = -1_000_000_000
    section = _require_section(annual=annual)
    _assert_missing(section, "純利益成長率")
    # 売上・営業利益の成長率は通常どおり計算する
    assert "20.00%" in _line(section, "売上高成長率")


def test_gap_year_marks_growth_missing():
    # 直近年度の1つ前が2年前なら前年比とは言えない
    annual = [_period(2024), _annual()[-1]]
    section = _require_section(annual=annual)
    for label in ("売上高成長率", "営業利益成長率", "純利益成長率"):
        _assert_missing(section, label)
    assert "20.00" in _line(section, "PER（実績）")


@pytest.mark.parametrize("prior_kwargs", [
    {"basis": "non_consolidated"},
    {"standard": "ifrs"},
])
def test_basis_or_standard_change_marks_growth_missing(prior_kwargs):
    # 連結／単体や会計基準が変わった期間同士の成長率は出さない
    annual = [_period(2025, **prior_kwargs), _annual()[-1]]
    section = _require_section(annual=annual)
    for label in ("売上高成長率", "営業利益成長率", "純利益成長率"):
        _assert_missing(section, label)


def test_different_period_length_marks_growth_missing():
    # 決算期変更で直近年度が9か月（前年度は12か月）なら、
    # 期末の隔たりが約1年でも前年比とは言えない
    annual = _annual()
    annual[-1]["period_start"] = date(2025, 7, 1)
    section = _require_section(annual=annual)
    for label in ("売上高成長率", "営業利益成長率", "純利益成長率"):
        line = _assert_missing(section, label, "期間の長さ")
        assert "%" not in line, line
    # 成長率以外の指標は通常どおり計算する
    assert "20.00" in _line(section, "PER（実績）")


def test_unknown_period_length_marks_growth_missing():
    # 期間の開始が取れず長さを確認できない場合も前年比は出さない
    annual = _annual()
    annual[-1]["period_start"] = None
    section = _require_section(annual=annual)
    for label in ("売上高成長率", "営業利益成長率", "純利益成長率"):
        _assert_missing(section, label, "期間の長さ")


# ------------------------------------------- DB からの入力収集

def _require_collect():
    func = getattr(ai_context, "collect_indicator_inputs", None)
    assert callable(func), (
        "app.core.ai_context.collect_indicator_inputs がありません")
    return func


def test_collect_inputs_uses_latest_close_and_dividend(db):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES (%s, '2026-12-10', 1900)", (CODE,))
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES (%s, '2026-12-11', 2000)", (CODE,))
    seed_dividend(db, CODE, 50)
    db.commit()
    inputs = _require_collect()(db, CODE)
    assert float(inputs["price"]["value"]) == 2000
    assert "2026-12-11" in str(inputs["price"]["as_of"])
    assert "15:30" in str(inputs["price"]["as_of"])
    assert "現在値" in inputs["price"]["source"]
    # 最新開示の配当予想を使い、出所（会社予想・開示日未記録）を明示する
    assert float(inputs["dividend"]["value"]) == 50
    assert "日次スナップショット" in inputs["dividend"]["source"]
    assert "会社予想" in inputs["dividend"]["source"]
    # 保存指標も同じ経路で集める（#584）。この銘柄は指標の保存値が
    # 無いため、行はあっても各項目は None になる
    assert inputs["saved_indicators"]["pbr"] is None
    assert inputs["saved_indicators"]["roe"] is None


def test_collect_inputs_single_snapshot_close_and_dividend(db):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES (%s, '2026-12-10', 1900)", (CODE,))
    seed_dividend(db, CODE, 45)
    db.commit()
    inputs = _require_collect()(db, CODE)
    assert float(inputs["price"]["value"]) == 1900
    assert "2026-12-10" in str(inputs["price"]["as_of"])
    assert "15:30" in str(inputs["price"]["as_of"])
    assert "終値" in inputs["price"]["source"]
    assert float(inputs["dividend"]["value"]) == 45
    assert "日次スナップショット" in inputs["dividend"]["source"]


def test_collect_inputs_missing_price_and_dividend_are_none(db):
    inputs = _require_collect()(db, CODE)
    assert inputs["price"] is None
    assert inputs["dividend"] is None
    assert inputs["saved_indicators"] is None


# --------------------------------- EDINET 構造化データの受け渡し

class _FakeConn:
    def rollback(self):
        pass

    def commit(self):
        pass

    def close(self):
        pass


def _cached(status, annual):
    return {"status": status, "reason": None, "stock_code": CODE,
            "annual": annual, "interim": None, "job": None}


def test_fetch_financial_series_returns_structured_series(monkeypatch):
    annual = _annual()
    monkeypatch.setattr(
        ai_edinet_financials, "get_cached_series",
        lambda conn, code: _cached("ok", annual))
    result = ai_edinet_financials.fetch_financial_series(
        CODE, db=lambda: _FakeConn())
    assert result["status"] == "ok"
    assert result.get("series") is not None, (
        "fetch_financial_series が構造化データ series を返しません")
    assert result["series"]["annual"] == annual
    assert "interim" in result["series"]
    # 既存のテキストは従来どおり
    assert "財務系列" in result["text"]


def test_fetch_financial_series_stale_keeps_series(monkeypatch):
    annual = _annual()
    monkeypatch.setattr(
        ai_edinet_financials, "get_cached_series",
        lambda conn, code: _cached("stale", annual))
    monkeypatch.setattr(
        ai_edinet_financials, "request_extraction",
        lambda conn, code: None)
    result = ai_edinet_financials.fetch_financial_series(
        CODE, db=lambda: _FakeConn(), timeout_seconds=0,
        sleep=lambda seconds: None, monotonic=lambda: 0.0)
    assert result["status"] == "stale"
    assert result.get("series") is not None
    assert result["series"]["annual"] == annual


def test_fetch_financial_series_unavailable_has_no_series(monkeypatch):
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    result = ai_edinet_financials.fetch_financial_series(CODE)
    assert result["status"] == "unavailable"
    assert result.get("series") is None


# --------------------------------------- 文脈への組み込み

def _jgb_ok():
    return lambda: {"reference_date": date(2026, 12, 10),
                    "yield_percent": 1.234, "source_url": JGB_URL,
                    "fallback": False}


def _edinet_with_series(annual=None, interim=None, status="ok"):
    def fake(code, **kwargs):
        return {"status": status, "stock_code": code,
                "text": "銘柄コード 9999 の開示書類の財務系列"
                        "（出典: EDINET、単位: 百万円）",
                "reason": None,
                "series": {"annual": _annual() if annual is None
                           else annual,
                           "interim": interim}}
    return fake


def _append(**kwargs):
    kwargs.setdefault("jgb_fetcher", _jgb_ok())
    kwargs.setdefault("edinet_fetcher", _edinet_with_series())
    kwargs.setdefault(
        "indicator_inputs", {"price": PRICE, "dividend": DIVIDEND,
                             "saved_indicators": SAVED})
    return ai_context.append_context_values(BASE_CONTEXT, CODE, **kwargs)


def test_append_adds_indicator_section():
    ctx = _append()
    assert ctx.startswith(BASE_CONTEXT)
    assert "## 計算済み指標" in ctx, ctx
    assert "20.00" in _line(ctx, "PER（実績）")
    assert "2.50%" in _line(ctx, "配当利回り")
    # 既存の国債利回り・財務系列も従来どおり入る
    assert "日本国債10年利回り" in ctx and "1.234" in ctx
    assert "開示書類の財務系列" in ctx


def test_append_uses_annual_not_interim_for_indicators():
    interim = _period(2027, basic_eps=1,
                      net_sales=1_000_000_000)
    ctx = _append(edinet_fetcher=_edinet_with_series(interim=interim))
    # 中間期の EPS 1円ではなく直近年度の EPS 100円で計算する
    assert "20.00" in _line(ctx, "PER（実績）")


def test_append_edinet_missing_still_computes_yield():
    def pending(code, **kwargs):
        return {"status": "pending", "stock_code": code,
                "text": "開示書類の財務系列は準備中です。"
                        "この情報は不足として明示し、"
                        "推測で補わないでください。",
                "reason": "準備中", "series": None}
    ctx = _append(edinet_fetcher=pending)
    assert "## 計算済み指標" in ctx, ctx
    assert "2.50%" in _line(ctx, "配当利回り")
    _assert_missing(ctx, "PER（実績）")
    # ROE は保存値のため EDINET が取れなくても出す（#584）
    assert "8.00%" in _line(ctx, "ROE")


def test_append_edinet_exception_marks_indicators_missing():
    def boom(code, **kwargs):
        raise RuntimeError("想定外の失敗")
    ctx = _append(edinet_fetcher=boom)
    assert "## 計算済み指標" in ctx, ctx
    assert "2.50%" in _line(ctx, "配当利回り")
    _assert_missing(ctx, "PER（実績）")


def test_append_without_indicator_inputs_marks_price_indicators_missing():
    # 既存の呼び方（indicator_inputs なし）でも落ちず、不足を明示する
    ctx = ai_context.append_context_values(
        BASE_CONTEXT, CODE, jgb_fetcher=_jgb_ok(),
        edinet_fetcher=_edinet_with_series())
    assert "## 計算済み指標" in ctx, ctx
    _assert_missing(ctx, "PER（実績）", "現在値")
    _assert_missing(ctx, "配当利回り")
    # 保存指標の入力が無ければ EDINET から再計算せず不足（#584）
    _assert_missing(ctx, "ROE", "保存値")


# ------------------------------------------------- 相談作成時の文脈

def _seed_consultation_prereqs(client, db):
    # 現在値1,000円・1株配当40円（架空値）
    seed_stock_holding(db, code=CODE, price=1000, dividend=40)
    seed_settings(db)
    conn = db.execute(
        "INSERT INTO ai_connections(name, endpoint, model)"
        " VALUES ('テスト接続', 'https://ai.example.test/v1', 'm1')"
        " RETURNING id").fetchone()
    skill = db.execute(
        "INSERT INTO ai_skills(markdown) VALUES (%s) RETURNING id",
        ("---\nname: s\ndescription: d\n---\n\nスキル本文\n",)).fetchone()
    db.commit()
    return skill["id"], conn["id"]


def _patch_fetchers(monkeypatch, edinet):
    monkeypatch.setattr(
        ai_context, "fetch_latest_jgb_10y_yield", _jgb_ok(),
        raising=False)
    monkeypatch.setattr(
        ai_context, "fetch_financial_series", edinet, raising=False)
    import app.routes.ai_consultations as routes
    monkeypatch.setattr(routes, "run_consultation", lambda cid: None)


def test_consultation_creation_stores_context_with_indicators(
        client, db, monkeypatch):
    _patch_fetchers(monkeypatch, _edinet_with_series())
    skill_id, connection_id = _seed_consultation_prereqs(client, db)
    r = client.post("/api/v1/ai-consultations", json={
        "code": CODE, "skill_id": skill_id,
        "connection_id": connection_id, "request": ""})
    assert r.status_code in (200, 201), r.text
    ctx = r.json()["context"]
    assert "## 計算済み指標" in ctx, ctx
    # DB の現在値1,000円 ÷ EPS100円 = PER 10.00倍、
    # 配当40円 ÷ 1,000円 = 利回り4.00%
    assert "10.00" in _line(ctx, "PER（実績）")
    assert "4.00%" in _line(ctx, "配当利回り")
    assert "日次スナップショット" in _line(ctx, "配当利回り")


def test_consultation_creation_survives_edinet_failure_with_indicators(
        client, db, monkeypatch):
    def boom(code, **kwargs):
        raise RuntimeError("失敗")
    _patch_fetchers(monkeypatch, boom)
    skill_id, connection_id = _seed_consultation_prereqs(client, db)
    r = client.post("/api/v1/ai-consultations", json={
        "code": CODE, "skill_id": skill_id,
        "connection_id": connection_id, "request": ""})
    assert r.status_code in (200, 201), r.text
    ctx = r.json()["context"]
    assert "## 計算済み指標" in ctx, ctx
    # EDINET が取れなくても配当利回りは DB の事実から計算する
    assert "4.00%" in _line(ctx, "配当利回り")
    _assert_missing(ctx, "PER（実績）")


# ------------------------------------------------- 回帰ガード

def test_calculate_tool_and_context_instruction_remain():
    names = {t["function"]["name"] for t in TOOL_DEFINITIONS}
    assert "calculate" in names
    system = build_messages("スキル", "文脈", "要望")[0]["content"]
    assert "文脈" in system
    assert any(w in system for w in
               ("探し直さない", "調べ直さない", "再取得しない")), system
