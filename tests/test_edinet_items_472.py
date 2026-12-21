"""Issue #472: EDINETで取れる分を足す（EPS・発行済株式総数・総資産）。

仕様の正は Issue #472 の最新コメント「EDINETで取れる分を足す
（2026-12-15、会話で決定）」。相談97の収集で検索の大半を占めた
EPS・発行済株式総数を、有価証券報告書から決定論的に取って文脈の
数値（開示書類の財務系列）として出典・時点付きで渡す。

追加する項目（項目キーと実在する要素ID・単位・コンテキスト）:

- ``basic_eps`` 1株当たり当期純利益（EPS、円）。
  日本基準 ``jpcrp_cor:BasicEarningsLossPerShareSummaryOfBusinessResults``、
  IFRS ``jpcrp_cor:BasicEarningsLossPerShareIFRSSummaryOfBusinessResults``
  （経営指標等）。単位 JPYPerShares、小数（円銭）。
  コンテキストは当期 CurrentYearDuration／前期 Prior1YearDuration
  （中間期は InterimDuration／Prior1InterimDuration）。
  連結行（接尾辞なし）を優先し、単体しか無い会社では単体行
  （_NonConsolidatedMember）を使う（既存の連結優先・混ぜない規則）。
- ``diluted_eps`` 希薄化後1株当たり当期純利益（円）。日本基準
  ``jpcrp_cor:DilutedEarningsPerShareSummaryOfBusinessResults``、
  IFRS ``jpcrp_cor:DilutedEarningsLossPerShareIFRSSummaryOfBusinessResults``。
  単位・コンテキストは basic_eps と同じ。潜在株式が無い会社では
  行が無いか値が「－」になる（0と断定しない）。
- ``issued_shares`` 発行済株式総数（株、自己株式を含む）。
  ``jpcrp_cor:TotalNumberOfIssuedSharesSummaryOfBusinessResults``
  （経営指標等の提出会社＝単体の表）。単位 shares、整数。
  コンテキストは CurrentYearInstant_NonConsolidatedMember
  （中間期は InterimInstant_NonConsolidatedMember、前期・
  前中間期も同様）。会計基準によらずこの単体行が正であり、
  連結の財務項目と同居しても拾う（発行済株式総数は連結・単体の
  区別がないため。これは財務項目を混ぜない規則の例外として
  この項目だけに限る）。IFRS有報でも提出会社の表のこの行を使う。
- ``total_assets`` 総資産（円）。日本基準 ``jppfs_cor:Assets``、
  IFRS ``jpigp_cor:AssetsIFRS``。単位 JPY、時点コンテキスト。
  表示は既存項目と同じ百万円。

表示（format_financial_series）: 既存の項目×期間の表に4行を足す。
総資産は百万円、EPS・希薄化後EPSは円のまま（百万円に割らない）、
発行済株式総数は株のまま桁区切りで出す。行のラベルか注記で
単位（円／株）が分かる形にし、表全体の「単位: 百万円」と
矛盾させない。発行済株式総数は自己株式を含む旨が分かる形にする
（時価総額の計算で自己株式控除後の株数と誤認させないため）。
行が無い項目は「行なし」、値が「－」の項目は「－」と示す
（既存規則）。出典（EDINET・書類名・提出日・対象期間）は既存の
出典行で足りる（同じ書類から取るため）。

既存キャッシュ: 新項目追加前のキャッシュ（対応表の版が現行
より古いもの。現行は版2）は、日本基準・IFRSのどちらでも
確定状態（ok）として返さず stale（再抽出が必要）にする。
古い形式の values（新項目のキー自体が無い）を整形する場合も、
新項目の行は「行なし」として明示し、欠けたまま黙って渡さない
（整形で落ちもしない）。再抽出後は新項目が埋まり、対応表の版が
上がる。

対象外: 配当予想・業績予想・会社IRのPDF（仕様どおり）。
セグメント情報は今回入れない。理由: 書類CSV（type=5）では
セグメント別の値はコンテキストIDの会社拡張メンバー
（例 CurrentYearDuration_AutomobileSegmentMember）でしか
区別できず、セグメント名の日本語ラベルはCSVに無い。報告
セグメント・その他・調整額・地域別・製品別などの次元も
メンバー名だけでは決定的に切り分けられず、既存の平らな
項目キー→値の構造にも収まらない。誤った内訳を文脈に渡す
危険があるため、セグメント別行が連結の値を汚さないことだけを
回帰ガードとして固定し、セグメント抽出自体は別途判断を仰ぐ。

ツール説明・ガイダンスの項目列挙にも EPS・発行済株式総数を
足し、文脈／ツール結果に含まれていることがモデルに分かる形に
する（探し直しを減らす目的のため）。

実時刻・実ネットワークには依存しない。フィクスチャは実物の形
（タグ名・単位・コンテキスト）に沿って合成する。
"""
from datetime import date, datetime
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

import app.core.ai_tools as ai_tools
from app.core import ai_consultation as ac
from app.edinet_financial_csv import parse_financial_csv
from conftest import DB_AVAILABLE
from test_edinet_financials_432 import (
    CURRENT_VALUES,
    EXPECTED_ELEMENTS,
    PRIOR_VALUES,
    SUMMARY_ELEMENTS,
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
    _series_result,
    _zip_bytes,
)
from test_edinet_financials_ifrs_437 import (
    IFRS_PRIOR_VALUES,
    IFRS_VALUES,
    _ifrs_rows,
)

NEW_KEYS = ["basic_eps", "diluted_eps", "issued_shares", "total_assets"]


# ------------------------------------------------- 解析用テストDB
# 432／437と同じ形（fixtureはimportでは登録されないため定義する）。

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


def _parse(rows):
    return parse_financial_csv(_financial_csv_bytes(rows))


# ------------------------------------------------- 抽出: 日本基準

def test_parse_japanese_new_items_current_and_prior():
    result = _parse(_annual_rows(CURRENT_VALUES, PRIOR_VALUES))
    for key in NEW_KEYS:
        assert result["current"][key] == CURRENT_VALUES[key], key
        assert result["prior"][key] == PRIOR_VALUES[key], key
        assert key not in result["absent_items"], key
        assert key not in result["prior_absent_items"], key


def test_parse_consolidated_eps_wins_and_issued_shares_from_individual():
    """連結EPSを単体EPSより優先し、発行済株式総数は単体行から取る。"""
    rows = _annual_rows(CURRENT_VALUES)
    rows.append(_csv_row(
        SUMMARY_ELEMENTS["basic_eps"],
        "CurrentYearDuration_NonConsolidatedMember", "111.11",
        basis="個別", unit="JPYPerShares"))
    rows.append(_csv_row(
        SUMMARY_ELEMENTS["diluted_eps"],
        "CurrentYearDuration_NonConsolidatedMember", "100.10",
        basis="個別", unit="JPYPerShares"))
    result = _parse(rows)
    assert result["basis"] == "consolidated"
    assert result["current"]["basic_eps"] == CURRENT_VALUES["basic_eps"]
    assert result["current"]["diluted_eps"] == \
        CURRENT_VALUES["diluted_eps"]
    # 発行済株式総数は単体の表にしか無いが、連結期間でも拾う。
    assert result["current"]["issued_shares"] == \
        CURRENT_VALUES["issued_shares"]


def test_parse_non_consolidated_only_new_items():
    result = _parse(_annual_rows(
        CURRENT_VALUES, PRIOR_VALUES, basis="個別"))
    assert result["basis"] == "non_consolidated"
    for key in NEW_KEYS:
        assert result["current"][key] == CURRENT_VALUES[key], key


def test_parse_negative_eps_and_diluted_dash():
    values = {**CURRENT_VALUES, "basic_eps": -49.93,
              "diluted_eps": None}
    result = _parse(_annual_rows(values))
    assert result["current"]["basic_eps"] == -49.93
    # 行があって値が「－」は行ありのNone（行なしと区別する）。
    assert result["current"]["diluted_eps"] is None
    assert "diluted_eps" not in result["absent_items"]


def test_parse_missing_new_items_are_absent():
    rows = _annual_rows(CURRENT_VALUES, omit=tuple(NEW_KEYS))
    result = _parse(rows)
    for key in NEW_KEYS:
        assert result["current"][key] is None, key
        assert key in result["absent_items"], key
    # 既存項目は従来どおり取れる。
    assert result["current"]["net_sales"] == \
        CURRENT_VALUES["net_sales"]


def test_parse_new_items_wrong_unit_rows_ignored():
    """単位が合わない行は拾わない（EPSを円、株式数を円等）。"""
    rows = _annual_rows(CURRENT_VALUES, omit=tuple(NEW_KEYS))
    rows += [
        _csv_row(SUMMARY_ELEMENTS["basic_eps"],
                 "CurrentYearDuration", "999.99", unit="JPY"),
        _csv_row(SUMMARY_ELEMENTS["issued_shares"],
                 "CurrentYearInstant_NonConsolidatedMember",
                 99_000_000, basis="個別", kind="時点", unit="JPY"),
        _csv_row(EXPECTED_ELEMENTS["total_assets"],
                 "CurrentYearInstant", "888.88",
                 kind="時点", unit="JPYPerShares"),
    ]
    result = _parse(rows)
    for key in ("basic_eps", "issued_shares", "total_assets"):
        assert result["current"][key] is None, key
        assert key in result["absent_items"], key


@pytest.mark.parametrize("duplicate", [
    CURRENT_VALUES["issued_shares"] + 2_000_000,
    "－",
])
def test_parse_issued_shares_conflicting_duplicate_rejected(duplicate):
    """回帰（PRレビュー要対応）: 発行済株式総数も他項目と同じく、
    同一要素・同一コンテキストで値が食い違う重複行（「－」との
    食い違い含む）は行順で先勝ちにせず抽出を失敗させる。"""
    rows = _annual_rows(CURRENT_VALUES)
    rows.append(_csv_row(
        SUMMARY_ELEMENTS["issued_shares"],
        "CurrentYearInstant_NonConsolidatedMember", duplicate,
        basis="個別", kind="時点", unit="shares"))
    with pytest.raises(ValueError) as excinfo:
        _parse(rows)
    assert "重複" in str(excinfo.value)


def test_parse_issued_shares_identical_duplicate_deduped():
    """同一値の重複行は従来どおり排除して抽出できる。"""
    rows = _annual_rows(CURRENT_VALUES)
    rows.append(_csv_row(
        SUMMARY_ELEMENTS["issued_shares"],
        "CurrentYearInstant_NonConsolidatedMember",
        CURRENT_VALUES["issued_shares"],
        basis="個別", kind="時点", unit="shares"))
    result = _parse(rows)
    assert result["current"]["issued_shares"] == \
        CURRENT_VALUES["issued_shares"]


def test_parse_interim_new_items():
    result = _parse(_interim_rows(CURRENT_VALUES, PRIOR_VALUES))
    for key in NEW_KEYS:
        assert result["current"][key] == CURRENT_VALUES[key], key
        assert result["prior"][key] == PRIOR_VALUES[key], key


def test_parse_segment_member_rows_do_not_pollute_consolidated():
    """セグメント別行で連結の売上高・営業利益・EPSを上書きしない。

    セグメント抽出自体は今回の対象外（モジュール冒頭の理由）。
    これは既存の除外規則の回帰ガード。
    """
    rows = _annual_rows(CURRENT_VALUES)
    rows += [
        _csv_row(EXPECTED_ELEMENTS["net_sales"],
                 "CurrentYearDuration_AutomobileSegmentMember",
                 1_000_000_000),
        _csv_row(EXPECTED_ELEMENTS["operating_income"],
                 "CurrentYearDuration_AutomobileSegmentMember",
                 2_000_000),
        _csv_row(SUMMARY_ELEMENTS["basic_eps"],
                 "CurrentYearDuration_AutomobileSegmentMember",
                 "1.23", unit="JPYPerShares"),
    ]
    result = _parse(rows)
    assert result["current"]["net_sales"] == \
        CURRENT_VALUES["net_sales"]
    assert result["current"]["operating_income"] == \
        CURRENT_VALUES["operating_income"]
    assert result["current"]["basic_eps"] == CURRENT_VALUES["basic_eps"]


# ------------------------------------------------- 抽出: IFRS

def test_parse_ifrs_new_items_and_japanese_individual_eps_trap():
    rows = _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES)
    # 同居する単体（日本基準）の経営指標行は拾わない。
    rows.append(_csv_row(
        SUMMARY_ELEMENTS["basic_eps"],
        "CurrentYearDuration_NonConsolidatedMember", "111.11",
        basis="個別", unit="JPYPerShares"))
    result = _parse(rows)
    assert result["accounting_standard"] == "ifrs"
    for key in NEW_KEYS:
        assert result["current"][key] == IFRS_VALUES[key], key
        assert result["prior"][key] == IFRS_PRIOR_VALUES[key], key
        assert key not in result["absent_items"], key


def test_parse_ifrs_eps_absent_does_not_fall_back_to_japanese_eps():
    """IFRSのEPS行が無ければ単体の日本基準EPSで補わず行なし。"""
    rows = _ifrs_rows(IFRS_VALUES, omit=("basic_eps", "diluted_eps"))
    rows.append(_csv_row(
        SUMMARY_ELEMENTS["basic_eps"],
        "CurrentYearDuration_NonConsolidatedMember", "111.11",
        basis="個別", unit="JPYPerShares"))
    result = _parse(rows)
    assert result["current"]["basic_eps"] is None
    assert "basic_eps" in result["absent_items"]
    assert result["current"]["diluted_eps"] is None
    assert "diluted_eps" in result["absent_items"]
    # 発行済株式総数は提出会社の表の行が正なので取れる。
    assert result["current"]["issued_shares"] == \
        IFRS_VALUES["issued_shares"]


def test_parse_ifrs_interim_new_items():
    rows = _ifrs_rows(
        IFRS_VALUES, IFRS_PRIOR_VALUES, interim=True,
        dei_kwargs={"start": "2026-04-01", "period_end": "2026-09-30",
                    "period_type": "HY",
                    "previous_start": "2025-04-01",
                    "comparative_end": "2025-09-30"})
    result = _parse(rows)
    for key in NEW_KEYS:
        assert result["current"][key] == IFRS_VALUES[key], key


# ------------------------------------------------- 整形（文脈・ツール結果）

def _row(text, label_part):
    for line in text.splitlines():
        if line.startswith("|") and label_part in line:
            return line
    return None


def test_format_new_items_with_units_not_millions():
    tool = _require_tool_module()
    text = tool.format_financial_series(_series_result())
    eps = _row(text, "1株当たり当期純利益")
    assert eps is not None and "543.21" in eps
    diluted = _row(text, "希薄化後")
    assert diluted is not None and "530.12" in diluted
    shares = _row(text, "発行済株式総数")
    assert shares is not None and "10,000,000" in shares
    # 自己株式を含む旨と、円／株の単位が分かる形にする。
    assert "自己株式" in text
    assert "円" in text and "株" in text
    assets = _row(text, "総資産")
    assert assets is not None and "150,000" in assets  # 百万円
    # 出典・時点は既存の出典行で示す。
    assert "EDINET" in text and "2026-03-31" in text


def test_format_new_items_absent_and_dash():
    tool = _require_tool_module()
    result = _series_result()
    values = result["annual"][0]["values"]
    values["basic_eps"] = None
    values["issued_shares"] = None
    values["diluted_eps"] = None
    result["annual"][0]["absent_items"] = ["basic_eps", "issued_shares"]
    text = tool.format_financial_series(result)
    assert "行なし" in _row(text, "1株当たり当期純利益")
    assert "行なし" in _row(text, "発行済株式総数")
    # 行があって値が「－」の希薄化後EPSは横棒（行なしにしない）。
    diluted = _row(text, "希薄化後")
    assert "－" in diluted and "行なし" not in diluted


def test_format_old_cache_values_missing_new_keys():
    """古い形式のvaluesでも落ちず、新項目は行なしと明示する。"""
    tool = _require_tool_module()
    result = _series_result()
    values = result["annual"][0]["values"]
    for key in NEW_KEYS:
        values.pop(key, None)
    result["annual"][0]["absent_items"] = []
    text = tool.format_financial_series(result)
    for label in ("1株当たり当期純利益", "希薄化後",
                  "発行済株式総数", "総資産"):
        row = _row(text, label)
        assert row is not None, label
        assert "行なし" in row, label


def test_tool_description_and_guidance_mention_new_items():
    definitions = {
        d["function"]["name"]: d for d in ai_tools.TOOL_DEFINITIONS}
    description = definitions[
        "get_edinet_financial_series"]["function"]["description"]
    assert "EPS" in description or "1株当たり" in description
    assert "発行済株式総数" in description
    assert "EPS" in ac.TOOL_CARD_GUIDANCE or \
        "1株当たり" in ac.TOOL_CARD_GUIDANCE
    assert "発行済株式総数" in ac.TOOL_CARD_GUIDANCE


# ------------------------------------------------- 既存キャッシュ

def _seed_old_cache(conn, standard, values, *, mapping_version=2):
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


def _old_values(values):
    return {key: value for key, value in values.items()
            if key not in NEW_KEYS}


def test_japanese_cache_before_new_items_is_stale_and_reextracts(
        analysis_db, financial_env):
    module = _require_financials_module()
    tool = _require_tool_module()
    _seed_csv(financial_env, analysis_db, "S100TEST1",
              _annual_rows(CURRENT_VALUES, PRIOR_VALUES))
    module.ensure_financial_schema(analysis_db)
    _seed_old_cache(analysis_db, "japanese", _old_values(CURRENT_VALUES))
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "stale"
    assert result["reason"]
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    values = result["annual"][-1]["values"]
    for key in NEW_KEYS:
        assert values[key] == CURRENT_VALUES[key], key
    row = analysis_db.execute(
        "SELECT mapping_version FROM edinet_financial_extractions"
        " WHERE stock_code = '9999'").fetchone()
    assert row["mapping_version"] is not None
    assert row["mapping_version"] > 2
    # 文脈へ渡る文字列にも新項目が入る。
    text = tool.format_financial_series(result)
    assert "543.21" in text and "10,000,000" in text


def test_ifrs_cache_before_new_items_is_stale(
        analysis_db, financial_env):
    module = _require_financials_module()
    _seed_csv(financial_env, analysis_db, "S100TEST1",
              _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES))
    module.ensure_financial_schema(analysis_db)
    _seed_old_cache(analysis_db, "ifrs", _old_values(IFRS_VALUES))
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "stale"
    assert result["reason"]
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    values = result["annual"][-1]["values"]
    for key in NEW_KEYS:
        assert values[key] == IFRS_VALUES[key], key
