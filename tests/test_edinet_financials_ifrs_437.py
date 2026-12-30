"""Issue #437: EDINET財務系列ツールのIFRS対応。

仕様の正は Issue #437 本文、着手前検証コメント
（issuecomment-7616113406）、中間期見出しの追加仕様と検証補足
（issuecomment-7616036653 / 7616127304）、確定判断コメント
（issuecomment-7617133557）。要点:

1. 会計基準の判定は書類CSV内のDEI行
   ``jpdei_cor:AccountingStandardsDEI``（FilingDateInstant、値
   ``IFRS`` / ``Japan GAAP`` / ``US GAAP``）を正とする。IFRS有報に
   同居する単体（日本基準、``_NonConsolidatedMember``）の行を
   拾わない。DEIが無い・未知の値のときだけタグ体系
   （連結 jpigp_cor / jppfs_cor）へフォールバックする。
2. IFRS項目は検証で確認した jpigp_cor 標準タグから取る。候補が
   複数ある項目は検証コメントの優先順で選び、候補同士の値の
   食い違いは重複エラーにしない（同一候補内の食い違う重複は
   従来どおり失敗）。売上高の会社拡張タグは、標準タグが無い場合に
   限り、ローカル名（接頭辞を除いた部分）が
   ``TotalNetRevenuesIFRS`` / ``OperatingRevenuesIFRS`` の行を拾う。
3. 新しい項目キーは次の5つ（既存19項目と合わせて全24キー。
   values / absent_items は常に全キーを対象にする）:
   ``capex_combined``（設備投資（有形・無形合算））、
   ``interest_bearing_liabilities_current``（有利子負債（流動））、
   ``interest_bearing_liabilities_noncurrent``（有利子負債（非流動））、
   ``lease_liabilities_current``（リース負債（流動））、
   ``lease_liabilities_noncurrent``（リース負債（非流動））。
   リース負債は有利子負債の集約行へ足し込まず別行にする。
   営業利益を表示していない企業では行なし（absent）で、EBIT等で
   代替しない。現金及び預金・日本基準の有利子負債5区分はIFRS
   期間では行なし。
4. 系列は期間ごとに ``accounting_standard``
   （``japanese`` / ``ifrs`` / ``us_gaap`` / ``unknown``）を持つ。
   解析用DBの ``edinet_financial_series`` に同名の列（NULL許容）を
   足し、旧スキーマのテーブルにも冪等に列を足す。最新期間がIFRSの
   企業では、IFRS期間だけを表示し、移行前（日本基準・米国基準）の
   期間は欠損として期間自体を出さない。ただしIFRS書類の前期列
   （IFRSで組み替えられた前期）はIFRS期間として出す。米国基準等で
   連結が取れない書類しか無い場合は status ``unsupported`` で
   基準名付きの理由を返す（単体で補わない）。
5. 既存キャッシュの無効化: status ``ifrs`` で確定した旧キャッシュ、
   単体で確定した旧 ``ok`` キャッシュ、中間期の期間が通期範囲で
   保存された旧キャッシュは、対象書類IDが一致していても確定状態
   として返さず stale（再抽出が必要）にする。旧行は
   ``accounting_standard`` がNULLであることで判別できる形にし、
   新しく抽出した単体（日本基準）キャッシュは従来どおり ok の
   ままにする。
6. 表示（format_financial_series）: 列見出しに期間ごとの会計基準を
   明示する（例「2026-03-31（2025-04-01〜2026-03-31、連結・IFRS）」、
   日本基準は「連結・日本基準」等）。IFRS期間では株主資本行の
   ラベルを「親会社所有者帰属持分」に切り替え、「IFRS期間のみ
   表示し、移行前は欠損」趣旨の注記を1行添える。日本基準期間の
   行立て（株主資本・現金及び預金・有利子負債5区分）は変えず、
   IFRS期間では集約行・リース行・合算行を出し、日本基準の
   5区分行と現金及び預金行は出さない。
7. 中間期見出し期間: 期間の正はインデックスの対象期間（通期範囲）
   ではなく書類CSVのDEI行（CurrentFiscalYearStartDateDEI /
   CurrentPeriodEndDateDEI、前期分は PreviousFiscalYearStartDateDEI /
   ComparativePeriodEndDateDEI）。parse_financial_csv の結果に
   ``period_start`` / ``period_end`` / ``prior_period_start`` /
   ``prior_period_end``（date、DEIが無ければ None）を含め、期間
   組み立てはDEIの期間を正とする。書類の選定は従来どおり
   インデックスの期間で行う。日本基準の半期報告書でも同じ。
8. 文面: ツール説明・ガイダンス・docs の「IFRS未対応」「日本基準
   のみ」の記述を実態（日本基準・IFRS対応）に合わせる。スキル文面
   （DB上の id=1、id=17）の更新はリポジトリ外のため本テストでは
   固定しない。

日本基準企業の既存の振る舞いは変えない（回帰ガードを含む）。
実時刻・実ネットワークには依存しない。フィクスチャは検証で確認した
実物の形（タグ名・DEI行・コンテキスト）に沿って合成する。

既存テスト（test_edinet_financials_432.py）への影響: IFRS未対応を
前提にしたテストと、項目キー追加に伴う値dictの形は本Issueの仕様に
合わせて更新済み。ITEM_ELEMENTS の内部の形（候補タプル化等）は
固定しないため、対応表そのものの等値テストは外し、抽出の振る舞い
で固定する。
"""
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.edinet_financial_csv import parse_financial_csv
from test_edinet_financials_432 import (
    CURRENT_VALUES,
    EXPECTED_ELEMENTS,
    PRIOR_VALUES,
    _FakeClock,
    _FakeDocumentHttp,
    _FakeResponse,
    _analysis_test_db_url,
    _annual_rows,
    _assert_no_key_leak,
    _csv_row,
    _ensure_analysis_test_db,
    _events,
    _fetch,
    _financial_csv_bytes,
    _interim_rows,
    _process,
    _request_and_process,
    _require_financials_module,
    _require_tool_module,
    SUMMARY_ELEMENTS,
    _seed_document,
    _series_result,
    _zip_bytes,
)
from conftest import DB_AVAILABLE

REPO_ROOT = Path(__file__).resolve().parent.parent

NEW_ITEM_KEYS = [
    "capex_combined",
    "interest_bearing_liabilities_current",
    "interest_bearing_liabilities_noncurrent",
    "lease_liabilities_current",
    "lease_liabilities_noncurrent",
    # Issue #585の新項目（このフィクスチャでは行なし）。
    "valuation_and_translation_adjustments",
    "treasury_shares",
    # Issue #941の内訳項目（このフィクスチャでは行なし）。
    "gross_profit",
    "selling_general_administrative_expenses",
    "ordinary_income",
    "profit_before_tax",
    "income_taxes",
    "profit_attributable_to_noncontrolling_interests",
    "comprehensive_income",
    "current_assets",
    "current_liabilities",
    "inventories",
    "trade_receivables",
    "trade_payables",
    "trade_and_other_receivables",
    "trade_and_other_payables",
    "property_plant_and_equipment",
    "investment_securities",
    "noncontrolling_interests",
    "retained_earnings",
    "retirement_benefit_liability",
    "interest_and_dividends_received",
    "interest_paid",
    "income_taxes_paid",
    "treasury_stock_purchase",
    "proceeds_from_share_issuance",
    # Issue #943の特別損益（IFRSでは行なし）。
    "extraordinary_income",
    "extraordinary_loss",
]
# Issue #472の新項目（総資産はEXPECTED_ELEMENTS側）と
# Issue #523の配当2項目（会計基準によらず同じタグ）。
SUMMARY_ITEM_KEYS = ["basic_eps", "diluted_eps", "issued_shares",
                     "dividend_per_share",
                     "interim_dividend_per_share"]
ALL_ITEM_KEYS = (list(EXPECTED_ELEMENTS) + NEW_ITEM_KEYS
                 + SUMMARY_ITEM_KEYS)
JAPANESE_DEBT_KEYS = [
    "short_term_loans", "current_portion_of_long_term_loans",
    "long_term_loans", "current_portion_of_bonds", "bonds_payable",
]

# 検証コメントの対応表（jpigp_cor 標準タグ）。
IFRS_ELEMENTS = {
    "operating_cash_flow":
        "jpigp_cor:NetCashProvidedByUsedInOperatingActivitiesIFRS",
    "investing_cash_flow":
        "jpigp_cor:NetCashProvidedByUsedInInvestingActivitiesIFRS",
    "financing_cash_flow":
        "jpigp_cor:NetCashProvidedByUsedInFinancingActivitiesIFRS",
    "capex_tangible":
        "jpigp_cor:PurchaseOfPropertyPlantAndEquipmentInvCFIFRS",
    "capex_intangible":
        "jpigp_cor:PurchaseOfIntangibleAssetsInvCFIFRS",
    "capex_combined":
        "jpigp_cor:PurchaseOfPropertyPlantAndEquipment"
        "AndIntangibleAssetsInvCFIFRS",
    "depreciation_amortization":
        "jpigp_cor:DepreciationAndAmortizationOpeCFIFRS",
    "net_sales": "jpigp_cor:RevenueIFRS",
    "operating_income": "jpigp_cor:OperatingProfitLossIFRS",
    "profit_attributable_to_owners":
        "jpigp_cor:ProfitLossAttributableToOwnersOfParentIFRS",
    "cash_and_cash_equivalents":
        "jpigp_cor:CashAndCashEquivalentsIFRS",
    "net_assets": "jpigp_cor:EquityIFRS",
    "shareholders_equity":
        "jpigp_cor:EquityAttributableToOwnersOfParentIFRS",
    "dividends_paid": "jpigp_cor:DividendsPaidFinCFIFRS",
    "interest_bearing_liabilities_current":
        "jpigp_cor:InterestBearingLiabilitiesCLIFRS",
    "interest_bearing_liabilities_noncurrent":
        "jpigp_cor:InterestBearingLiabilitiesNCLIFRS",
    "lease_liabilities_current":
        "jpigp_cor:LeaseLiabilitiesCLIFRS",
    "lease_liabilities_noncurrent":
        "jpigp_cor:LeaseLiabilitiesNCLIFRS",
    # Issue #472: 総資産（財政状態計算書の資産合計）。
    "total_assets": "jpigp_cor:AssetsIFRS",
}

# Issue #472: IFRSの経営指標等（jpcrp_cor）の1株当たり項目。
# 発行済株式総数と1株配当（#523）は日本基準と同じ提出会社
# （単体）の表の行だけが実在する（単体行が正）。
IFRS_SUMMARY_ELEMENTS = {
    "basic_eps": "jpcrp_cor:BasicEarningsLossPerShareIFRS"
                 "SummaryOfBusinessResults",
    "diluted_eps": "jpcrp_cor:DilutedEarningsLossPerShareIFRS"
                   "SummaryOfBusinessResults",
    # Issue #523: 配当はIFRSでも日本基準と同じ標準タグ・単体行。
    "dividend_per_share":
        "jpcrp_cor:DividendPaidPerShareSummaryOfBusinessResults",
    "interim_dividend_per_share":
        "jpcrp_cor:InterimDividendPaidPerShare"
        "SummaryOfBusinessResults",
}
IFRS_DURATION_ITEMS = {
    "operating_cash_flow", "investing_cash_flow",
    "financing_cash_flow", "capex_tangible", "capex_intangible",
    "capex_combined", "depreciation_amortization", "net_sales",
    "operating_income", "profit_attributable_to_owners",
    "dividends_paid",
}

# IFRS当期の合成値（円）。日本基準の単体行と読み分けられる値にする。
IFRS_VALUES = {
    **{key: CURRENT_VALUES[key] for key in IFRS_ELEMENTS
       if key in CURRENT_VALUES},
    "capex_combined": -2_800_000_000,
    "interest_bearing_liabilities_current": 6_000_000_000,
    "interest_bearing_liabilities_noncurrent": 17_000_000_000,
    "lease_liabilities_current": 800_000_000,
    "lease_liabilities_noncurrent": 2_400_000_000,
}
# Issue #472: IFRSの総資産・EPS・発行済株式総数（単体の
# 日本基準行と読み分けられる値にする）。
IFRS_VALUES.update({
    "total_assets": 180_000_000_000,
    "basic_eps": 654.32,
    "diluted_eps": 640.10,
    "issued_shares": 12_000_000,
    # Issue #523: 提出会社（単体）の表の配当の値。
    "dividend_per_share": 90.0,
    "interim_dividend_per_share": 35.0,
})
IFRS_PRIOR_VALUES = {
    key: value - 1_000_000_000 for key, value in IFRS_VALUES.items()
}
IFRS_PRIOR_VALUES.update({
    "basic_eps": 554.32, "diluted_eps": 540.10,
    "issued_shares": 11_800_000,
    "dividend_per_share": 85.0,
    "interim_dividend_per_share": 30.0})
# IFRS期間で値が無い（行なし）項目。
# 評価・換算差額等はIFRSでは抽出せず行なし、自己株式数は
# このフィクスチャでは行を出さないため行なし（#585）。
IFRS_ABSENT_KEYS = (["cash_and_deposits"] + JAPANESE_DEBT_KEYS
                    + ["valuation_and_translation_adjustments",
                       "treasury_shares"]
                    # Issue #941の内訳項目（行なし）。
                    + [
                        "gross_profit",
                        "selling_general_administrative_expenses",
                        "ordinary_income",
                        "profit_before_tax",
                        "income_taxes",
                        "profit_attributable_to_noncontrolling_interests",
                        "comprehensive_income",
                        "current_assets",
                        "current_liabilities",
                        "inventories",
                        "trade_receivables",
                        "trade_payables",
                        "trade_and_other_receivables",
                        "trade_and_other_payables",
                        "property_plant_and_equipment",
                        "investment_securities",
                        "noncontrolling_interests",
                        "retained_earnings",
                        "retirement_benefit_liability",
                        "interest_and_dividends_received",
                        "interest_paid",
                        "income_taxes_paid",
                        "treasury_stock_purchase",
                        "proceeds_from_share_issuance",
                        # Issue #943の特別損益（IFRSでは行なし）。
                        "extraordinary_income",
                        "extraordinary_loss",
                    ])


def _expected_ifrs_values(values):
    expected = {key: None for key in ALL_ITEM_KEYS}
    expected.update(values)
    return expected


def _dei_row(element, value):
    """DEI行。実物どおり単位は「-」、コンテキストは提出日時点。"""
    return _csv_row(
        f"jpdei_cor:{element}", "FilingDateInstant", value,
        basis="その他", relative="その他", kind="その他", unit="-")


def _dei_rows(standard="IFRS", *, start="2025-04-01",
              period_end="2026-03-31", period_type="FY",
              fiscal_year_end="2026-03-31",
              previous_start="2024-04-01",
              comparative_end="2025-03-31"):
    rows = []
    if standard is not None:
        rows.append(_dei_row("AccountingStandardsDEI", standard))
    for element, value in (
            ("CurrentFiscalYearStartDateDEI", start),
            ("CurrentPeriodEndDateDEI", period_end),
            ("TypeOfCurrentPeriodDEI", period_type),
            ("CurrentFiscalYearEndDateDEI", fiscal_year_end),
            ("PreviousFiscalYearStartDateDEI", previous_start),
            ("ComparativePeriodEndDateDEI", comparative_end)):
        if value is not None:
            rows.append(_dei_row(element, value))
    return rows


def _ifrs_rows(current, prior=None, *, interim=False, omit=(),
               extra_rows=(), dei=True, dei_kwargs=None):
    """IFRS連結行＋DEI行。連結・個別列は実物どおり「その他」。"""
    contexts = (
        ("InterimDuration", "InterimInstant",
         "Prior1InterimDuration", "Prior1InterimInstant", "当中間期",
         "前中間期")
        if interim else
        ("CurrentYearDuration", "CurrentYearInstant",
         "Prior1YearDuration", "Prior1YearInstant", "当期", "前期"))
    rows = []
    for values, rel, dur_ctx, inst_ctx in (
            (current, contexts[4], contexts[0], contexts[1]),
            (prior or {}, contexts[5], contexts[2], contexts[3])):
        for key, value in values.items():
            if key in omit or key not in IFRS_ELEMENTS:
                continue
            duration = key in IFRS_DURATION_ITEMS
            rows.append(_csv_row(
                IFRS_ELEMENTS[key],
                dur_ctx if duration else inst_ctx,
                "－" if value is None else value,
                basis="その他", relative=rel,
                kind="期間" if duration else "時点"))
        for key, element in IFRS_SUMMARY_ELEMENTS.items():
            if key in omit or key not in values:
                continue
            value = values[key]
            # 配当は提出会社（単体）の表の行のみ（実物の形）。
            # EPSはIFRS連結行（接尾辞なし）。
            if key in ("dividend_per_share",
                       "interim_dividend_per_share"):
                context, row_basis = \
                    dur_ctx + "_NonConsolidatedMember", "個別"
            else:
                context, row_basis = dur_ctx, "その他"
            rows.append(_csv_row(
                element, context,
                "－" if value is None else value,
                basis=row_basis, relative=rel, kind="期間",
                unit="JPYPerShares"))
        if "issued_shares" not in omit and "issued_shares" in values:
            value = values["issued_shares"]
            rows.append(_csv_row(
                SUMMARY_ELEMENTS["issued_shares"],
                inst_ctx + "_NonConsolidatedMember",
                "－" if value is None else value,
                basis="個別", relative=rel, kind="時点",
                unit="shares"))
    rows += list(extra_rows)
    if dei:
        rows += _dei_rows(**(dei_kwargs or {}))
    return rows


def _non_consolidated_trap_rows(net_sales=1_000_000_000):
    """IFRS有報に同居する単体（日本基準）行。

    発行済株式総数と1株配当（提出会社の表）以外は拾ってはいけない。
    """
    # 発行済株式総数と1株配当は提出会社の表1つだけの行なので、
    # IFRS側と値を揃える（食い違う重複は抽出失敗になる）。
    values = {**CURRENT_VALUES, "net_sales": net_sales,
              "operating_income": 111_000_000,
              "cash_and_deposits": 222_000_000,
              "shareholders_equity": 333_000_000,
              "issued_shares": IFRS_VALUES["issued_shares"],
              "dividend_per_share": IFRS_VALUES["dividend_per_share"],
              "interim_dividend_per_share":
                  IFRS_VALUES["interim_dividend_per_share"]}
    return _annual_rows(values, basis="個別")


# ------------------------------------------------------------- 解析用テストDB
# test_edinet_financials_432.py のフィクスチャと同じ形（fixtureは
# importでは登録されないため、ここで定義する）。

@pytest.fixture()
def analysis_db():
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    _ensure_analysis_test_db()
    conn = psycopg.connect(_analysis_test_db_url(), row_factory=dict_row)
    try:
        from app import edinet_index
        edinet_index.ensure_schema(conn)
        conn.commit()
    except Exception:
        conn.rollback()
    existing = {
        row["table_name"] for row in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'").fetchall()
    }
    for table in ("edinet_documents", "edinet_index_progress",
                  "edinet_financial_series",
                  "edinet_financial_extractions",
                  "edinet_financial_jobs"):
        if table in existing:
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
    conn.commit()
    yield conn
    conn.close()


@pytest.fixture()
def financial_env(monkeypatch):
    try:
        from app import edinet_financials
    except Exception:
        edinet_financials = None
    http = _FakeDocumentHttp()
    events = []
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    if edinet_financials is not None:
        monkeypatch.setattr(
            edinet_financials, "httpx", http.namespace())
        monkeypatch.setattr(
            edinet_financials, "emit_event",
            lambda event, severity="INFO", **attrs: events.append(
                {"event": event, "severity": severity,
                 "attributes": dict(attrs)}))
    monkeypatch.delenv("EDINET_API_KEY", raising=False)
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    return SimpleNamespace(http=http, events=events, sleeps=sleeps,
                           sleep=fake_sleep)


def _seed_csv(env, conn, doc_id, rows, **doc_overrides):
    _seed_document(conn, doc_id, **doc_overrides)
    env.http.responses[doc_id] = _FakeResponse(
        content=_zip_bytes(_financial_csv_bytes(rows)))


# ------------------------------------------------- 純粋関数: DEI判定と抽出

def test_parse_ifrs_annual_with_non_consolidated_japanese_rows():
    """IFRS有報（連結IFRS＋単体日本基準の同居）で単体を拾わない。"""
    rows = _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES)
    rows += _non_consolidated_trap_rows()
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["accounting_standard"] == "ifrs"
    assert result["basis"] == "consolidated"
    assert result["current"] == _expected_ifrs_values(IFRS_VALUES)
    assert result["prior"] == _expected_ifrs_values(IFRS_PRIOR_VALUES)
    assert sorted(result["absent_items"]) == sorted(IFRS_ABSENT_KEYS)
    assert sorted(result["prior_absent_items"]) == \
        sorted(IFRS_ABSENT_KEYS)


def test_parse_ifrs_dei_dates_are_period():
    result = parse_financial_csv(
        _financial_csv_bytes(_ifrs_rows(IFRS_VALUES)))
    assert result["period_start"] == date(2025, 4, 1)
    assert result["period_end"] == date(2026, 3, 31)
    assert result["prior_period_start"] == date(2024, 4, 1)
    assert result["prior_period_end"] == date(2025, 3, 31)


def test_parse_japan_gaap_dei_ignores_ifrs_rows():
    """DEIがJapan GAAPなら、jpigp_cor行があっても日本基準で取る。"""
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    # 発行済株式総数と配当は提出会社の表1つだけの行なので片方
    # だけ出す（食い違う重複は抽出失敗になる、#472、#523）。
    rows += _ifrs_rows(
        {**IFRS_VALUES, "net_sales": 1_000_000}, dei=False,
        omit=("issued_shares", "dividend_per_share",
              "interim_dividend_per_share"))
    rows += _dei_rows("Japan GAAP")
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["accounting_standard"] == "japanese"
    assert result["basis"] == "consolidated"
    assert result["current"] == CURRENT_VALUES
    assert sorted(result["absent_items"]) == sorted(NEW_ITEM_KEYS)


def test_parse_japan_gaap_non_consolidated_only_still_extracted():
    """回帰ガード: 日本基準で単体しか無い企業は単体で取る。"""
    rows = _annual_rows(CURRENT_VALUES, basis="個別")
    rows += _dei_rows("Japan GAAP")
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["accounting_standard"] == "japanese"
    assert result["basis"] == "non_consolidated"
    assert result["current"] == CURRENT_VALUES


def test_parse_us_gaap_dei_does_not_pick_non_consolidated():
    """米国基準期は連結タグが無く単体だけ。単体で補わず欠損にする。"""
    rows = _non_consolidated_trap_rows()
    rows += _dei_rows("US GAAP")
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["accounting_standard"] == "us_gaap"
    assert result["basis"] is None
    assert result["current"] == {key: None for key in ALL_ITEM_KEYS}
    assert sorted(result["absent_items"]) == sorted(ALL_ITEM_KEYS)


@pytest.mark.parametrize("standard", [None, "未知の基準"])
def test_parse_without_known_dei_falls_back_to_tag_family(standard):
    """DEIが無い・未知の値ならタグ体系で判定する（従来フィクスチャ互換）。"""
    ifrs_rows = _ifrs_rows(
        IFRS_VALUES, dei_kwargs={"standard": standard})
    result = parse_financial_csv(_financial_csv_bytes(ifrs_rows))
    assert result["accounting_standard"] == "ifrs"
    assert result["current"]["net_sales"] == IFRS_VALUES["net_sales"]

    japanese_rows = _annual_rows(CURRENT_VALUES)
    if standard is not None:
        japanese_rows += _dei_rows(standard)
    result = parse_financial_csv(
        _financial_csv_bytes(japanese_rows))
    assert result["accounting_standard"] == "japanese"
    assert result["current"] == CURRENT_VALUES


def test_parse_ifrs_interim_contexts_and_dei_period():
    """半期IFRS: 中間期コンテキストで取り、期間はDEIの中間期範囲。"""
    rows = _ifrs_rows(
        IFRS_VALUES, IFRS_PRIOR_VALUES, interim=True,
        dei_kwargs={
            "start": "2026-04-01", "period_end": "2026-09-30",
            "period_type": "HY", "fiscal_year_end": "2027-03-31",
            "previous_start": "2025-04-01",
            "comparative_end": "2025-09-30"})
    # 半期CSVの貸借対照表比較列（前期末）は前中間期と混ぜない。
    rows.append(_csv_row(
        IFRS_ELEMENTS["cash_and_cash_equivalents"],
        "Prior1YearInstant", 999_000_000_000, basis="その他",
        relative="前期末", kind="時点"))
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["accounting_standard"] == "ifrs"
    assert result["current"] == _expected_ifrs_values(IFRS_VALUES)
    assert result["prior"] == _expected_ifrs_values(IFRS_PRIOR_VALUES)
    assert result["period_start"] == date(2026, 4, 1)
    assert result["period_end"] == date(2026, 9, 30)
    assert result["prior_period_end"] == date(2025, 9, 30)


# ------------------------------------------- 純粋関数: 候補タグの優先順

def _parse_ifrs_with_extra(extra_rows, omit=()):
    rows = _ifrs_rows(IFRS_VALUES, omit=omit, extra_rows=extra_rows)
    return parse_financial_csv(_financial_csv_bytes(rows))


@pytest.mark.parametrize("element", [
    "jpigp_cor:NetSalesIFRS",
    "jpigp_cor:Revenue2IFRS",
])
def test_parse_ifrs_sales_alternate_standard_tags(element):
    result = _parse_ifrs_with_extra(
        [_csv_row(element, "CurrentYearDuration", 88_000_000_000,
                  basis="その他")],
        omit=("net_sales",))
    assert result["current"]["net_sales"] == 88_000_000_000


def test_parse_ifrs_sales_candidate_priority():
    """RevenueIFRS > NetSalesIFRS > Revenue2IFRS。値が違っても失敗しない。"""
    extra = [
        _csv_row("jpigp_cor:NetSalesIFRS", "CurrentYearDuration",
                 88_000_000_000, basis="その他"),
        _csv_row("jpigp_cor:Revenue2IFRS", "CurrentYearDuration",
                 77_000_000_000, basis="その他"),
    ]
    result = _parse_ifrs_with_extra(extra)
    assert result["current"]["net_sales"] == IFRS_VALUES["net_sales"]
    result = _parse_ifrs_with_extra(extra, omit=("net_sales",))
    assert result["current"]["net_sales"] == 88_000_000_000


@pytest.mark.parametrize("local_name", [
    "TotalNetRevenuesIFRS",      # トヨタ（営業収益）
    "OperatingRevenuesIFRS",     # NTT（営業収益）
])
def test_parse_ifrs_sales_company_extension_local_name(local_name):
    """会社拡張タグは接頭辞が書類ごとに変わるためローカル名で拾う。"""
    element = f"jpcrp030000-asr_E02144-000:{local_name}"
    result = _parse_ifrs_with_extra(
        [_csv_row(element, "CurrentYearDuration", 66_000_000_000,
                  basis="その他")],
        omit=("net_sales",))
    assert result["current"]["net_sales"] == 66_000_000_000


def test_parse_ifrs_sales_extension_is_last_resort_and_scoped():
    standard = _csv_row(
        "jpigp_cor:NetSalesIFRS", "CurrentYearDuration",
        88_000_000_000, basis="その他")
    extension = _csv_row(
        "jpcrp030000-asr_E02144-000:TotalNetRevenuesIFRS",
        "CurrentYearDuration", 66_000_000_000, basis="その他")
    result = _parse_ifrs_with_extra(
        [standard, extension], omit=("net_sales",))
    assert result["current"]["net_sales"] == 88_000_000_000
    # セグメント別・単体の拡張タグ行は拾わない。未知のローカル名も拾わない。
    scoped_out = [
        _csv_row(
            "jpcrp030000-asr_E02144-000:TotalNetRevenuesIFRS",
            "CurrentYearDuration_AutomobileSegmentMember",
            66_000_000_000, basis="その他"),
        _csv_row(
            "jpcrp030000-asr_E02144-000:OperatingRevenuesIFRS",
            "CurrentYearDuration_NonConsolidatedMember",
            55_000_000_000, basis="個別"),
        _csv_row(
            "jpcrp030000-asr_E02144-000:SomethingRevenuesIFRS",
            "CurrentYearDuration", 44_000_000_000, basis="その他"),
    ]
    result = _parse_ifrs_with_extra(scoped_out, omit=("net_sales",))
    assert result["current"]["net_sales"] is None
    assert "net_sales" in result["absent_items"]


@pytest.mark.parametrize("element", [
    "jpigp_cor:DepreciationAndAmortizationOfIntangibleAssetsOpeCFIFRS",
    "jpigp_cor:DepreciationExpenseOpeCFIFRS",
])
def test_parse_ifrs_depreciation_variants(element):
    result = _parse_ifrs_with_extra(
        [_csv_row(element, "CurrentYearDuration", 1_700_000_000,
                  basis="その他")],
        omit=("depreciation_amortization",))
    assert result["current"]["depreciation_amortization"] == \
        1_700_000_000


def test_parse_ifrs_dividends_to_owners_variant():
    """親会社所有者への配当タグで補い、非支配持分への配当は混ぜない。"""
    extra = [
        _csv_row("jpigp_cor:DividendsPaidToOwnersOfParentFinCFIFRS",
                 "CurrentYearDuration", -1_200_000_000, basis="その他"),
        _csv_row(
            "jpigp_cor:DividendsPaidToNonControllingInterestsFinCFIFRS",
            "CurrentYearDuration", -99_000_000, basis="その他"),
    ]
    result = _parse_ifrs_with_extra(extra, omit=("dividends_paid",))
    assert result["current"]["dividends_paid"] == -1_200_000_000


def test_parse_ifrs_capex_combined_only_company():
    """有形・無形合算表示の企業（ソニー型）は合算行だけに値が入る。"""
    result = _parse_ifrs_with_extra(
        [], omit=("capex_tangible", "capex_intangible"))
    assert result["current"]["capex_combined"] == \
        IFRS_VALUES["capex_combined"]
    assert "capex_tangible" in result["absent_items"]
    assert "capex_intangible" in result["absent_items"]


@pytest.mark.parametrize("current_element,noncurrent_element", [
    ("jpigp_cor:BondsAndBorrowingsCLIFRS",
     "jpigp_cor:BondsAndBorrowingsNCLIFRS"),
    ("jpigp_cor:BorrowingsCLIFRS",
     "jpigp_cor:LongTermDebtNCLIFRS"),
])
def test_parse_ifrs_interest_bearing_liabilities_variants(
        current_element, noncurrent_element):
    extra = [
        _csv_row(current_element, "CurrentYearInstant",
                 5_000_000_000, basis="その他", kind="時点"),
        _csv_row(noncurrent_element, "CurrentYearInstant",
                 15_000_000_000, basis="その他", kind="時点"),
    ]
    result = _parse_ifrs_with_extra(extra, omit=(
        "interest_bearing_liabilities_current",
        "interest_bearing_liabilities_noncurrent"))
    assert result["current"][
        "interest_bearing_liabilities_current"] == 5_000_000_000
    assert result["current"][
        "interest_bearing_liabilities_noncurrent"] == 15_000_000_000
    # リース負債は集約行へ足し込まず別行のまま。
    assert result["current"]["lease_liabilities_current"] == \
        IFRS_VALUES["lease_liabilities_current"]
    assert result["current"]["lease_liabilities_noncurrent"] == \
        IFRS_VALUES["lease_liabilities_noncurrent"]


def test_parse_ifrs_interest_bearing_liabilities_priority():
    extra = [
        _csv_row("jpigp_cor:BondsAndBorrowingsCLIFRS",
                 "CurrentYearInstant", 5_000_000_000,
                 basis="その他", kind="時点"),
        _csv_row("jpigp_cor:BorrowingsCLIFRS",
                 "CurrentYearInstant", 4_000_000_000,
                 basis="その他", kind="時点"),
    ]
    result = _parse_ifrs_with_extra(extra)
    assert result["current"][
        "interest_bearing_liabilities_current"] == \
        IFRS_VALUES["interest_bearing_liabilities_current"]


def test_parse_ifrs_without_operating_income_is_absent():
    """営業利益を表示しない企業（三菱商事・日立型）は行なし。代替しない。"""
    extra = [_csv_row(
        "jpigp_cor:GrossProfitIFRS", "CurrentYearDuration",
        30_000_000_000, basis="その他")]
    result = _parse_ifrs_with_extra(extra, omit=("operating_income",))
    assert result["current"]["operating_income"] is None
    assert "operating_income" in result["absent_items"]
    assert result["current"]["net_sales"] == IFRS_VALUES["net_sales"]


def test_parse_ifrs_conflicting_duplicate_of_chosen_tag_rejected():
    rows = _ifrs_rows(IFRS_VALUES)
    rows.append(_csv_row(
        IFRS_ELEMENTS["net_sales"], "CurrentYearDuration",
        IFRS_VALUES["net_sales"] + 1_000_000, basis="その他"))
    with pytest.raises(ValueError):
        parse_financial_csv(_financial_csv_bytes(rows))


# ------------------------------------------------- ジョブ処理とキャッシュ

def test_process_job_ifrs_annual_and_interim_cached(
        analysis_db, financial_env):
    module = _require_financials_module()
    annual_rows = _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES)
    annual_rows += _non_consolidated_trap_rows()
    _seed_csv(financial_env, analysis_db, "S100IFRS1", annual_rows)
    interim_values = {**IFRS_VALUES,
                      "operating_cash_flow": -1_026_000_000}
    _seed_csv(
        financial_env, analysis_db, "S100IFRS2",
        _ifrs_rows(
            interim_values, IFRS_PRIOR_VALUES, interim=True,
            dei_kwargs={
                "start": "2026-04-01", "period_end": "2026-09-30",
                "period_type": "HY", "fiscal_year_end": "2027-03-31",
                "previous_start": "2025-04-01",
                "comparative_end": "2025-09-30"}),
        doc_type_code="160",
        # インデックスの対象期間は通期範囲（実物の形）。
        period_start=date(2026, 4, 1), period_end=date(2027, 3, 31),
        submit_datetime=datetime(2026, 11, 13, 15, 0),
        doc_description="半期報告書－第101期中")
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["status"] == "ok"
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    assert [p["period_end"] for p in result["annual"]] == [
        date(2025, 3, 31), date(2026, 3, 31)]
    assert [p["accounting_standard"] for p in result["annual"]] == \
        ["ifrs", "ifrs"]
    assert all(p["basis"] == "consolidated" for p in result["annual"])
    assert result["annual"][1]["values"] == \
        _expected_ifrs_values(IFRS_VALUES)
    assert result["annual"][0]["period_start"] == date(2024, 4, 1)
    # 中間期の期間はDEIの中間期範囲（通期末ではない）。
    assert result["interim"]["period_start"] == date(2026, 4, 1)
    assert result["interim"]["period_end"] == date(2026, 9, 30)
    assert result["interim"]["accounting_standard"] == "ifrs"
    assert result["interim"]["values"]["operating_cash_flow"] == \
        -1_026_000_000
    finished = _events(financial_env, "edinet_financials.job_finished")
    assert finished[0]["attributes"]["status"] == "ok"
    _assert_no_key_leak(financial_env, summary, result)


def test_process_job_transition_shows_only_ifrs_periods(
        analysis_db, financial_env):
    """移行前（日本基準・米国基準）は欠損。IFRS前期列はIFRS期間として出す。"""
    module = _require_financials_module()
    _seed_csv(
        financial_env, analysis_db, "S100JP24",
        _annual_rows(
            {**CURRENT_VALUES, "net_sales": 80_000_000_000},
            {**PRIOR_VALUES, "net_sales": 79_000_000_000})
        + _dei_rows(
            "Japan GAAP", start="2023-04-01", period_end="2024-03-31",
            fiscal_year_end="2024-03-31", previous_start="2022-04-01",
            comparative_end="2023-03-31"),
        period_start=date(2023, 4, 1), period_end=date(2024, 3, 31),
        submit_datetime=datetime(2024, 6, 25, 15, 0))
    _seed_csv(
        financial_env, analysis_db, "S100US25",
        _non_consolidated_trap_rows(net_sales=1_000_000_000)
        + _dei_rows(
            "US GAAP", start="2024-04-01", period_end="2025-03-31",
            fiscal_year_end="2025-03-31", previous_start="2023-04-01",
            comparative_end="2024-03-31"),
        period_start=date(2024, 4, 1), period_end=date(2025, 3, 31),
        submit_datetime=datetime(2025, 6, 25, 15, 0))
    _seed_csv(
        financial_env, analysis_db, "S100IF26",
        _ifrs_rows(
            IFRS_VALUES,
            {**IFRS_PRIOR_VALUES, "net_sales": 90_000_000_000}))
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    assert [p["period_end"] for p in result["annual"]] == [
        date(2025, 3, 31), date(2026, 3, 31)]
    assert [p["values"]["net_sales"] for p in result["annual"]] == [
        90_000_000_000, IFRS_VALUES["net_sales"]]
    assert [p["accounting_standard"] for p in result["annual"]] == \
        ["ifrs", "ifrs"]


def test_process_job_transition_ifrs_prior_absent_not_filled_from_japanese(
        analysis_db, financial_env):
    """回帰（PR #440レビュー要対応1）: 日本基準→IFRS移行期に、IFRS
    前期列で欠けた項目を日本基準の当期列から補わない。

    営業利益を表示しない企業のIFRS前期列は行なしのままにし、日本
    基準期の営業利益・現金及び預金・有利子負債5区分をIFRS期間の
    値として保存しない（確定判断4・5・6）。
    """
    module = _require_financials_module()
    _seed_csv(
        financial_env, analysis_db, "S100JP25",
        _annual_rows(
            {**CURRENT_VALUES, "net_sales": 80_000_000_000,
             "operating_income": 111_000_000},
            {**PRIOR_VALUES, "net_sales": 79_000_000_000})
        + _dei_rows(
            "Japan GAAP", start="2024-04-01", period_end="2025-03-31",
            fiscal_year_end="2025-03-31", previous_start="2023-04-01",
            comparative_end="2024-03-31"),
        period_start=date(2024, 4, 1), period_end=date(2025, 3, 31),
        submit_datetime=datetime(2025, 6, 25, 15, 0))
    ifrs_prior = {
        key: value for key, value in IFRS_PRIOR_VALUES.items()
        if key != "operating_income"}
    _seed_csv(
        financial_env, analysis_db, "S100IF26",
        _ifrs_rows(IFRS_VALUES, ifrs_prior))
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    assert [p["period_end"] for p in result["annual"]] == [
        date(2025, 3, 31), date(2026, 3, 31)]
    assert [p["accounting_standard"] for p in result["annual"]] == \
        ["ifrs", "ifrs"]
    prior = result["annual"][0]
    assert prior["values"]["net_sales"] == \
        IFRS_PRIOR_VALUES["net_sales"]
    for key in ["operating_income"] + IFRS_ABSENT_KEYS:
        assert prior["values"][key] is None, key
        assert key in prior["absent_items"], key


def test_process_job_correction_standard_differs_from_parent_not_filled(
        analysis_db, financial_env):
    """回帰（PR #440レビュー要対応1）: 訂正書類と親書類で会計基準が
    食い違う場合、親書類の値で訂正書類の欠けた項目を補わない。"""
    module = _require_financials_module()
    _seed_csv(
        financial_env, analysis_db, "S100ORIG",
        _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
        + _dei_rows("Japan GAAP"))
    _seed_csv(
        financial_env, analysis_db, "S100CORR",
        _ifrs_rows({"net_sales": 99_999_000_000}),
        doc_type_code="130", parent_doc_id="S100ORIG",
        period_start=None, period_end=None,
        submit_datetime=datetime(2026, 8, 1, 15, 0),
        doc_description="有価証券報告書の訂正報告書")
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    latest = result["annual"][-1]
    assert latest["period_end"] == date(2026, 3, 31)
    assert latest["accounting_standard"] == "ifrs"
    assert latest["values"]["net_sales"] == 99_999_000_000
    assert latest["values"]["operating_income"] is None
    assert "operating_income" in latest["absent_items"]
    assert latest["source"]["doc_id"] == "S100CORR"


def test_process_job_us_gaap_only_is_unsupported_with_reason(
        analysis_db, financial_env):
    module = _require_financials_module()
    tool = _require_tool_module()
    _seed_csv(
        financial_env, analysis_db, "S100US25",
        _non_consolidated_trap_rows() + _dei_rows("US GAAP"))
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "unsupported"
    assert result["reason"]
    assert "米国基準" in result["reason"] or \
        "US GAAP" in result["reason"]
    assert result["annual"] == []
    assert result["job"]["status"] == "done"
    fetched = _fetch(tool, _FakeClock())
    assert fetched["status"] == "unsupported"
    assert "不足" in fetched["text"]
    assert "推測" in fetched["text"]


def test_process_job_japanese_interim_heading_uses_dei_period(
        analysis_db, financial_env):
    """回帰＋追加仕様: 日本基準でも中間期見出しはDEIの中間期範囲。"""
    module = _require_financials_module()
    tool = _require_tool_module()
    _seed_csv(
        financial_env, analysis_db, "S100JP26",
        _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
        + _dei_rows("Japan GAAP"))
    _seed_csv(
        financial_env, analysis_db, "S100JPIN",
        _interim_rows(CURRENT_VALUES, PRIOR_VALUES)
        + _dei_rows(
            "Japan GAAP", start="2026-04-01",
            period_end="2026-09-30", period_type="HY",
            fiscal_year_end="2027-03-31",
            previous_start="2025-04-01",
            comparative_end="2025-09-30"),
        doc_type_code="160",
        period_start=date(2026, 4, 1), period_end=date(2027, 3, 31),
        submit_datetime=datetime(2026, 11, 13, 15, 0),
        doc_description="半期報告書－第101期中")
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    assert [p["accounting_standard"] for p in result["annual"]] == \
        ["japanese", "japanese"]
    assert result["interim"]["period_start"] == date(2026, 4, 1)
    assert result["interim"]["period_end"] == date(2026, 9, 30)
    text = tool.format_financial_series(result)
    assert "2026-04-01〜2026-09-30" in text
    assert "2027-03-31" not in text


def test_process_job_ifrs_correction_fills_from_parent(
        analysis_db, financial_env):
    """訂正書類（売上高だけ・DEIなし）は親のIFRS値・期間で補う。"""
    module = _require_financials_module()
    _seed_csv(
        financial_env, analysis_db, "S100ORIG",
        _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES))
    _seed_csv(
        financial_env, analysis_db, "S100CORR",
        _ifrs_rows({"net_sales": 99_999_000_000}, dei=False),
        doc_type_code="130", parent_doc_id="S100ORIG",
        period_start=None, period_end=None,
        submit_datetime=datetime(2026, 8, 1, 15, 0),
        doc_description="有価証券報告書の訂正報告書")
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    latest = result["annual"][-1]
    assert latest["period_end"] == date(2026, 3, 31)
    assert latest["accounting_standard"] == "ifrs"
    assert latest["values"]["net_sales"] == 99_999_000_000
    assert latest["values"]["operating_cash_flow"] == \
        IFRS_VALUES["operating_cash_flow"]
    assert latest["source"]["doc_id"] == "S100CORR"


# ------------------------------------------- 既存キャッシュの無効化

def _seed_legacy_extraction(conn, status, doc_ids, reason=None):
    conn.execute(
        "INSERT INTO edinet_financial_extractions"
        "(stock_code, status, reason, source_doc_ids)"
        " VALUES (%s, %s, %s, %s)",
        ("9999", status, reason, Jsonb(doc_ids)))
    conn.commit()


def _seed_legacy_series(conn, *, kind="annual", basis="consolidated",
                        period_start=date(2025, 4, 1),
                        period_end=date(2026, 3, 31), values=None):
    """accounting_standard列を持たない旧形式の系列行を入れる。"""
    conn.execute(
        "INSERT INTO edinet_financial_series"
        "(stock_code, period_kind, period_start, period_end, basis,"
        " values, absent_items, source_doc_id,"
        " source_doc_description, source_submit_datetime)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        ("9999", kind, period_start, period_end, basis,
         Jsonb(values or CURRENT_VALUES), Jsonb([]), "S100TEST1",
         "有価証券報告書－第100期", datetime(2026, 6, 25, 15, 0)))
    conn.commit()


def test_legacy_ifrs_cache_is_stale(analysis_db):
    module = _require_financials_module()
    _seed_document(analysis_db)
    module.ensure_financial_schema(analysis_db)
    _seed_legacy_extraction(
        analysis_db, "ifrs", ["S100TEST1"],
        reason="IFRS適用企業のため未対応です")
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "stale"
    assert result["reason"]


def test_legacy_non_consolidated_ok_cache_is_stale(analysis_db):
    """単体で確定してしまった旧okキャッシュは再抽出が必要。"""
    module = _require_financials_module()
    _seed_document(analysis_db)
    module.ensure_financial_schema(analysis_db)
    _seed_legacy_series(analysis_db, basis="non_consolidated")
    _seed_legacy_extraction(analysis_db, "ok", ["S100TEST1"])
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "stale"
    assert result["annual"]  # 古いキャッシュは併せて返す


def test_legacy_interim_full_year_period_cache_is_stale(analysis_db):
    """中間期が通期範囲で保存された旧キャッシュも再抽出が必要。"""
    module = _require_financials_module()
    _seed_document(analysis_db)
    _seed_document(
        analysis_db, "S100INTE", doc_type_code="160",
        period_start=date(2026, 4, 1), period_end=date(2027, 3, 31),
        submit_datetime=datetime(2026, 11, 13, 15, 0))
    module.ensure_financial_schema(analysis_db)
    _seed_legacy_series(analysis_db)
    _seed_legacy_series(
        analysis_db, kind="interim",
        period_start=date(2026, 4, 1), period_end=date(2027, 3, 31))
    _seed_legacy_extraction(
        analysis_db, "ok", ["S100INTE", "S100TEST1"])
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "stale"


def test_fetch_legacy_ifrs_cache_reextracts_to_ifrs_series(
        analysis_db, financial_env):
    module = _require_financials_module()
    tool = _require_tool_module()
    _seed_csv(
        financial_env, analysis_db, "S100TEST1",
        _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES)
        + _non_consolidated_trap_rows())
    module.ensure_financial_schema(analysis_db)
    _seed_legacy_extraction(
        analysis_db, "ifrs", ["S100TEST1"],
        reason="IFRS適用企業のため未対応です")
    clock = _FakeClock()
    processed = []

    def sleep_then_process(seconds):
        clock.sleep(seconds)
        if not processed:
            processed.append(True)
            _process(module, financial_env)

    result = _fetch(tool, clock, sleep=sleep_then_process)
    assert result["status"] == "ok"
    assert "IFRS" in result["text"]
    assert "未対応" not in result["text"]
    assert "98,765" in result["text"]
    assert processed


def test_ensure_schema_adds_accounting_standard_to_old_table(
        analysis_db):
    """旧スキーマの系列テーブルへ列を足し、旧行はNULLのまま残す。"""
    module = _require_financials_module()
    analysis_db.execute("DROP TABLE edinet_financial_series")
    analysis_db.execute(
        "CREATE TABLE edinet_financial_series ("
        " stock_code text NOT NULL, period_kind text NOT NULL,"
        " period_start date, period_end date NOT NULL, basis text,"
        " values jsonb NOT NULL, absent_items jsonb NOT NULL,"
        " source_doc_id text, source_doc_description text,"
        " source_submit_datetime timestamptz,"
        " extracted_at timestamptz NOT NULL DEFAULT now(),"
        " PRIMARY KEY (stock_code, period_kind, period_end))")
    analysis_db.commit()
    _seed_legacy_series(analysis_db)
    module.ensure_financial_schema(analysis_db)
    analysis_db.commit()
    row = analysis_db.execute(
        "SELECT accounting_standard FROM edinet_financial_series"
        " WHERE stock_code = '9999'").fetchone()
    assert row["accounting_standard"] is None
    # 冪等: もう一度呼んでも壊れない。
    module.ensure_financial_schema(analysis_db)
    analysis_db.commit()


# ------------------------------------------------- 整形（純粋関数）

def _ifrs_series_result(**overrides):
    result = {
        "status": "ok", "reason": None, "stock_code": "9999",
        "annual": [{
            "period_start": date(2025, 4, 1),
            "period_end": date(2026, 3, 31),
            "basis": "consolidated", "accounting_standard": "ifrs",
            "values": _expected_ifrs_values(IFRS_VALUES),
            "absent_items": list(IFRS_ABSENT_KEYS),
            "source": {
                "doc_id": "S100IFRS1",
                "doc_description": "有価証券報告書－第100期",
                "submit_datetime": datetime(2026, 6, 25, 15, 0),
            },
        }],
        "interim": None, "job": None,
    }
    result.update(overrides)
    return result


def _table_row(text, label):
    for line in text.splitlines():
        if line.startswith(f"| {label} |") or \
                line.startswith(f"| {label}（"):
            return line
    return None


def test_format_ifrs_series_labels_rows_and_note():
    tool = _require_tool_module()
    text = tool.format_financial_series(_ifrs_series_result())
    # 列見出しに会計基準を明示する。
    header = next(line for line in text.splitlines()
                  if line.startswith("| 項目 |"))
    assert "2026-03-31" in header
    assert "連結" in header and "IFRS" in header
    # 株主資本行はIFRSの概念のラベルに切り替える。
    assert _table_row(text, "親会社所有者帰属持分") is not None
    assert "55,000" in _table_row(text, "親会社所有者帰属持分")
    assert _table_row(text, "株主資本") is None
    # 注記は1行で、IFRS期間のみ表示・移行前は欠損の趣旨。
    notes = [line for line in text.splitlines() if "移行前" in line]
    assert len(notes) == 1
    assert "IFRS" in notes[0] and "欠損" in notes[0]
    # 新設行（合算・集約・リース）が出る。
    assert "-2,800" in _table_row(text, "設備投資（有形・無形合算）")
    assert "6,000" in _table_row(text, "有利子負債（流動）")
    assert "17,000" in _table_row(text, "有利子負債（非流動）")
    assert "800" in _table_row(text, "リース負債（流動）")
    assert "2,400" in _table_row(text, "リース負債（非流動）")
    # 日本基準の5区分行と現金及び預金行は出さない。
    for label in ("短期借入金", "長期借入金", "現金及び預金"):
        assert _table_row(text, label) is None, label
    assert "98,765" in _table_row(text, "売上高")
    assert "有価証券報告書" in text and "2026-06-25" in text


def test_format_ifrs_without_operating_income_shows_row_absent():
    tool = _require_tool_module()
    result = _ifrs_series_result()
    result["annual"][0]["values"]["operating_income"] = None
    result["annual"][0]["absent_items"] = \
        list(IFRS_ABSENT_KEYS) + ["operating_income"]
    text = tool.format_financial_series(result)
    assert "行なし" in _table_row(text, "営業利益")


def test_format_japanese_series_unchanged_labels():
    """回帰ガード: 日本基準の行立て・ラベルは変えない（基準明示のみ追加）。"""
    tool = _require_tool_module()
    text = tool.format_financial_series(_series_result())
    header = next(line for line in text.splitlines()
                  if line.startswith("| 項目 |"))
    assert "日本基準" in header
    assert _table_row(text, "株主資本") is not None
    assert "親会社所有者帰属持分" not in text
    assert "移行前" not in text
    assert _table_row(text, "現金及び預金") is not None
    assert "短期借入金" in text and "長期借入金" in text
    for label in ("設備投資（有形・無形合算）", "有利子負債（流動）",
                  "有利子負債（非流動）", "リース負債（流動）",
                  "リース負債（非流動）"):
        assert _table_row(text, label) is None, label
    assert "12,345" in text and "98,765" in text


def test_format_legacy_period_without_standard_does_not_crash():
    """旧キャッシュ（基準NULL）を stale で併せて返すときも整形できる。"""
    tool = _require_tool_module()
    result = _series_result()
    result["annual"][0]["accounting_standard"] = None
    text = tool.format_financial_series(result)
    assert _table_row(text, "株主資本") is not None
    assert "98,765" in text


# ------------------------------------------------- 文言・docs

def test_wording_no_longer_says_ifrs_unsupported():
    _require_tool_module()
    targets = [
        REPO_ROOT / "web" / "app" / "core" / "ai_prompt.py",
        REPO_ROOT / "web" / "app" / "core" / "ai_tool_definitions.py",
        REPO_ROOT / "web" / "app" / "core" / "ai_tool_runners.py",
        REPO_ROOT / "docs" / "domain" / "ai-consultation.md",
    ]
    for path in targets:
        text = path.read_text(encoding="utf-8")
        assert "IFRS未対応" not in text, path
        assert "日本基準のみ" not in text, path
    definitions = targets[1].read_text(encoding="utf-8")
    assert "IFRS" in definitions
    doc = targets[3].read_text(encoding="utf-8")
    assert "IFRS" in doc


# --------------------------------- 会社拡張タグ対応表（#437残件、2026-12-14決定）

_EXT_PREFIX = "jpcrp030000-asr_E99999-000"


def _ext_row(local_name, context, value, **kwargs):
    kwargs.setdefault("basis", "その他")
    return _csv_row(f"{_EXT_PREFIX}:{local_name}", context, value,
                    **kwargs)


def test_parse_ifrs_borrowings_noncurrent_standard_tag():
    """標準タグ BorrowingsNCLIFRS は有利子負債（非流動）の候補。"""
    extra = [_csv_row(
        "jpigp_cor:BorrowingsNCLIFRS", "CurrentYearInstant",
        15_000_000_000, basis="その他", kind="時点")]
    result = _parse_ifrs_with_extra(
        extra, omit=("interest_bearing_liabilities_noncurrent",))
    assert result["current"][
        "interest_bearing_liabilities_noncurrent"] == 15_000_000_000
    assert "interest_bearing_liabilities_noncurrent" not in \
        result["absent_items"]


def test_parse_ifrs_borrowings_noncurrent_priority():
    """InterestBearing > BondsAndBorrowings > Borrowings（非流動）。"""
    extra = [
        _csv_row("jpigp_cor:BondsAndBorrowingsNCLIFRS",
                 "CurrentYearInstant", 16_000_000_000,
                 basis="その他", kind="時点"),
        _csv_row("jpigp_cor:BorrowingsNCLIFRS",
                 "CurrentYearInstant", 15_000_000_000,
                 basis="その他", kind="時点"),
    ]
    result = _parse_ifrs_with_extra(
        extra, omit=("interest_bearing_liabilities_noncurrent",))
    assert result["current"][
        "interest_bearing_liabilities_noncurrent"] == 16_000_000_000
    result = _parse_ifrs_with_extra(extra)
    assert result["current"][
        "interest_bearing_liabilities_noncurrent"] == \
        IFRS_VALUES["interest_bearing_liabilities_noncurrent"]


@pytest.mark.parametrize("local_name,key,context", [
    ("ShortTermDebtCLIFRS",
     "interest_bearing_liabilities_current", "CurrentYearInstant"),
    ("LongTermDebtIFRSNCLIFRS",
     "interest_bearing_liabilities_noncurrent", "CurrentYearInstant"),
    ("PurchaseOfPropertyPlantAndEquipmentIntangibleAssets"
     "AndInvestmentPropertyInvCFIFRS",
     "capex_combined", "CurrentYearDuration"),
])
def test_parse_ifrs_extension_local_name_exact(local_name, key, context):
    """会社拡張タグはローカル名完全一致で拾う（標準タグが無い場合）。"""
    kind = "時点" if context.endswith("Instant") else "期間"
    result = _parse_ifrs_with_extra(
        [_ext_row(local_name, context, 7_000_000_000, kind=kind)],
        omit=(key,))
    assert result["current"][key] == 7_000_000_000
    assert key not in result["absent_items"]


def test_parse_ifrs_extension_is_last_resort():
    """拡張タグは標準タグより優先しない。"""
    extra = [
        _ext_row("ShortTermDebtCLIFRS", "CurrentYearInstant",
                 1_000_000_000, kind="時点"),
        _ext_row("PurchaseOfPropertyPlantAndEquipmentIntangibleAssets"
                 "AndInvestmentPropertyInvCFIFRS",
                 "CurrentYearDuration", -1_000_000_000),
    ]
    result = _parse_ifrs_with_extra(extra)
    assert result["current"][
        "interest_bearing_liabilities_current"] == \
        IFRS_VALUES["interest_bearing_liabilities_current"]
    assert result["current"]["capex_combined"] == \
        IFRS_VALUES["capex_combined"]


def test_parse_ifrs_extension_scoped_and_exact_only():
    """セグメント別・単体・部分一致の拡張タグ行は拾わない。"""
    scoped_out = [
        _ext_row("ShortTermDebtCLIFRS",
                 "CurrentYearInstant_SegmentMember",
                 1_000_000_000, kind="時点"),
        _ext_row("LongTermDebtIFRSNCLIFRS",
                 "CurrentYearInstant_NonConsolidatedMember",
                 2_000_000_000, basis="個別", kind="時点"),
        _ext_row("ShortTermDebtCLIFRSWithLease",
                 "CurrentYearInstant", 3_000_000_000, kind="時点"),
        _ext_row("XLongTermDebtIFRSNCLIFRS",
                 "CurrentYearInstant", 4_000_000_000, kind="時点"),
    ]
    result = _parse_ifrs_with_extra(scoped_out, omit=(
        "interest_bearing_liabilities_current",
        "interest_bearing_liabilities_noncurrent"))
    for key in ("interest_bearing_liabilities_current",
                "interest_bearing_liabilities_noncurrent"):
        assert result["current"][key] is None
        assert key in result["absent_items"]


def test_parse_ifrs_lease_included_aggregate_is_absent():
    """リース込み集約行しかない場合は有利子負債を欠損として明示する。"""
    extra = [
        _csv_row("jpigp_cor:BondsBorrowingsAndLeaseObligationsCLIFRS",
                 "CurrentYearInstant", 5_000_000_000,
                 basis="その他", kind="時点"),
        _csv_row("jpigp_cor:BondsBorrowingsAndLeaseObligationsNCLIFRS",
                 "CurrentYearInstant", 15_000_000_000,
                 basis="その他", kind="時点"),
    ]
    result = _parse_ifrs_with_extra(extra, omit=(
        "interest_bearing_liabilities_current",
        "interest_bearing_liabilities_noncurrent"))
    for key in ("interest_bearing_liabilities_current",
                "interest_bearing_liabilities_noncurrent"):
        assert result["current"][key] is None
        assert key in result["absent_items"]
    # リース負債の別行は従来どおり。
    assert result["current"]["lease_liabilities_current"] == \
        IFRS_VALUES["lease_liabilities_current"]


def test_parse_ifrs_unconfirmed_scope_tags_not_picked():
    """範囲未確認・範囲違いのタグは拾わず欠損のままにする。

    FinancingLiabilities（金融事業の負債を含むか未確認）、
    FinancialLiabilitiesNCLIFRS、InsuranceRevenueIFRS（保険収益）。
    金融業の合計のみ表示も同様に欠損のまま。
    """
    extra = [
        _ext_row("FinancingLiabilitiesCLIFRS", "CurrentYearInstant",
                 5_000_000_000, kind="時点"),
        _ext_row("FinancingLiabilitiesNCLIFRS", "CurrentYearInstant",
                 15_000_000_000, kind="時点"),
        _csv_row("jpigp_cor:FinancialLiabilitiesNCLIFRS",
                 "CurrentYearInstant", 16_000_000_000,
                 basis="その他", kind="時点"),
        _ext_row("InsuranceRevenueIFRS", "CurrentYearDuration",
                 90_000_000_000),
    ]
    result = _parse_ifrs_with_extra(extra, omit=(
        "interest_bearing_liabilities_current",
        "interest_bearing_liabilities_noncurrent", "net_sales"))
    for key in ("interest_bearing_liabilities_current",
                "interest_bearing_liabilities_noncurrent", "net_sales"):
        assert result["current"][key] is None, key
        assert key in result["absent_items"], key


def test_format_capex_combined_notes_investment_property():
    """合算設備投資は投資不動産を含む場合がある旨を注記する。"""
    tool = _require_tool_module()
    text = tool.format_financial_series(_ifrs_series_result())
    notes = [line for line in text.splitlines()
             if "投資不動産" in line]
    assert len(notes) == 1
    assert "設備投資" in notes[0] and "含む" in notes[0]
    # 日本基準期間だけの系列には付けない。
    japanese = tool.format_financial_series(_series_result())
    assert "投資不動産" not in japanese


def _seed_series_with_standard(conn, standard, values):
    conn.execute(
        "INSERT INTO edinet_financial_series"
        "(stock_code, period_kind, period_start, period_end, basis,"
        " accounting_standard, values, absent_items, source_doc_id,"
        " source_doc_description, source_submit_datetime)"
        " VALUES (%s, 'annual', %s, %s, 'consolidated', %s, %s, %s,"
        " 'S100TEST1', '有価証券報告書－第100期', %s)",
        ("9999", date(2025, 4, 1), date(2026, 3, 31), standard,
         Jsonb(values), Jsonb([]), datetime(2026, 6, 25, 15, 0)))
    conn.commit()


def test_ifrs_cache_before_extension_mapping_is_stale(
        analysis_db, financial_env):
    """対応表追加前のIFRSキャッシュは再抽出され、拡張タグで埋まる。"""
    module = _require_financials_module()
    extra = [
        _ext_row("ShortTermDebtCLIFRS", "CurrentYearInstant",
                 5_000_000_000, kind="時点"),
        _csv_row("jpigp_cor:BorrowingsNCLIFRS", "CurrentYearInstant",
                 15_000_000_000, basis="その他", kind="時点"),
    ]
    rows = _ifrs_rows(
        IFRS_VALUES, omit=(
            "interest_bearing_liabilities_current",
            "interest_bearing_liabilities_noncurrent"),
        extra_rows=extra)
    _seed_csv(financial_env, analysis_db, "S100TEST1", rows)
    module.ensure_financial_schema(analysis_db)
    _seed_series_with_standard(
        analysis_db, "ifrs", _expected_ifrs_values({
            **IFRS_VALUES,
            "interest_bearing_liabilities_current": None,
            "interest_bearing_liabilities_noncurrent": None}))
    _seed_legacy_extraction(analysis_db, "ok", ["S100TEST1"])
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "stale"
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    values = result["annual"][-1]["values"]
    assert values["interest_bearing_liabilities_current"] == \
        5_000_000_000
    assert values["interest_bearing_liabilities_noncurrent"] == \
        15_000_000_000


def test_japanese_cache_before_new_items_mapping_is_stale(analysis_db):
    """新項目（#472）追加前の日本基準キャッシュも再抽出が必要。

    拡張タグ対応（#437）のときは日本基準だけの旧キャッシュを
    無効化しなかったが、#472の新項目は日本基準・IFRSの両方に
    及ぶため、版の古いキャッシュは基準によらず stale にする。
    """
    module = _require_financials_module()
    _seed_document(analysis_db)
    module.ensure_financial_schema(analysis_db)
    old_values = {key: value for key, value in CURRENT_VALUES.items()
                  if key not in ("total_assets", "basic_eps",
                                 "diluted_eps", "issued_shares")}
    _seed_series_with_standard(analysis_db, "japanese", old_values)
    _seed_legacy_extraction(analysis_db, "ok", ["S100TEST1"])
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "stale"
    assert result["reason"]
