"""Issue #585: EDINET抽出項目追加と指標の一般定義化（第二弾）。

仕様（合意済み）:

1. EDINET抽出項目にその他包括利益累計額相当と自己株式数を追加する。
   - ``valuation_and_translation_adjustments`` 評価・換算差額等（円）。
     日本基準 ``jppfs_cor:ValuationAndTranslationAdjustments``
     （時点コンテキスト、連結・単体は書類の基準に従う）。
     日本基準の自己資本は株主資本＋評価・換算差額等。
   - IFRSは親会社帰属持分（現行 ``shareholders_equity``）に
     その他の資本の構成要素が既に含まれるため、評価・換算差額等は
     抽出せず（行なし）、足さない（二重計上回避）。同居する単体
     （日本基準）の行も拾わない。
   - ``treasury_shares`` 自己株式数（株）。
     ``jpcrp_cor:TotalNumberOfSharesHeldTreasurySharesEtc`` の
     メンバーなし合計行のみ（単位 shares、時点コンテキスト）。
     所有者別行も同タグのため、メンバー付き行は拾わない。
     会計基準によらず同じタグで、発行済株式総数と同じく
     連結期間でも拾う。
2. PBR・自己資本比率・ROE・時価総額は一般的な定義で計算し、
   J-Quants依存は予想系（配当予想・業績予想）だけにする。
   計算入力はEDINET財務系列キャッシュ（解析用DB）の直近年度と
   最新終値。日次スナップショット保存値が画面・AI文脈の正である
   形（#584）は維持し、保存値の計算元だけをEDINETへ替える。
   - 自己資本: 日本基準は株主資本＋評価・換算差額等、IFRSは
     親会社帰属持分そのまま。
   - 自己資本比率 = 自己資本 ÷ 総資産 × 100（%値）。
   - BPS = 自己資本 ÷（発行済株式総数 − 自己株式数）、
     PBR = 最新終値 ÷ BPS。
   - 時価総額（百万円）= 最新終値 ×（発行済株式総数 − 自己株式数）
     ÷ 1,000,000。
   - ROE = 親会社株主に帰属する純利益 ÷ 期末自己資本 × 100
     （%値、期末ベースは既存の型と揃える）。
   - 根拠開示日は使った年度の書類提出日を項目ごとに保持する。
   - 入力が欠ける項目は空欄（NULL上書き）で、欠けた入力を0と
     みなさない（自己株式数0は値として計算する）。J-Quants財務
     サマリーの実績項目（BPS・EqAR・ROE・ShOutFY・TrShFY等）では
     補わない。配当予想の反映は従来どおりJ-Quants。
3. 項目定義に基準分岐を明記し、表示・文脈でもIFRSであることが
   分かるようにする。補足テキスト（自己資本の定義・IFRS分岐）は
   銘柄詳細とAI文脈だけに付け、購入候補一覧とデータ更新画面には
   付けない（出典の訂正自体は全画面で行う）。
4. 全銘柄の再抽出を伴う。対応表の版を上げ、版6以前のキャッシュは
   日本基準・IFRSとも stale にして、再抽出で新項目が埋まる。

フィクスチャの数値は架空。J-Quants側にはEDINET計算値と食い違う
実績項目を置き、使われていないことを値で区別できるようにする。
実時刻・実ネットワークには依存しない。
"""
import asyncio
import re
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.core.ai_context_indicators import build_indicator_section
from app.edinet_financial_csv import parse_financial_csv
from conftest import DB_AVAILABLE, use_real_resolve_stock_info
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
    _require_tool_module,
    _seed_document,
    _zip_bytes,
)
from test_edinet_financials_ifrs_437 import (
    IFRS_PRIOR_VALUES,
    IFRS_VALUES,
    _ifrs_rows,
)
from test_jquants_487 import _row
from test_jquants_indicators_502 import _seed_master

REPO_ROOT = Path(__file__).resolve().parents[1]
OCI_KEY = "valuation_and_translation_adjustments"
TREASURY_KEY = "treasury_shares"
OCI_ELEMENT = "jppfs_cor:ValuationAndTranslationAdjustments"
TREASURY_ELEMENT = (
    "jpcrp_cor:TotalNumberOfSharesHeldTreasurySharesEtc")

# 日本基準の合成値。自己資本 = 40,000 + 10,000 = 50,000百万円。
JP_OCI = 10_000_000_000
JP_OCI_PRIOR = 9_000_000_000
JP_TREASURY = 2_000_000
JP_TREASURY_PRIOR = 1_800_000
# IFRSの合成値。親会社帰属持分60,000百万円がそのまま自己資本。
IFRS_TREASURY = 2_000_000
IFRS_TREASURY_PRIOR = 1_900_000


def _parse(rows):
    return parse_financial_csv(_financial_csv_bytes(rows))


def _new_item_rows(*, oci=JP_OCI, oci_prior=JP_OCI_PRIOR,
                   treasury=JP_TREASURY,
                   treasury_prior=JP_TREASURY_PRIOR,
                   suffix="", basis="連結", interim=False,
                   owner_rows=True):
    """新項目2件のCSV行（当期・前期）。None は行自体を出さない。"""
    contexts = (
        ("InterimInstant", "Prior1InterimInstant", "当中間期", "前中間期")
        if interim else
        ("CurrentYearInstant", "Prior1YearInstant", "当期", "前期"))
    rows = []
    for value, ctx, rel in ((oci, contexts[0], contexts[2]),
                            (oci_prior, contexts[1], contexts[3])):
        if value is not None:
            rows.append(_csv_row(
                OCI_ELEMENT, ctx + suffix,
                "－" if value == "dash" else value,
                basis=basis, relative=rel, kind="時点"))
    for value, ctx, rel in ((treasury, contexts[0], contexts[2]),
                            (treasury_prior, contexts[1], contexts[3])):
        if value is None:
            continue
        rows.append(_csv_row(
            TREASURY_ELEMENT, ctx,
            "－" if value == "dash" else value,
            basis="その他", relative=rel, kind="時点", unit="shares"))
        if owner_rows:
            # 所有者別行（同タグ・メンバー付き）は合計ではない。
            rows.append(_csv_row(
                TREASURY_ELEMENT,
                ctx + "_No1TreasurySharesMember", 1_200_000,
                basis="その他", relative=rel, kind="時点",
                unit="shares"))
            rows.append(_csv_row(
                TREASURY_ELEMENT,
                ctx + "_No2TreasurySharesMember", 800_000,
                basis="その他", relative=rel, kind="時点",
                unit="shares"))
    return rows


# ------------------------------------------------- 抽出: 日本基準

def test_parse_japanese_new_items_current_and_prior():
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _new_item_rows()
    result = _parse(rows)
    assert result["accounting_standard"] == "japanese"
    assert result["current"][OCI_KEY] == JP_OCI
    assert result["prior"][OCI_KEY] == JP_OCI_PRIOR
    # メンバーなし合計行だけを拾い、所有者別行で上書きしない。
    assert result["current"][TREASURY_KEY] == JP_TREASURY
    assert result["prior"][TREASURY_KEY] == JP_TREASURY_PRIOR
    for key in (OCI_KEY, TREASURY_KEY):
        assert key not in result["absent_items"], key
        assert key not in result["prior_absent_items"], key


def test_parse_japanese_non_consolidated_new_items():
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES, basis="個別")
    rows += _new_item_rows(suffix="_NonConsolidatedMember", basis="個別")
    result = _parse(rows)
    assert result["basis"] == "non_consolidated"
    assert result["current"][OCI_KEY] == JP_OCI
    assert result["current"][TREASURY_KEY] == JP_TREASURY


def test_parse_new_items_absent_and_dash_and_wrong_unit():
    # 行が無ければ行なし（absent）。「－」は行ありのNone。
    result = _parse(_annual_rows(CURRENT_VALUES))
    for key in (OCI_KEY, TREASURY_KEY):
        assert result["current"][key] is None, key
        assert key in result["absent_items"], key

    rows = _annual_rows(CURRENT_VALUES)
    rows += _new_item_rows(oci="dash", oci_prior=None,
                           treasury="dash", treasury_prior=None)
    # 単位が合わない行は拾わない。
    rows += [
        _csv_row(OCI_ELEMENT, "CurrentYearInstant", 777,
                 kind="時点", unit="shares"),
        _csv_row(TREASURY_ELEMENT, "CurrentYearInstant", 888,
                 basis="その他", kind="時点", unit="JPY"),
    ]
    result = _parse(rows)
    assert result["current"][OCI_KEY] is None
    assert OCI_KEY not in result["absent_items"]
    assert result["current"][TREASURY_KEY] is None
    assert TREASURY_KEY not in result["absent_items"]


def test_parse_japanese_interim_new_items():
    rows = _interim_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _new_item_rows(interim=True)
    result = _parse(rows)
    assert result["current"][OCI_KEY] == JP_OCI
    assert result["current"][TREASURY_KEY] == JP_TREASURY
    assert result["prior"][TREASURY_KEY] == JP_TREASURY_PRIOR


# ------------------------------------------------- 抽出: IFRS

def test_parse_ifrs_treasury_only_and_no_oci():
    rows = _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES)
    rows += _new_item_rows(
        oci=None, oci_prior=None, treasury=IFRS_TREASURY,
        treasury_prior=IFRS_TREASURY_PRIOR)
    # 同居する単体（日本基準）の評価・換算差額等は拾わない。
    rows.append(_csv_row(
        OCI_ELEMENT, "CurrentYearInstant_NonConsolidatedMember",
        JP_OCI, basis="個別", kind="時点"))
    result = _parse(rows)
    assert result["accounting_standard"] == "ifrs"
    assert result["current"][TREASURY_KEY] == IFRS_TREASURY
    assert result["prior"][TREASURY_KEY] == IFRS_TREASURY_PRIOR
    # IFRSでは評価・換算差額等を持たない（行なし）。
    assert result["current"][OCI_KEY] is None
    assert OCI_KEY in result["absent_items"]
    assert result["current"]["shareholders_equity"] == \
        IFRS_VALUES["shareholders_equity"]


def test_parse_ifrs_interim_treasury():
    rows = _ifrs_rows(
        IFRS_VALUES, IFRS_PRIOR_VALUES, interim=True,
        dei_kwargs={"start": "2026-04-01", "period_end": "2026-09-30",
                    "period_type": "HY",
                    "previous_start": "2025-04-01",
                    "comparative_end": "2025-09-30"})
    rows += _new_item_rows(
        oci=None, oci_prior=None, treasury=IFRS_TREASURY,
        treasury_prior=IFRS_TREASURY_PRIOR, interim=True)
    result = _parse(rows)
    assert result["current"][TREASURY_KEY] == IFRS_TREASURY
    assert OCI_KEY in result["absent_items"]


# ------------------------------------------------- 財務系列の整形

def _series(standard="japanese", values=None, absent=()):
    base = {
        "net_sales": 98_765_000_000,
        "shareholders_equity": 40_000_000_000,
        "total_assets": 125_000_000_000,
        "issued_shares": 10_000_000,
        OCI_KEY: JP_OCI,
        TREASURY_KEY: JP_TREASURY,
    }
    if values:
        base.update(values)
    return {
        "stock_code": "9999",
        "annual": [{
            "period_start": date(2025, 4, 1),
            "period_end": date(2026, 3, 31),
            "basis": "consolidated",
            "accounting_standard": standard,
            "values": base,
            "absent_items": list(absent),
            "source": {"doc_id": "S100TEST",
                       "doc_description": "有価証券報告書",
                       "submit_datetime": datetime(
                           2026, 6, 25, tzinfo=timezone.utc)},
        }],
        "interim": None,
    }


def _table_row(text, label_part):
    for line in text.splitlines():
        if line.startswith("|") and label_part in line:
            return line
    return None


def test_format_japanese_new_items():
    tool = _require_tool_module()
    text = tool.format_financial_series(_series())
    oci = _table_row(text, "評価・換算差額等")
    assert oci is not None and "10,000" in oci, text  # 百万円
    treasury = _table_row(text, "自己株式数")
    assert treasury is not None and "2,000,000" in treasury, text
    # 自己株式数は株のまま（百万円に割らない）で単位が分かる。
    assert "株" in treasury or "自己株式数" in text.split("単位")[0]


def test_format_ifrs_no_oci_row_and_treasury_shown():
    tool = _require_tool_module()
    text = tool.format_financial_series(_series(
        standard="ifrs",
        values={"shareholders_equity": 60_000_000_000,
                OCI_KEY: None, TREASURY_KEY: IFRS_TREASURY},
        absent=(OCI_KEY,)))
    # IFRS期間では評価・換算差額等の行を出さない（二重計上回避）。
    assert _table_row(text, "評価・換算差額等") is None, text
    treasury = _table_row(text, "自己株式数")
    assert treasury is not None and "2,000,000" in treasury, text
    # 親会社帰属持分であることとIFRSであることが分かる。
    assert "親会社" in text and "IFRS" in text, text


def test_format_old_cache_missing_new_keys():
    tool = _require_tool_module()
    result = _series()
    for key in (OCI_KEY, TREASURY_KEY):
        result["annual"][0]["values"].pop(key)
    text = tool.format_financial_series(result)
    assert "行なし" in _table_row(text, "評価・換算差額等")
    assert "行なし" in _table_row(text, "自己株式数")


# ------------------------------------------------- 既存キャッシュ再抽出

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
    from app import edinet_financials
    http = _FakeDocumentHttp()
    events = []

    async def fake_sleep(seconds):
        pass

    monkeypatch.setattr(edinet_financials, "httpx", http.namespace())
    monkeypatch.setattr(
        edinet_financials, "emit_event",
        lambda event, severity="INFO", **attrs: events.append(
            {"event": event, "severity": severity,
             "attributes": dict(attrs)}))
    monkeypatch.delenv("EDINET_API_KEY", raising=False)
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    return SimpleNamespace(http=http, events=events, sleep=fake_sleep)


def _seed_old_cache(conn, standard, values, *, mapping_version=6):
    conn.execute(
        "INSERT INTO edinet_financial_series"
        "(stock_code, period_kind, period_start, period_end, basis,"
        " accounting_standard, values, absent_items, source_doc_id,"
        " source_doc_description, source_submit_datetime)"
        " VALUES (%s, 'annual', %s, %s, 'consolidated', %s, %s, %s,"
        " 'S100TEST1', '有価証券報告書－第100期', %s)",
        ("9999", date(2025, 4, 1), date(2026, 3, 31), standard,
         Jsonb(values), Jsonb([]), datetime(2026, 6, 25, 15, 0)))
    conn.execute(
        "INSERT INTO edinet_financial_extractions"
        "(stock_code, status, reason, source_doc_ids, mapping_version)"
        " VALUES (%s, 'ok', NULL, %s, %s)",
        ("9999", Jsonb(["S100TEST1"]), mapping_version))
    conn.commit()


def test_mapping_version_bumped():
    from app.edinet_financial_items import EXTRACTION_MAPPING_VERSION
    assert EXTRACTION_MAPPING_VERSION > 6


@pytest.mark.parametrize("standard", ["japanese", "ifrs"])
def test_cache_before_new_items_is_stale_and_reextracts(
        analysis_db, financial_env, standard):
    module = _require_financials_module()
    if standard == "japanese":
        rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
        rows += _new_item_rows()
        old_values = dict(CURRENT_VALUES)
        expected = {OCI_KEY: JP_OCI, TREASURY_KEY: JP_TREASURY}
    else:
        rows = _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES)
        rows += _new_item_rows(
            oci=None, oci_prior=None, treasury=IFRS_TREASURY,
            treasury_prior=IFRS_TREASURY_PRIOR)
        old_values = dict(IFRS_VALUES)
        expected = {TREASURY_KEY: IFRS_TREASURY}
    _seed_document(analysis_db, "S100TEST1")
    financial_env.http.responses["S100TEST1"] = _FakeResponse(
        content=_zip_bytes(_financial_csv_bytes(rows)))
    module.ensure_financial_schema(analysis_db)
    _seed_old_cache(analysis_db, standard, old_values)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "stale", result
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok", result
    values = result["annual"][-1]["values"]
    for key, value in expected.items():
        assert values[key] == value, key
    if standard == "ifrs":
        assert OCI_KEY in result["annual"][-1]["absent_items"]
    row = analysis_db.execute(
        "SELECT mapping_version FROM edinet_financial_extractions"
        " WHERE stock_code = '9999'").fetchone()
    assert row["mapping_version"] > 6


# ------------------------------------------------- 指標計算と反映

# EDINET直近年度（日本基準）。自己資本50,000百万円、総資産
# 125,000百万円、純利益5,000百万円、発行済10,000,000株、
# 自己株式2,000,000株。終値1,000円で PBR 0.16倍・自己資本比率
# 40%・ROE 10%・時価総額8,000百万円。
JP_PERIOD_VALUES = {
    "shareholders_equity": 40_000_000_000,
    OCI_KEY: JP_OCI,
    "total_assets": 125_000_000_000,
    "profit_attributable_to_owners": 5_000_000_000,
    "issued_shares": 10_000_000,
    TREASURY_KEY: JP_TREASURY,
    "net_sales": 98_765_000_000,
}
# IFRS直近年度。親会社帰属持分60,000百万円が自己資本、総資産
# 150,000百万円、純利益6,000百万円、発行済12,000,000株、
# 自己株式2,000,000株。終値1,000円で自己資本比率40%・ROE 10%・
# 時価総額10,000百万円・PBR 1/6倍。
IFRS_PERIOD_VALUES = {
    "shareholders_equity": 60_000_000_000,
    "total_assets": 150_000_000_000,
    "profit_attributable_to_owners": 6_000_000_000,
    "issued_shares": 12_000_000,
    TREASURY_KEY: IFRS_TREASURY,
    "net_sales": 98_765_000_000,
}
SUBMIT_DATE = date(2026, 6, 25)


def _seed_edinet_period(db, code="9999", *, standard="japanese",
                        values=None, absent=(), period_end="2026-03-31",
                        submit="2026-06-25 15:00:00+09"):
    from app.edinet_financials import ensure_financial_schema
    ensure_financial_schema(db)
    merged = dict(JP_PERIOD_VALUES if standard == "japanese"
                  else IFRS_PERIOD_VALUES)
    if values:
        merged.update(values)
    for key in absent:
        merged.pop(key, None)
    db.execute(
        "INSERT INTO edinet_financial_series"
        "(stock_code, period_kind, period_start, period_end, basis,"
        " accounting_standard, values, absent_items, source_doc_id,"
        " source_doc_description, source_submit_datetime)"
        " VALUES (%s, 'annual', '2025-04-01', %s, 'consolidated',"
        " %s, %s, %s, 'S100TEST1', '有価証券報告書', %s)"
        " ON CONFLICT (stock_code, period_kind, period_end)"
        " DO UPDATE SET values = EXCLUDED.values,"
        " absent_items = EXCLUDED.absent_items,"
        " accounting_standard = EXCLUDED.accounting_standard",
        (code, period_end, standard, Jsonb(merged),
         Jsonb(list(absent)), submit))
    db.commit()


def _seed_stock(db, code="9999", *, close=1000):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, %s, '東証') ON CONFLICT (code) DO NOTHING",
        (code, f"銘柄{code}"))
    db.execute(
        "INSERT INTO candidates(code) VALUES (%s)"
        " ON CONFLICT (code) DO NOTHING", (code,))
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, pbr, equity_ratio, market_cap_m, roe)"
        " VALUES (%s, '2026-12-17', %s, 900, 9.9, 88.8, 777777, 66.6)",
        (code, close))
    db.commit()


def _seed_jquants_actuals_and_forecast(db, code="9999"):
    """EDINET計算値と食い違う実績項目＋配当予想を置く。"""
    from app.jquants_fins import (
        ensure_jquants_schema, parse_fins_payload, store_rows)
    ensure_jquants_schema(db)
    row = _row(
        disc_no="202609240001", code=f"{code}0",
        disc_date="2026-09-24", DiscTime="15:45:00",
        CurPerType="FY", BPS="550", EqAR="0.425",
        Eq="42500000000", TA="100000000000",
        ShOutFY="10000000", TrShFY="1000000", ROE="0.054",
        FDivAnn="50", FDivFY="", NxFDivAnn="", NxFDivFY="",
        FEPS="100")
    store_rows(db, parse_fins_payload({"data": [row]}))
    db.commit()


def _apply(db):
    from app.jquants_apply import apply_jquants_updates
    result = apply_jquants_updates(db, db)
    assert result["ng"] == 0, result
    return result


def _snap(db, code="9999"):
    return db.execute(
        "SELECT * FROM daily_snapshots WHERE code = %s"
        " ORDER BY snap_date DESC LIMIT 1", (code,)).fetchone()


def _assert_indicators(snap, pbr, equity, cap, roe, disc=SUBMIT_DATE):
    for key, date_key, expected in (
            ("pbr", "pbr_disc_date", pbr),
            ("equity_ratio", "equity_ratio_disc_date", equity),
            ("market_cap_m", "market_cap_disc_date", cap),
            ("roe", "roe_disc_date", roe)):
        if expected is None:
            assert snap[key] is None, (key, snap[key])
            assert snap[date_key] is None, key
        else:
            assert snap[key] is not None, (key, snap[key])
            assert float(snap[key]) == pytest.approx(expected), key
            assert snap[date_key] == disc, key


def test_apply_japanese_indicators_from_edinet_not_jquants(db):
    _seed_stock(db)
    _seed_edinet_period(db)
    _seed_jquants_actuals_and_forecast(db)
    _apply(db)
    snap = _snap(db)
    _assert_indicators(snap, 0.16, 40.0, 8000, 10.0)
    # 配当予想は従来どおりJ-Quantsから反映される。
    assert float(snap["dividend_forecast"]) == pytest.approx(50)


def test_apply_ifrs_indicators_do_not_add_oci(db):
    _seed_stock(db)
    # 評価・換算差額等が値として残っていてもIFRSでは足さない。
    _seed_edinet_period(
        db, standard="ifrs", values={OCI_KEY: JP_OCI},
        absent=())
    _seed_jquants_actuals_and_forecast(db)
    _apply(db)
    _assert_indicators(_snap(db), 1 / 6, 40.0, 10000, 10.0)


def test_apply_without_edinet_cache_clears_indicators(db):
    # J-Quants実績項目があっても補わず、古い値をNULLへ上書きする。
    _seed_stock(db)
    _seed_jquants_actuals_and_forecast(db)
    _apply(db)
    _assert_indicators(_snap(db), None, None, None, None, disc=None)


@pytest.mark.parametrize("absent,expected", [
    # 自己株式数が無ければPBR・時価総額だけ空欄（0とみなさない）。
    ((TREASURY_KEY,), (None, 40.0, None, 10.0)),
    # 評価・換算差額等が無ければ自己資本を使う指標が空欄。
    ((OCI_KEY,), (None, None, 8000, None)),
    # 発行済株式総数が無ければPBR・時価総額だけ空欄。
    (("issued_shares",), (None, 40.0, None, 10.0)),
    # 総資産が無ければ自己資本比率だけ空欄。
    (("total_assets",), (0.16, None, 8000, 10.0)),
    # 純利益が無ければROEだけ空欄。
    (("profit_attributable_to_owners",), (0.16, 40.0, 8000, None)),
])
def test_apply_missing_inputs_blank_only_affected(db, absent, expected):
    _seed_stock(db)
    _seed_edinet_period(db, absent=absent)
    _seed_jquants_actuals_and_forecast(db)
    _apply(db)
    _assert_indicators(_snap(db), *expected)


def test_apply_treasury_zero_is_a_value(db):
    _seed_stock(db)
    _seed_edinet_period(db, values={TREASURY_KEY: 0})
    _apply(db)
    # BPS = 50,000百万円 ÷ 10,000,000株 = 5,000円、PBR 0.2倍。
    _assert_indicators(_snap(db), 0.2, 40.0, 10000, 10.0)


def test_apply_without_close_keeps_equity_and_roe(db):
    _seed_stock(db, close=None)
    _seed_edinet_period(db)
    _apply(db)
    _assert_indicators(_snap(db), None, 40.0, None, 10.0)


def test_apply_nonpositive_equity(db):
    _seed_stock(db)
    # 自己資本 = -10,000 + 5,000 = -5,000百万円（債務超過）。
    _seed_edinet_period(db, values={
        "shareholders_equity": -10_000_000_000,
        OCI_KEY: 5_000_000_000})
    _apply(db)
    # 自己資本比率は負値、PBR・ROEは意味が無いため空欄。
    _assert_indicators(_snap(db), None, -4.0, 8000, None)


def test_apply_uses_latest_annual_period(db):
    _seed_stock(db)
    _seed_edinet_period(
        db, period_end="2025-03-31", submit="2025-06-25 15:00:00+09",
        values={"shareholders_equity": 10_000_000_000, OCI_KEY: 0})
    _seed_edinet_period(db)
    _apply(db)
    _assert_indicators(_snap(db), 0.16, 40.0, 8000, 10.0)


def _conn(db):
    class _Ctx:
        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False
    return _Ctx()


def test_resolve_fields_include_edinet_indicators(db, monkeypatch):
    from app import stock_resolve
    _seed_master(db)
    _seed_edinet_period(db)
    _seed_jquants_actuals_and_forecast(db)
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('9999', '2026-12-17', 1000, 900)")
    db.commit()
    monkeypatch.setattr(stock_resolve, "_analysis_db", lambda: _conn(db))
    monkeypatch.setattr(stock_resolve, "_main_db", lambda: _conn(db))
    use_real_resolve_stock_info(monkeypatch)
    _market, _name, price, fields = asyncio.run(
        stock_resolve.resolve_stock_info("9999", allow_no_price=True))
    assert price == 1000.0
    assert fields["PBR（実績）"] == pytest.approx(0.16)
    assert fields["自己資本比率（実績）"] == pytest.approx(40.0)
    assert fields["時価総額"] == pytest.approx(8000)
    assert fields["ROE（実績）"] == pytest.approx(10.0)
    for key in ("PBR開示日", "自己資本比率開示日", "時価総額開示日",
                "ROE開示日"):
        assert fields[key] == SUBMIT_DATE, key
    # 配当予想はJ-Quantsのまま。
    assert fields["1株配当（会社予想）"] == pytest.approx(50)


# ------------------------------------------------- AI文脈

SAVED = {
    "pbr": 0.16, "pbr_disc_date": SUBMIT_DATE,
    "equity_ratio": 40.0, "equity_ratio_disc_date": SUBMIT_DATE,
    "market_cap_m": 8000, "market_cap_disc_date": SUBMIT_DATE,
    "roe": 10.0, "roe_disc_date": SUBMIT_DATE,
}
PRICE = {"value": 1000, "as_of": date(2026, 12, 11),
         "source": "現在値（株式相場表の終値）"}
DIVIDEND = {"value": 50, "source": "最新開示の配当予想（J-Quants）"}


def _annual(standard="japanese"):
    values = dict(JP_PERIOD_VALUES if standard == "japanese"
                  else IFRS_PERIOD_VALUES)
    values.update({"operating_income": 7_654_000_000,
                   "basic_eps": 100})
    return [{
        "period_start": date(2025, 4, 1),
        "period_end": date(2026, 3, 31),
        "basis": "consolidated",
        "accounting_standard": standard,
        "values": values,
        "absent_items": [OCI_KEY] if standard == "ifrs" else [],
        "source": {"doc_id": "S100TEST",
                   "doc_description": "有価証券報告書",
                   "submit_datetime": datetime(
                       2026, 6, 25, tzinfo=timezone.utc)},
    }]


def _line(section, prefix):
    for line in section.splitlines():
        if line.startswith(prefix):
            return line
    raise AssertionError(f"「{prefix}」の行がありません:\n{section}")


@pytest.mark.parametrize("standard,words", [
    ("japanese", ("株主資本", "評価・換算差額等")),
    ("ifrs", ("IFRS", "親会社", "その他の資本の構成要素")),
])
def test_ai_context_saved_indicators_edinet_source_and_definition(
        standard, words):
    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(standard), saved_indicators=SAVED)
    for prefix in ("- PBR:", "- 自己資本比率:", "- ROE:",
                   "- 時価総額:", "- P/S"):
        line = _line(section, prefix)
        assert "EDINET" in line, line
        assert "J-Quants財務サマリー" not in line, line
        assert "12週間遅延" not in line, line
        assert SUBMIT_DATE.isoformat() in line, line
    # 自己資本の定義と基準分岐が文脈で分かる（補足はAI文脈に付く）。
    equity_lines = (_line(section, "- PBR:")
                    + _line(section, "- 自己資本比率:")
                    + _line(section, "- ROE:"))
    for word in words:
        assert word in equity_lines, equity_lines
    assert "自己株式を除く" in _line(section, "- 時価総額:")


def test_ai_context_missing_saved_indicators_reason_is_edinet():
    section = build_indicator_section(
        PRICE, DIVIDEND, _annual(), saved_indicators=None)
    for prefix in ("- PBR:", "- 自己資本比率:", "- ROE:",
                   "- 時価総額:"):
        line = _line(section, prefix)
        assert "不足" in line, line
        assert "EDINET" in line, line
        assert "J-Quants" not in line, line
        # EDINETが計算元になるため「再計算はしません」とは言わない。
        assert "再計算はしません" not in line, line


# ------------------------------------------------- 画面の補足の範囲

def _seed_page_stock(db):
    _seed_stock(db)
    db.execute(
        "UPDATE daily_snapshots SET pbr = 0.16, equity_ratio = 40,"
        " market_cap_m = 8000, roe = 10,"
        " pbr_disc_date = %s, equity_ratio_disc_date = %s,"
        " market_cap_disc_date = %s, roe_disc_date = %s"
        " WHERE code = '9999'",
        (SUBMIT_DATE, SUBMIT_DATE, SUBMIT_DATE, SUBMIT_DATE))
    db.commit()


def test_stock_detail_indicator_note_edinet_with_ifrs_definition(
        client, db):
    _seed_page_stock(db)
    page = client.get("/stocks/9999")
    assert page.status_code == 200, page.text[:400]
    text = re.sub(r"<[^>]+>", " ", page.text)
    # 指標の補足（銘柄詳細だけ）に定義とIFRS分岐がある。
    note = text[text.index("PBR・自己資本比率・時価総額"):]
    note = note[:600]
    assert "EDINET" in note, note
    assert "評価・換算差額等" in note, note
    assert "IFRS" in note and "親会社" in note, note
    assert "自己株式を除く" in note, note
    assert "J-Quants財務サマリー" not in note, note
    assert "12週間遅延" not in note, note


@pytest.mark.parametrize("path", ["/candidates", "/data"])
def test_candidates_and_data_pages_have_no_ifrs_supplement(
        client, db, path):
    _seed_page_stock(db)
    page = client.get(path)
    assert page.status_code == 200, page.text[:400]
    # 補足テキストは付けない。出典の訂正は行う（候補画面）。
    assert "評価・換算差額等" not in page.text
    assert "その他の資本の構成要素" not in page.text
    if path == "/candidates":
        assert "PBR・自己資本比率はJ-Quants" not in page.text
        assert "ROEは財務サマリーの通期ROE" not in page.text


# ------------------------------------------------- 文書の追随

def test_docs_follow_edinet_indicator_definitions():
    sources = (REPO_ROOT / "docs" / "data-sources.md").read_text(
        encoding="utf-8")
    row = next(line for line in sources.splitlines()
               if line.startswith("| PBR・自己資本比率・時価総額・ROE"))
    assert "EDINET" in row, row
    assert "評価・換算差額等" in row, row
    assert "IFRS" in row and "親会社" in row, row
    assert "自己株式数" in row, row
    assert "J-Quants API" not in row, row

    detail = (REPO_ROOT / "docs" / "screens"
              / "stock-detail.md").read_text(encoding="utf-8")
    assert "EDINET" in detail and "評価・換算差額等" in detail
    assert "IFRS" in detail
    candidates = (REPO_ROOT / "docs" / "screens"
                  / "candidates.md").read_text(encoding="utf-8")
    assert "J-Quants財務サマリーから計算" not in candidates
    assert "通期ROE" not in candidates
