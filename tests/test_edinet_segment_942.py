"""Issue #942: セグメント構成（外部顧客向け売上高）を蓄積する。

仕様（Issue #942 本文。2026-12-31に最新有報の標本で実物確認）:

- 既存の財務系列抽出ジョブが取得する同じ書類CSV（追加取得
  ゼロ）から、セグメント別の外部顧客向け売上高を抽出する。
  日本基準は ``jpcrp_cor:RevenuesFromExternalCustomers``、IFRSは
  ``jpigp_cor:RevenueFromExternalCustomersIFRS``／
  ``jpigp_cor:SalesToExternalCustomersIFRS``（この優先順）。
- ``parse_financial_csv`` の結果に ``segment_sales`` を足す。形は
  ``{"current": 期間分, "prior": 期間分}`` で、期間分は
  ``{"total_external_sales": int|None, "segments":
  [{"member_key": str, "kind": "reportable"|"other"|"reconciling",
  "external_sales": int|None}]}``。並びは書類の行順。
  メンバーキーは会社拡張接頭辞（jpcrp030000-asr_E99999-000 等）
  を除いたもの。報告セグメント計・合計の小計メンバーは保持
  しない。その他（OperatingSegmentsNotIncluded...Member）と
  調整額（ReconcilingItemsMember）は種別を分けて保持する。
  行があって値が「－」のセグメントは external_sales=None で
  残す。セグメント開示が無い期間は segments=[]・合計None。
- 連結書類では単体（NonConsolidatedMember_ 接頭辞）の
  セグメント行を拾わず、単体書類ではその形（合計は
  NonConsolidatedMember のみ）を拾う。米国基準等で連結・単体が
  決まらない書類では空にする。同一メンバーで値の食い違う
  重複は既存の財務項目と同じく ValueError。
- 保存は ``edinet_financial_series.segment_sales``（jsonb、
  期間分そのもの）。旧キャッシュ行はNULLで、未抽出と
  「開示なし（空）」を区別する。``get_cached_series`` の期間
  dictには、NULLでない場合だけ ``segment_sales`` を入れる
  （dividend_window と同じ扱い）。
- 期間の組み立ては財務項目と同じ優先順（当期を前期より優先し、
  訂正書類に無ければ同じ会計基準の親書類で補う）。セグメントは
  一覧全体を1単位として補う。
- 対応表の版を7から8へ上げ、版7以下の既存キャッシュを stale
  にして再抽出で過去分を埋める。
- 画面表示とAI相談文脈への供給はこのIssueでは行わない。

実時刻・実ネットワークには依存しない。フィクスチャは実物の形
（要素ID・コンテキスト）に沿って合成し、セグメント名と金額は
架空のものにする。
"""
from datetime import date, datetime
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.edinet_financial_csv import parse_financial_csv
from conftest import DB_AVAILABLE
from test_edinet_financials_432 import (
    CURRENT_VALUES,
    PRIOR_VALUES,
    _FakeDocumentHttp,
    _FakeResponse,
    _analysis_test_db_url,
    _annual_rows,
    _csv_row,
    _ensure_analysis_test_db,
    _financial_csv_bytes,
    _interim_rows,
    _request_and_process,
    _require_financials_module,
    _seed_document,
    _zip_bytes,
)
from test_edinet_financials_ifrs_437 import (
    IFRS_PRIOR_VALUES,
    IFRS_VALUES,
    _ifrs_rows,
)

JP_ELEMENT = "jpcrp_cor:RevenuesFromExternalCustomers"
IFRS_ELEMENT = "jpigp_cor:RevenueFromExternalCustomersIFRS"
IFRS_SALES_ELEMENT = "jpigp_cor:SalesToExternalCustomersIFRS"
OTHER_MEMBER = (
    "OperatingSegmentsNotIncludedInReportableSegmentsAndOther"
    "RevenueGeneratingBusinessActivitiesMember")
EXT_PREFIX = "jpcrp030000-asr_E99999-000"

EMPTY = {"total_external_sales": None, "segments": []}


def _segment_row(member, value, *, element=JP_ELEMENT,
                 base="CurrentYearDuration", basis="連結",
                 relative="当期"):
    context = base if member is None else f"{base}_{member}"
    return _csv_row(element, context, value, basis=basis,
                    relative=relative)


def _jp_segment_rows(*, base="CurrentYearDuration", relative="当期",
                     alpha=60_000_000_000, beta=30_000_000_000,
                     other=8_000_000_000, reconciling="－",
                     total=98_000_000_000):
    """実物の並び（報告セグメント→小計→その他→合計→調整→連結計）。"""
    rows = [
        _segment_row(f"{EXT_PREFIX}AlphaBusinessReportableSegmentMember",
                     alpha, base=base, relative=relative),
        _segment_row(f"{EXT_PREFIX}BetaBusinessReportableSegmentsMember",
                     beta, base=base, relative=relative),
        _segment_row("ReportableSegmentsMember",
                     alpha + beta if isinstance(beta, int) else alpha,
                     base=base, relative=relative),
        _segment_row(OTHER_MEMBER, other, base=base, relative=relative),
        _segment_row("TotalOfReportableSegmentsAndOthersMember",
                     total, base=base, relative=relative),
        _segment_row("ReconcilingItemsMember", reconciling,
                     base=base, relative=relative),
        _segment_row(None, total, base=base, relative=relative),
    ]
    return rows


def _parse(rows):
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert "segment_sales" in result, (
        "parse_financial_csv の結果に segment_sales がありません")
    return result


def _expected(alpha, beta, other, reconciling, total):
    return {
        "total_external_sales": total,
        "segments": [
            {"member_key": "AlphaBusinessReportableSegmentMember",
             "kind": "reportable", "external_sales": alpha},
            {"member_key": "BetaBusinessReportableSegmentsMember",
             "kind": "reportable", "external_sales": beta},
            {"member_key": OTHER_MEMBER, "kind": "other",
             "external_sales": other},
            {"member_key": "ReconcilingItemsMember",
             "kind": "reconciling", "external_sales": reconciling},
        ],
    }


# ------------------------------------------------------------- 抽出

def test_parse_japanese_segment_sales_current_and_prior():
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _jp_segment_rows()
    rows += _jp_segment_rows(
        base="Prior1YearDuration", relative="前期",
        alpha=55_000_000_000, beta="－", other=7_000_000_000,
        reconciling=1_000_000_000, total=63_000_000_000)
    result = _parse(rows)
    assert result["segment_sales"]["current"] == _expected(
        60_000_000_000, 30_000_000_000, 8_000_000_000, None,
        98_000_000_000)
    assert result["segment_sales"]["prior"] == _expected(
        55_000_000_000, None, 7_000_000_000, 1_000_000_000,
        63_000_000_000)
    # 財務項目の抽出は従来どおり（セグメント行で汚さない）。
    assert result["current"]["net_sales"] == \
        CURRENT_VALUES["net_sales"]


def test_parse_segment_member_without_reportable_suffix():
    """報告セグメントでも接尾辞が単なる Member の書類がある。"""
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += [
        _segment_row(f"{EXT_PREFIX}AlphaMember", 60_000_000_000),
        _segment_row(f"{EXT_PREFIX}BetaMember", 38_000_000_000),
        _segment_row(None, 98_000_000_000),
    ]
    current = _parse(rows)["segment_sales"]["current"]
    assert [s["member_key"] for s in current["segments"]] == [
        "AlphaMember", "BetaMember"]
    assert [s["kind"] for s in current["segments"]] == [
        "reportable", "reportable"]


def test_parse_no_segment_disclosure_is_empty():
    result = _parse(_annual_rows(CURRENT_VALUES, PRIOR_VALUES))
    assert result["segment_sales"] == {
        "current": EMPTY, "prior": EMPTY}


def test_parse_ifrs_segment_sales_and_japanese_rows_ignored():
    rows = _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES)
    rows += [
        _segment_row(f"{EXT_PREFIX}AlphaReportableSegmentMember",
                     60_000_000_000, element=IFRS_ELEMENT,
                     basis="その他"),
        _segment_row(OTHER_MEMBER, 8_000_000_000,
                     element=IFRS_ELEMENT, basis="その他"),
        _segment_row(None, 68_000_000_000, element=IFRS_ELEMENT,
                     basis="その他"),
        # 同居する単体（日本基準）のセグメント行は拾わない。
        _segment_row(
            "NonConsolidatedMember_"
            f"{EXT_PREFIX}AlphaReportableSegmentMember",
            1_000_000_000, basis="個別"),
        _segment_row("NonConsolidatedMember", 1_000_000_000,
                     basis="個別"),
    ]
    current = _parse(rows)["segment_sales"]["current"]
    assert current == {
        "total_external_sales": 68_000_000_000,
        "segments": [
            {"member_key": "AlphaReportableSegmentMember",
             "kind": "reportable",
             "external_sales": 60_000_000_000},
            {"member_key": OTHER_MEMBER, "kind": "other",
             "external_sales": 8_000_000_000},
        ],
    }


def test_parse_ifrs_sales_element_variant():
    """売上高表示のIFRS書類は SalesToExternalCustomersIFRS を使う。"""
    rows = _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES)
    rows += [
        _segment_row(f"{EXT_PREFIX}AlphaReportableSegmentMember",
                     60_000_000_000, element=IFRS_SALES_ELEMENT,
                     basis="その他"),
        _segment_row(None, 60_000_000_000,
                     element=IFRS_SALES_ELEMENT, basis="その他"),
    ]
    current = _parse(rows)["segment_sales"]["current"]
    assert current["total_external_sales"] == 60_000_000_000
    assert len(current["segments"]) == 1


def test_parse_non_consolidated_segment_sales():
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES, basis="個別")
    rows += [
        _segment_row(
            "NonConsolidatedMember_"
            f"{EXT_PREFIX}AlphaReportableSegmentMember",
            60_000_000_000, basis="個別"),
        _segment_row("NonConsolidatedMember", 60_000_000_000,
                     basis="個別"),
    ]
    result = _parse(rows)
    assert result["basis"] == "non_consolidated"
    current = result["segment_sales"]["current"]
    assert current["total_external_sales"] == 60_000_000_000
    assert [s["member_key"] for s in current["segments"]] == [
        "AlphaReportableSegmentMember"]


def test_parse_consolidated_ignores_non_consolidated_segment_rows():
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _jp_segment_rows()
    rows += [
        _segment_row(
            "NonConsolidatedMember_"
            f"{EXT_PREFIX}AlphaBusinessReportableSegmentMember",
            1_000_000_000, basis="個別"),
    ]
    current = _parse(rows)["segment_sales"]["current"]
    assert current["segments"][0]["external_sales"] == \
        60_000_000_000


def test_parse_interim_segment_sales():
    rows = _interim_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _jp_segment_rows(base="InterimDuration",
                             relative="当中間期")
    rows += _jp_segment_rows(base="Prior1InterimDuration",
                             relative="前中間期",
                             alpha=55_000_000_000)
    result = _parse(rows)
    assert result["segment_sales"]["current"]["segments"][0][
        "external_sales"] == 60_000_000_000
    assert result["segment_sales"]["prior"]["segments"][0][
        "external_sales"] == 55_000_000_000


def test_parse_segment_duplicate_conflict_raises():
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _jp_segment_rows()
    rows.append(_segment_row(
        f"{EXT_PREFIX}AlphaBusinessReportableSegmentMember",
        61_000_000_000))
    with pytest.raises(ValueError):
        parse_financial_csv(_financial_csv_bytes(rows))


def test_parse_segment_duplicate_same_value_deduped():
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _jp_segment_rows()
    rows.append(_segment_row(
        f"{EXT_PREFIX}AlphaBusinessReportableSegmentMember",
        60_000_000_000))
    current = _parse(rows)["segment_sales"]["current"]
    assert len(current["segments"]) == 4


# ------------------------------------------------- 解析用テストDB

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
                  "edinet_financial_jobs",
                  "edinet_qualitative_history"):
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


def test_extraction_stores_segment_sales(analysis_db, financial_env):
    module = _require_financials_module()
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _jp_segment_rows()
    rows += _jp_segment_rows(
        base="Prior1YearDuration", relative="前期",
        alpha=55_000_000_000, beta=28_000_000_000,
        other=7_000_000_000, total=90_000_000_000)
    _seed_csv(financial_env, analysis_db, "S100TEST1", rows)
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok", result
    annual = result["annual"]
    assert [p["period_end"] for p in annual] == [
        date(2025, 3, 31), date(2026, 3, 31)]
    assert annual[-1]["segment_sales"] == _expected(
        60_000_000_000, 30_000_000_000, 8_000_000_000, None,
        98_000_000_000)
    # 前期分は同じ有報の前期列から入る。
    assert annual[0]["segment_sales"] == _expected(
        55_000_000_000, 28_000_000_000, 7_000_000_000, None,
        90_000_000_000)
    version = analysis_db.execute(
        "SELECT mapping_version FROM edinet_financial_extractions"
        " WHERE stock_code = '9999'").fetchone()["mapping_version"]
    assert version == 10  # #943で版10へ（#942で版8、#941で版9）


def test_extraction_without_segment_stores_empty(
        analysis_db, financial_env):
    module = _require_financials_module()
    _seed_csv(financial_env, analysis_db, "S100TEST1",
              _annual_rows(CURRENT_VALUES, PRIOR_VALUES))
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok", result
    assert result["annual"][-1]["segment_sales"] == EMPTY


def test_old_cache_is_stale_and_reextraction_fills_segment(
        analysis_db, financial_env):
    module = _require_financials_module()
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _jp_segment_rows()
    _seed_csv(financial_env, analysis_db, "S100TEST1", rows)
    module.ensure_financial_schema(analysis_db)
    # 版7の旧キャッシュ（segment_sales列はNULL）。
    analysis_db.execute(
        "INSERT INTO edinet_financial_series"
        "(stock_code, period_kind, period_start, period_end, basis,"
        " accounting_standard, values, dividend_window, absent_items,"
        " source_doc_id, source_doc_description,"
        " source_submit_datetime)"
        " VALUES ('9999', 'annual', %s, %s, 'consolidated',"
        " 'japanese', %s, %s, %s, 'S100TEST1',"
        " '有価証券報告書－第100期', %s)",
        (date(2025, 4, 1), date(2026, 3, 31),
         Jsonb(CURRENT_VALUES), Jsonb([]), Jsonb([]),
         datetime(2026, 6, 25, 15, 0)))
    analysis_db.execute(
        "INSERT INTO edinet_financial_extractions"
        "(stock_code, status, reason, source_doc_ids, mapping_version)"
        " VALUES ('9999', 'ok', NULL, %s, 7)",
        (Jsonb(["S100TEST1"]),))
    analysis_db.commit()

    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "stale"
    assert "segment_sales" not in result["annual"][-1]

    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok", result
    assert result["annual"][-1]["segment_sales"]["segments"]


def test_annual_segment_prefers_current_over_prior_contribution(
        analysis_db, financial_env):
    """期間のセグメントは、その期間を当期とする有報の分を正とする。"""
    module = _require_financials_module()
    newer = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    newer += _jp_segment_rows()
    newer += _jp_segment_rows(
        base="Prior1YearDuration", relative="前期",
        alpha=1_000_000_000, beta=2_000_000_000,
        other=3_000_000_000, total=6_000_000_000)
    _seed_csv(financial_env, analysis_db, "S100TEST1", newer)
    older = _annual_rows(PRIOR_VALUES, PRIOR_VALUES)
    older += _jp_segment_rows(
        alpha=55_000_000_000, beta=28_000_000_000,
        other=7_000_000_000, total=90_000_000_000)
    _seed_csv(
        financial_env, analysis_db, "S100TEST0", older,
        period_start=date(2024, 4, 1), period_end=date(2025, 3, 31),
        submit_datetime=datetime(2025, 6, 25, 15, 0),
        doc_description="有価証券報告書－第99期")
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok", result
    by_end = {p["period_end"]: p for p in result["annual"]}
    assert by_end[date(2025, 3, 31)]["segment_sales"] == _expected(
        55_000_000_000, 28_000_000_000, 7_000_000_000, None,
        90_000_000_000)


def test_parse_us_gaap_segment_sales_empty():
    from test_edinet_financials_ifrs_437 import _dei_rows
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES, basis="個別")
    rows += _dei_rows("US GAAP")
    rows += _jp_segment_rows()
    result = _parse(rows)
    assert result["segment_sales"] == {
        "current": EMPTY, "prior": EMPTY}


def test_parse_segment_total_only_keeps_total():
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows.append(_segment_row(None, 98_000_000_000))
    current = _parse(rows)["segment_sales"]["current"]
    assert current == {
        "total_external_sales": 98_000_000_000, "segments": []}


def test_parse_segment_non_numeric_value_raises():
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows.append(_segment_row(
        f"{EXT_PREFIX}AlphaReportableSegmentMember", "不明"))
    with pytest.raises(ValueError):
        parse_financial_csv(_financial_csv_bytes(rows))
