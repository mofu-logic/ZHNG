"""Issue #541: 有報の定性情報4件を履歴で保持しAI相談文脈へ供給する。

仕様（Issue #541 本文。2026-12-19、7595・9432・8306・7203の
4社で小さく検証済み）:

1. 既存の財務系列抽出ジョブが取得する同じ有報CSV（追加取得
   ゼロ）から、標準タグ（jpcrp_cor）の定性情報4件を抽出する。
   配当政策 ``DividendPolicyTextBlock``（502〜1,028字）、
   事業の内容 ``DescriptionOfBusinessTextBlock``（543〜2,160字）、
   大株主 ``MajorShareholdersTextBlock``＋上位10名の構造化行
   （名称・所有株式数・割合）、所有者別状況
   ``ShareholdingByShareholderCategoryTextBlock``（テキスト
   ブロックのみ）、経営方針
   ``BusinessPolicyBusinessEnvironmentIssuesToAddressEtcTextBlock``
   （1,716〜5,719字）。会社拡張タグには依存しない。
2. 保存は履歴で持つ。銘柄×項目×書類（提出日）ごとに、財務系列
   テーブルとは別テーブルに保持し、変化を後から読み取れる形に
   する。大株主の構造化行は文面と分けて（JSON等で）持つ。
3. 文脈へ渡すのは最新有報の分だけ。「配当政策」「事業の内容」
   「大株主・所有者別状況」「経営方針・中期計画」の小節として、
   出典（有報・提出日）付きで入れる。配当政策・事業の内容・
   所有者別状況は文面そのまま（数値目標の機械抽出はしない）。
   大株主は上位10名を表形式（名称・所有株式数・割合）で供給
   する。経営方針は長さ上限つきで入れ、切り捨てたら明示する。
4. テキストブロックはHTML込みのため、タグ除去と空白正規化を
   行う。半期報告書にはこれらのブロックが無い前提で最新有報を
   正とし、取れない銘柄・項目は対象外・不足を明示する（既存の
   配当履歴と同じ扱い。例外で相談を落とさない）。
5. データ辞書（docs/data-dictionary.md）とデータ取得元一覧
   （docs/data-sources.md）への追随を含む。保有＋購入候補への
   取り込み実行と7595の文脈確認は実装担当の範囲とし、本ファイル
   では固定しない。

本ファイルが固定する命名・配置の契約（実装担当への引き渡し）:

- 抽出は既存の ``parse_financial_csv`` の結果に ``qualitative``
  を足す（配当の5年窓 ``dividend_window`` と同じ形。別途CSVを
  読み直さない）。形は
  ``{"dividend_policy": str|None,
  "business_description": str|None,
  "major_shareholders_text": str|None,
  "major_shareholders": [{"rank": int, "name": str|None,
  "shares": int|float|None, "shareholding_ratio": float|None}],
  "shareholding_by_category": str|None,
  "business_policy": str|None,
  "absent_items": [行の無い項目キー]}``。
  項目キーは dividend_policy / business_description /
  major_shareholders / shareholding_by_category /
  business_policy の5つ（大株主は文面と構造化行を1項目として
  数える）。行があって正規化後に空の文面は None とし、
  absent_items には入れない（行なしと区別する）。大株主は
  文面・構造化行のどちらか一方でもあれば行ありとする。
- テキストブロックの要素IDは上記5つの jpcrp_cor 標準タグだけ
  を受け、会社拡張タグ（提出者別接頭辞）の同名タグは拾わない。
  コンテキストは当期（CurrentYearDuration／CurrentYearInstant）
  と提出日時点（FilingDateInstant）を受け、前期
  （Prior1Year系）とセグメント別（_...Member 接尾辞）の行は
  拾わない。同一項目の重複行は排除し、値の食い違う重複は
  理由付き ValueError（既存の財務項目と同じ）。半期報告書
  （中間期系）では全項目 absent とする。会計基準によらず
  （日本基準・IFRS・米国基準とも）有報からは抽出する。
- 大株主の構造化行の要素IDは
  ``jpcrp_cor:NameMajorShareholders``（名称）、
  ``jpcrp_cor:NumberOfSharesHeld``
  （所有株式数、単位 shares）、
  ``jpcrp_cor:ShareholdingRatio``
  （割合、単位 pure の小数。0.1234 = 12.34%）とし、
  コンテキストは ``CurrentYearInstant_No{順位}MajorShareholdersMember``
  （2026-12-19に7595・9432・8306・7203の最新有報CSVで実物
  確認。テキストブロックのコンテキストは FilingDateInstant。
  株式数・割合の接尾辞なし行は自己株式の行のため、メンバー
  接尾辞の行だけを拾う）。
  住所（AddressMajorShareholders 等）は文脈に不要なため
  抽出・保存しない。順位で並べ、名称・株式数・割合の欠けた
  順位も落とさず None で残す。株式数の小数表記は発行済株式
  総数と同じく、整数値なら int、端数があれば float。
  ※構造化行の要素ID・割合の単位・テキストブロックの
  コンテキストは、実装時に実物CSVで確認し、ずれがあれば
  本ファイルのフィクスチャ側も合わせて直すこと（#432の
  有利子負債要素IDと同じ扱い）。
- HTML除去と空白正規化: タグを除去し（script／style の中身は
  残さない）、文字参照（&amp;・&nbsp; 等）を復号し、段落・
  改行要素（p／div／br／li 等）は改行として残し、連続する
  空白（全角空白・タブ含む）は半角空白1つに、3つ以上の
  連続改行は空行1つに正規化し、前後の空白を落とす。
  表のセルは空白で区切って読める形にする。
- 保存先は解析用DBの別テーブル ``edinet_qualitative_history``
  （本体Alembicには入れない）。列は stock_code／item_key／
  source_doc_id／source_doc_description／
  source_submit_datetime／period_start／period_end／
  text_value／structured_value（jsonb、大株主の構造化行）／
  extracted_at で、主キーは
  (stock_code, item_key, source_doc_id)。
  ``ensure_financial_schema`` が冪等に作り、
  ``edinet_index.ensure_schema`` からも作られる（スキーマ作成の
  入口を1つに保つ）。
- 抽出ジョブは、選定された有報entry（最大10件）ごとに5項目
  すべてを履歴へ入れる（行なし・空の項目も text_value NULL の
  行として残し、「最新有報に無かった」ことと「未抽出」を
  区別する）。訂正書類に無い項目は親書類で補って訂正書類の
  スナップショットとして入れる（期間の組み立てと同じ規則。
  会計基準による補完制限は定性情報には掛けない）。同じ書類の
  再取り込みは冪等（主キーで上書きし重複しない）。古い書類の
  行は、新しい書類を取り込んでも、財務系列の置き換えでも
  消さない（履歴保持）。半期報告書は入れない。米国基準等で
  財務系列が unsupported でも、定性情報の履歴は保持し文脈へ
  供給する（定性情報は会計基準によらないため）。
- 対応表の版（EXTRACTION_MAPPING_VERSION）を5から6へ上げ、
  版5以下の既存キャッシュを stale にして再抽出で定性情報を
  埋める（#523と同じ）。既存テスト
  test_dividend_history_523.py の版==5の固定は実装担当が
  合わせて直す。
- ``get_cached_series`` の結果に ``qualitative_history`` を
  足す。要素は ``{"item_key", "text": str|None,
  "shareholders": [構造化行]（大株主以外は空list）,
  "period_start", "period_end",
  "source": {"doc_id", "doc_description", "submit_datetime"}}``
  で、対象期間の古い順（同一期間は提出日時の古い順）に並べる。
- 整形の純粋関数は新規モジュール
  ``app.core.ai_qualitative_history`` の
  ``format_qualitative_history(history) -> list[str]``
  （見出し付きの行列、配当履歴の format_dividend_history と
  同じ形）とし、``format_financial_series`` の出力内に
  ``## 配当政策``／``## 事業の内容``／
  ``## 大株主・所有者別状況``／``## 経営方針・中期計画`` の
  小節として続ける（文脈はこのテキストをそのまま埋め込む）。
  項目ごとに最新有報（対象期間が最も新しく、同一期間では
  提出日時が最も新しい書類）の分だけを出し、古い書類の文面は
  出さない。最新有報に無い項目は古い書類で補わず対象外と
  明示する。各小節に出典（有価証券報告書・提出日）を示す。
- 大株主は構造化行があれば表形式
  （| 名称 | 所有株式数 | 割合 |、株式数は3桁区切り、割合は
  %表示、欠けた値は「－」）で上位10名まで出し、文面ブロック
  は重複するため出さない。構造化行が無く文面だけある場合は
  文面を出す。所有者別状況の文面は同じ小節に続ける。
- 経営方針の長さ上限は
  ``app.core.ai_qualitative_history.BUSINESS_POLICY_MAX_CHARS``
  とし、4,000字を提案する（根拠: 検証4社の経営方針は
  1,716〜5,719字で、4,000字なら大半をそのまま渡しつつ
  最長級の膨らみだけを抑えられる。他の文面は最長でも
  事業の内容2,160字程度で、定性情報全体でも文脈を圧迫
  しない）。上限を超えたら先頭4,000字までで切り捨て、
  切り捨てた旨と上限字数を明示する。上限以内では切り捨て
  の注記を出さない。他の項目も項目ごとの上限で切り捨てる
  （#993で従来項目にも上限を追加）。
- 履歴自体が無い（旧キャッシュで qualitative_history キーが
  無い・空list）場合は、対象外と断定せず不足として明示する。
  最新有報のスナップショットはあるが項目が無い場合は
  対象外として明示する。どちらも「推測で補わない」旨を含む。
- ツール説明・ガイダンスの列挙に定性情報を足す（文脈／
  ツール結果に含まれていることがモデルに分かる形にする、
  #472・#523と同じ）。

実時刻・実ネットワークには依存しない。フィクスチャは検証で
確認した実物の形（タグ名・単位・コンテキスト）に沿って合成し、
文面は実データの丸写しにしない。

Red の確認（想定）: 現行コードには qualitative 抽出も
edinet_qualitative_history テーブルも整形小節も無いため、
各テストは「qualitative が無い」「テーブルが無い」「小節が
無い」等の期待した理由で失敗する。セットアップ由来のエラー
では失敗しないこと。
"""
import csv
import io
from datetime import date, datetime, timezone
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.core import ai_context
from app.core.ai_prompt import TOOL_CARD_GUIDANCE
from app.core.ai_tool_definitions import TOOL_DEFINITIONS
from app.edinet_financial_csv import parse_financial_csv
from conftest import DB_AVAILABLE
from test_edinet_financials_432 import (
    CURRENT_VALUES,
    PRIOR_VALUES,
    REPO_ROOT,
    _FakeDocumentHttp,
    _FakeResponse,
    _analysis_test_db_url,
    _annual_rows,
    _csv_row,
    _db_factory,
    _ensure_analysis_test_db,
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
    _dei_rows,
    _ifrs_rows,
)

ITEM_KEYS = [
    "dividend_policy", "business_description", "major_shareholders",
    "shareholding_by_category", "business_policy",
]
# AI文脈へ供給する項目（#541の5項目＋#951でリスク・MD&A）。
SUPPLIED_ITEM_KEYS = ITEM_KEYS + [
    "business_risks", "management_analysis"]
# Issue #943で蓄積対象に加えた項目（うち供給は上記2件のみ）。
NEW_ITEM_KEYS = [
    "business_risks", "management_analysis", "sustainability",
    "corporate_governance", "affiliated_entities",
    "capital_expenditures_overview",
    "research_and_development_activities", "critical_contracts",
    "subsequent_events", "subsequent_events_nonconsolidated",
    "employees", "research_and_development_expenses",
]
# Issue #973で蓄積対象に加えた明細表の項目（既定では供給
# せず、#993でAI相談用に拡張する）。
DETAIL_ITEM_KEYS = [
    "policy_shareholdings", "directors_remuneration", "audit_fees",
    "outside_directors", "borrowings_schedule",
    "borrowings_schedule_nonconsolidated",
    "corporate_bonds_schedule",
    "corporate_bonds_schedule_nonconsolidated", "major_customers",
    "ghg_emissions",
]
ALL_ITEM_KEYS = ITEM_KEYS + NEW_ITEM_KEYS + DETAIL_ITEM_KEYS
TEXT_ELEMENTS = {
    "dividend_policy": "jpcrp_cor:DividendPolicyTextBlock",
    "business_description":
        "jpcrp_cor:DescriptionOfBusinessTextBlock",
    "major_shareholders": "jpcrp_cor:MajorShareholdersTextBlock",
    "shareholding_by_category":
        "jpcrp_cor:ShareholdingByShareholderCategoryTextBlock",
    "business_policy": (
        "jpcrp_cor:BusinessPolicyBusinessEnvironmentIssues"
        "ToAddressEtcTextBlock"),
}
TEXT_CONTEXTS = {
    "dividend_policy": "CurrentYearDuration",
    "business_description": "CurrentYearDuration",
    "major_shareholders": "CurrentYearInstant",
    "shareholding_by_category": "CurrentYearInstant",
    "business_policy": "CurrentYearDuration",
}
HEADINGS = ["## 配当政策", "## 事業の内容", "## 大株主・所有者別状況",
            "## 経営方針・中期計画", "## 事業等のリスク",
            "## 経営者による分析（MD&A）"]


def _csv_bytes(rows):
    """タブ区切りUTF-16の書類CSV。文面のタブ・改行は引用する。"""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter="\t",
                        lineterminator="\r\n")
    writer.writerow(["要素ID", "項目名", "コンテキストID", "相対年度",
                     "連結・個別", "期間・時点", "ユニットID", "単位",
                     "値"])
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-16")


def _text_row(key, value, *, context=None, element=None):
    context = context or TEXT_CONTEXTS[key]
    kind = "時点" if context.endswith("Instant") else "期間"
    return _csv_row(element or TEXT_ELEMENTS[key], context, value,
                    basis="その他", relative="当期", kind=kind,
                    unit="-")


def _shareholder_rows(holders, *, prefix=""):
    """大株主の構造化行。holders は (順位, 名称, 株式数, 割合)。"""
    rows = []
    for rank, name, shares, ratio in holders:
        context = (f"CurrentYearInstant_{prefix}"
                   f"No{rank}MajorShareholdersMember")
        if name is not None:
            rows.append(_csv_row(
                "jpcrp_cor:NameMajorShareholders", context, name,
                basis="その他", relative="当期", kind="時点",
                unit="-"))
        if shares is not None:
            rows.append(_csv_row(
                "jpcrp_cor:NumberOfSharesHeld",
                context, shares, basis="その他", relative="当期",
                kind="時点", unit="shares"))
        if ratio is not None:
            rows.append(_csv_row(
                "jpcrp_cor:ShareholdingRatio",
                context, ratio, basis="その他", relative="当期",
                kind="時点", unit="pure"))
    return rows


def _qualitative_rows(marker="", *, omit=(), texts=None,
                      holders=((1, "テスト信託銀行株式会社（信託口）",
                                1234567, "0.1234"),
                               (2, "テスト持株会", 500000, "0.05"))):
    """定性情報4件のCSV行。marker で書類ごとの文面を区別する。"""
    values = {
        "dividend_policy":
            f"<p>{marker}配当政策です。連結配当性向30％以上を"
            "目指します。</p>",
        "business_description":
            f"<p>{marker}事業の内容です。主力事業を営んでいます。</p>",
        "major_shareholders":
            f"<p>{marker}大株主の状況です。</p>",
        "shareholding_by_category":
            f"<p>{marker}所有者別状況です。金融機関が中心です。</p>",
        "business_policy":
            f"<p>{marker}経営方針です。中期計画を推進します。</p>",
    }
    values.update(texts or {})
    rows = [_text_row(key, values[key]) for key in ITEM_KEYS
            if key not in omit]
    if "major_shareholders" not in omit and holders:
        rows += _shareholder_rows(holders)
    return rows


def _parse(rows):
    result = parse_financial_csv(_csv_bytes(rows))
    assert "qualitative" in result, (
        "parse_financial_csv の結果に qualitative がありません")
    return result


def _annual_with_qualitative(marker="", **kwargs):
    return _annual_rows(CURRENT_VALUES, PRIOR_VALUES) + \
        _qualitative_rows(marker, **kwargs)


# ------------------------------------------------- 解析用テストDB
# 432／437／523と同じ形（fixtureはimportでは登録されないため定義する）。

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
        content=_zip_bytes(_csv_bytes(rows)))


def _history_rows(conn, stock_code="9999"):
    exists = conn.execute(
        "SELECT to_regclass('edinet_qualitative_history') AS name"
    ).fetchone()["name"]
    assert exists is not None, (
        "edinet_qualitative_history テーブルがありません")
    return conn.execute(
        "SELECT stock_code, item_key, source_doc_id,"
        " source_doc_description, source_submit_datetime,"
        " period_start, period_end, text_value, structured_value"
        " FROM edinet_qualitative_history WHERE stock_code = %s"
        " ORDER BY period_end, source_submit_datetime, item_key",
        (stock_code,)).fetchall()


def _cached_history(module, conn):
    result = module.get_cached_series(conn, "9999")
    assert "qualitative_history" in result, (
        "get_cached_series の結果に qualitative_history がありません")
    return result


# ------------------------------------------------- 抽出: テキストブロック

def test_parse_qualitative_text_blocks_normalized():
    """4件の文面がHTML除去・空白正規化されて抽出できる。"""
    texts = {
        "dividend_policy": (
            "<p>当社は　配当性向  30％以上を\t目指します。</p>\n"
            "<p>特別配当を含みます。A&amp;B&nbsp;商事との"
            "提携も含みます。</p>"
            "<script>evil()</script><style>.x{}</style>"),
        "business_description": (
            "<div>主力事業は部品製造です。</div>"
            "<ul><li>国内事業</li><li>海外事業</li></ul>"),
        "shareholding_by_category": (
            "<table><tr><td>金融機関</td><td>11.84%</td></tr>"
            "<tr><td>個人その他</td><td>67.55%</td></tr></table>"),
        "business_policy": "<p>中期計画で売上高の成長を目指します。</p>",
    }
    result = _parse(_annual_with_qualitative(texts=texts))
    qualitative = result["qualitative"]
    assert qualitative["dividend_policy"] == (
        "当社は 配当性向 30％以上を 目指します。\n\n"
        "特別配当を含みます。A&B 商事との提携も含みます。")
    assert "evil" not in qualitative["dividend_policy"]
    assert "<" not in qualitative["business_description"]
    assert "主力事業は部品製造です。" in \
        qualitative["business_description"]
    assert "国内事業" in qualitative["business_description"]
    assert "海外事業" in qualitative["business_description"]
    category = qualitative["shareholding_by_category"]
    assert "金融機関" in category and "11.84%" in category
    assert "個人その他" in category and "67.55%" in category
    assert "<" not in category
    assert qualitative["business_policy"] == \
        "中期計画で売上高の成長を目指します。"
    assert qualitative["major_shareholders_text"] == "大株主の状況です。"
    assert sorted(qualitative["absent_items"]) == \
        sorted(NEW_ITEM_KEYS + DETAIL_ITEM_KEYS)
    # 財務項目の抽出は従来どおり（定性情報で汚さない）。
    assert result["current"]["net_sales"] == \
        CURRENT_VALUES["net_sales"]


def test_parse_qualitative_filing_date_context_accepted():
    """提出日時点コンテキストのテキストブロックも拾う。"""
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows.append(_text_row(
        "business_policy", "<p>提出日時点の経営方針です。</p>",
        context="FilingDateInstant"))
    qualitative = _parse(rows)["qualitative"]
    assert qualitative["business_policy"] == "提出日時点の経営方針です。"
    assert "business_policy" not in qualitative["absent_items"]


def test_parse_qualitative_absent_and_empty_blocks():
    """ブロックが無い書類は全項目absent、空文面は行ありのNone。"""
    result = _parse(_annual_rows(CURRENT_VALUES, PRIOR_VALUES))
    qualitative = result["qualitative"]
    assert sorted(qualitative["absent_items"]) == \
        sorted(ALL_ITEM_KEYS)
    for key in ("dividend_policy", "business_description",
                "major_shareholders_text",
                "shareholding_by_category", "business_policy"):
        assert qualitative[key] is None, key
    assert qualitative["major_shareholders"] == []

    rows = _annual_with_qualitative(
        texts={"dividend_policy": "<p>　</p>"},
        omit=("business_description", "major_shareholders",
              "shareholding_by_category", "business_policy"))
    qualitative = _parse(rows)["qualitative"]
    assert qualitative["dividend_policy"] is None
    assert "dividend_policy" not in qualitative["absent_items"]
    assert sorted(qualitative["absent_items"]) == sorted(
        ["business_description", "major_shareholders",
         "shareholding_by_category", "business_policy"]
        + NEW_ITEM_KEYS + DETAIL_ITEM_KEYS)


def test_parse_qualitative_ignores_prior_segment_extension_rows():
    """前期・セグメント別・会社拡張タグの行は拾わない。"""
    rows = _annual_with_qualitative("当期")
    rows += [
        _text_row("dividend_policy", "<p>前期の配当政策です。</p>",
                  context="Prior1YearDuration"),
        _text_row("business_description", "<p>セグメント別の事業です。</p>",
                  context="CurrentYearDuration_SomeSegmentMember"),
        _text_row(
            "business_policy", "<p>拡張タグの経営方針です。</p>",
            element="jpcrp030000-asr_E99999-000:"
                    "BusinessPolicyBusinessEnvironmentIssues"
                    "ToAddressEtcTextBlock"),
        _text_row("shareholding_by_category",
                  "<p>前期の所有者別状況です。</p>",
                  context="Prior1YearInstant"),
    ]
    qualitative = _parse(rows)["qualitative"]
    assert "当期配当政策です" in qualitative["dividend_policy"]
    assert "前期" not in qualitative["dividend_policy"]
    assert "セグメント別" not in qualitative["business_description"]
    assert "拡張タグ" not in qualitative["business_policy"]
    assert "前期" not in qualitative["shareholding_by_category"]


def test_parse_qualitative_duplicate_rows():
    """同一文面の重複は排除し、食い違う重複は失敗させる。"""
    rows = _annual_with_qualitative()
    rows.append(_text_row(
        "dividend_policy",
        "<p>配当政策です。連結配当性向30％以上を目指します。</p>"))
    qualitative = _parse(rows)["qualitative"]
    assert qualitative["dividend_policy"].count("配当政策です") == 1

    rows.append(_text_row("dividend_policy",
                          "<p>食い違う配当政策です。</p>"))
    with pytest.raises(ValueError):
        parse_financial_csv(_csv_bytes(rows))


def test_parse_qualitative_interim_document_has_none():
    """半期報告書ではブロックがあっても定性情報を取らない。"""
    rows = _interim_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _qualitative_rows()
    qualitative = _parse(rows)["qualitative"]
    assert sorted(qualitative["absent_items"]) == \
        sorted(ALL_ITEM_KEYS)
    assert qualitative["dividend_policy"] is None
    assert qualitative["major_shareholders"] == []


def test_parse_qualitative_ifrs_document():
    """IFRS有報でも定性情報は同じ標準タグから抽出できる。"""
    rows = _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES)
    rows += _qualitative_rows()
    result = _parse(rows)
    assert result["accounting_standard"] == "ifrs"
    qualitative = result["qualitative"]
    assert "配当政策です" in qualitative["dividend_policy"]
    assert "経営方針です" in qualitative["business_policy"]
    assert sorted(qualitative["absent_items"]) == \
        sorted(NEW_ITEM_KEYS + DETAIL_ITEM_KEYS)


# ------------------------------------------------- 抽出: 大株主の構造化行

def test_parse_major_shareholders_structured_rows():
    """上位株主の名称・所有株式数・割合を順位順に抽出する。"""
    holders = [
        (2, "テスト持株会", "500000.00", "0.05"),
        (1, "テスト信託銀行株式会社（信託口）", 1234567, "0.1234"),
        (3, "テスト商事株式会社", 250000, "0.025"),
    ]
    rows = _annual_with_qualitative(holders=holders)
    # 住所は抽出・保存しない。
    rows.append(_csv_row(
        "jpcrp_cor:AddressMajorShareholders",
        "CurrentYearInstant_No1MajorShareholdersMember",
        "東京都テスト区1-2-3", basis="その他", relative="当期",
        kind="時点", unit="-"))
    qualitative = _parse(rows)["qualitative"]
    assert qualitative["major_shareholders"] == [
        {"rank": 1, "name": "テスト信託銀行株式会社（信託口）",
         "shares": 1234567, "shareholding_ratio": 0.1234},
        {"rank": 2, "name": "テスト持株会",
         "shares": 500000, "shareholding_ratio": 0.05},
        {"rank": 3, "name": "テスト商事株式会社",
         "shares": 250000, "shareholding_ratio": 0.025},
    ]
    assert "東京都" not in str(qualitative)


def test_parse_major_shareholders_incomplete_and_text_only():
    """欠けた列はNoneで残し、文面だけでも行ありとする。"""
    holders = [(1, "名称だけの株主", None, None),
               (2, None, 100000, "0.01")]
    rows = _annual_with_qualitative(holders=holders)
    qualitative = _parse(rows)["qualitative"]
    assert qualitative["major_shareholders"] == [
        {"rank": 1, "name": "名称だけの株主",
         "shares": None, "shareholding_ratio": None},
        {"rank": 2, "name": None,
         "shares": 100000, "shareholding_ratio": 0.01},
    ]
    assert "major_shareholders" not in qualitative["absent_items"]

    rows = _annual_with_qualitative(holders=())
    qualitative = _parse(rows)["qualitative"]
    assert qualitative["major_shareholders"] == []
    assert qualitative["major_shareholders_text"] == "大株主の状況です。"
    assert "major_shareholders" not in qualitative["absent_items"]


def test_parse_major_shareholders_conflicting_duplicate_fails():
    """同じ順位で株式数が食い違う重複は失敗させる。"""
    rows = _annual_with_qualitative()
    rows += _shareholder_rows([(1, "テスト信託銀行株式会社（信託口）",
                                9999999, "0.1234")])
    with pytest.raises(ValueError):
        parse_financial_csv(_csv_bytes(rows))


# ------------------------------------------------- 履歴の保持（DB）

def test_qualitative_schema_created(analysis_db):
    """別テーブルが主キー付きで冪等に作られる。"""
    module = _require_financials_module()
    module.ensure_financial_schema(analysis_db)
    module.ensure_financial_schema(analysis_db)
    analysis_db.commit()
    columns = {
        row["column_name"] for row in analysis_db.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public'"
            " AND table_name = 'edinet_qualitative_history'"
        ).fetchall()
    }
    assert columns == {
        "stock_code", "item_key", "source_doc_id",
        "source_doc_description", "source_submit_datetime",
        "period_start", "period_end", "text_value",
        "structured_value", "extracted_at"}
    pk = {
        row["column_name"] for row in analysis_db.execute(
            "SELECT kcu.column_name FROM"
            " information_schema.table_constraints tc"
            " JOIN information_schema.key_column_usage kcu"
            " ON tc.constraint_name = kcu.constraint_name"
            " WHERE tc.table_name = 'edinet_qualitative_history'"
            " AND tc.constraint_type = 'PRIMARY KEY'").fetchall()
    }
    assert pk == {"stock_code", "item_key", "source_doc_id"}


def test_history_stored_per_document_and_idempotent(
        analysis_db, financial_env):
    """銘柄×項目×書類で保持し、同じ書類の再取り込みは冪等。"""
    module = _require_financials_module()
    _seed_csv(
        financial_env, analysis_db, "S100OLD",
        _annual_with_qualitative("旧"),
        period_start=date(2024, 4, 1), period_end=date(2025, 3, 31),
        submit_datetime=datetime(2025, 6, 25, 15, 0),
        doc_description="有価証券報告書－第99期(2024/04/01－2025/03/31)")
    _seed_csv(financial_env, analysis_db, "S100NEW",
              _annual_with_qualitative("新"))
    _request_and_process(module, financial_env, analysis_db)

    rows = _history_rows(analysis_db)
    assert len(rows) == 2 * len(ALL_ITEM_KEYS)
    by_doc_item = {(r["source_doc_id"], r["item_key"]): r
                   for r in rows}
    assert "旧配当政策です" in \
        by_doc_item[("S100OLD", "dividend_policy")]["text_value"]
    assert "新配当政策です" in \
        by_doc_item[("S100NEW", "dividend_policy")]["text_value"]
    major = by_doc_item[("S100NEW", "major_shareholders")]
    assert major["structured_value"][0]["name"] == \
        "テスト信託銀行株式会社（信託口）"
    assert major["structured_value"][0]["shares"] == 1234567
    assert major["period_end"] == date(2026, 3, 31)

    result = _cached_history(module, analysis_db)
    assert result["status"] == "ok"
    history = result["qualitative_history"]
    assert len(history) == 2 * len(SUPPLIED_ITEM_KEYS)
    assert history[0]["period_end"] == date(2025, 3, 31)
    assert history[-1]["period_end"] == date(2026, 3, 31)
    latest_major = [e for e in history
                    if e["item_key"] == "major_shareholders"][-1]
    assert latest_major["shareholders"][0]["shareholding_ratio"] == \
        0.1234
    assert latest_major["source"]["doc_id"] == "S100NEW"
    # 提出日時は既存系列の出典と同じく timestamptz で返る。
    assert latest_major["source"]["submit_datetime"] == \
        datetime(2026, 6, 25, 15, 0, tzinfo=timezone.utc)

    # 同じ書類を再取り込みしても重複しない。
    _request_and_process(module, financial_env, analysis_db)
    assert len(_history_rows(analysis_db)) == 2 * len(ALL_ITEM_KEYS)


def test_history_keeps_old_document_after_newer_extraction(
        analysis_db, financial_env):
    """新しい書類を取り込んでも古い書類の履歴は残る。"""
    module = _require_financials_module()
    _seed_csv(
        financial_env, analysis_db, "S100OLD",
        _annual_with_qualitative("旧"),
        period_start=date(2024, 4, 1), period_end=date(2025, 3, 31),
        submit_datetime=datetime(2025, 6, 25, 15, 0),
        doc_description="有価証券報告書－第99期(2024/04/01－2025/03/31)")
    _request_and_process(module, financial_env, analysis_db)
    assert len(_history_rows(analysis_db)) == len(ALL_ITEM_KEYS)

    _seed_csv(financial_env, analysis_db, "S100NEW",
              _annual_with_qualitative("新"))
    _request_and_process(module, financial_env, analysis_db)
    rows = _history_rows(analysis_db)
    assert len(rows) == 2 * len(ALL_ITEM_KEYS)
    assert {r["source_doc_id"] for r in rows} == \
        {"S100OLD", "S100NEW"}


def test_history_correction_supplements_from_parent(
        analysis_db, financial_env):
    """訂正書類に無い項目は親書類で補い、元の履歴も残る。"""
    module = _require_financials_module()
    _seed_csv(financial_env, analysis_db, "S100NEW",
              _annual_with_qualitative("元"))
    correction_rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    correction_rows += _qualitative_rows(
        "訂正", omit=("business_description", "major_shareholders",
                      "shareholding_by_category", "business_policy"))
    _seed_csv(
        financial_env, analysis_db, "S100FIX", correction_rows,
        doc_type_code="130", period_start=None, period_end=None,
        parent_doc_id="S100NEW",
        submit_datetime=datetime(2026, 7, 1, 15, 0),
        doc_description="有価証券報告書の訂正報告書－第100期")
    _request_and_process(module, financial_env, analysis_db)

    rows = _history_rows(analysis_db)
    by_doc_item = {(r["source_doc_id"], r["item_key"]): r
                   for r in rows}
    assert "訂正配当政策です" in \
        by_doc_item[("S100FIX", "dividend_policy")]["text_value"]
    # 訂正に無い事業の内容は親書類の文面で補われる。
    assert "元事業の内容です" in \
        by_doc_item[("S100FIX", "business_description")]["text_value"]
    assert by_doc_item[("S100FIX", "major_shareholders")][
        "structured_value"]
    # 元の書類の履歴も消えない。
    assert "元配当政策です" in \
        by_doc_item[("S100NEW", "dividend_policy")]["text_value"]


def test_withdrawn_correction_not_supplied_after_reextraction(
        analysis_db, financial_env):
    """取り下げで選定から外れた訂正書類は供給されず、履歴は残る。

    PR #544 レビュー要対応1の回帰テスト。親＋訂正を取り込んだ後、
    訂正が取り下げられて親だけで再抽出しても、履歴行が残るため
    取り下げ済み訂正の文面が「最新有報分」として出続けていた。
    供給は現在の選定書類（かつ抽出に使った書類）に絞り、履歴
    自体は変化の読み取りのために残す。
    """
    module = _require_financials_module()
    _seed_csv(financial_env, analysis_db, "S100NEW",
              _annual_with_qualitative("元"))
    _seed_csv(
        financial_env, analysis_db, "S100FIX",
        _annual_with_qualitative("訂正"),
        doc_type_code="130", period_start=None, period_end=None,
        parent_doc_id="S100NEW",
        submit_datetime=datetime(2026, 7, 1, 15, 0),
        doc_description="有価証券報告書の訂正報告書－第100期")
    _request_and_process(module, financial_env, analysis_db)
    result = _cached_history(module, analysis_db)
    assert {e["source"]["doc_id"]
            for e in result["qualitative_history"]} == \
        {"S100NEW", "S100FIX"}

    # 訂正書類が取り下げられ、選定から外れる。
    analysis_db.execute(
        "UPDATE edinet_documents SET withdrawal_status = '1'"
        " WHERE doc_id = 'S100FIX'")
    analysis_db.commit()
    # 再抽出前（stale）でも取り下げ済み書類は供給しない。
    result = _cached_history(module, analysis_db)
    assert result["status"] == "stale"
    assert {e["source"]["doc_id"]
            for e in result["qualitative_history"]} == {"S100NEW"}

    _request_and_process(module, financial_env, analysis_db)
    result = _cached_history(module, analysis_db)
    assert result["status"] == "ok"
    history = result["qualitative_history"]
    assert {e["source"]["doc_id"] for e in history} == {"S100NEW"}
    dividend = [e for e in history
                if e["item_key"] == "dividend_policy"]
    assert len(dividend) == 1
    assert "元配当政策です" in dividend[0]["text"]
    assert all("訂正" not in (e["text"] or "") for e in history)
    # 履歴自体は消さない（変化を後から読み取るため）。
    assert {r["source_doc_id"]
            for r in _history_rows(analysis_db)} == \
        {"S100NEW", "S100FIX"}


def test_history_absent_items_stored_as_null(
        analysis_db, financial_env):
    """ブロックが無い有報でも項目行をNULLで残し、失敗にしない。"""
    module = _require_financials_module()
    _seed_csv(financial_env, analysis_db, "S100TEST1",
              _annual_rows(CURRENT_VALUES, PRIOR_VALUES))
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["failed"] == 0
    rows = _history_rows(analysis_db)
    assert len(rows) == len(ALL_ITEM_KEYS)
    assert all(r["text_value"] is None for r in rows)
    result = _cached_history(module, analysis_db)
    assert result["status"] == "ok"
    assert len(result["qualitative_history"]) == len(SUPPLIED_ITEM_KEYS)


def test_mapping_version_bump_makes_old_cache_stale(
        analysis_db, financial_env):
    """版5以下のキャッシュはstaleになり、再抽出で定性情報が埋まる。"""
    module = _require_financials_module()
    _seed_csv(financial_env, analysis_db, "S100TEST1",
              _annual_with_qualitative())
    module.ensure_financial_schema(analysis_db)
    analysis_db.execute(
        "INSERT INTO edinet_financial_series"
        "(stock_code, period_kind, period_start, period_end, basis,"
        " accounting_standard, values, absent_items, source_doc_id,"
        " source_doc_description, source_submit_datetime)"
        " VALUES ('9999', 'annual', %s, %s, 'consolidated',"
        " 'japanese', %s, %s, 'S100TEST1',"
        " '有価証券報告書－第100期', %s)",
        (date(2025, 4, 1), date(2026, 3, 31),
         Jsonb(CURRENT_VALUES), Jsonb([]),
         datetime(2026, 6, 25, 15, 0)))
    analysis_db.execute(
        "INSERT INTO edinet_financial_extractions"
        "(stock_code, status, reason, source_doc_ids, mapping_version)"
        " VALUES ('9999', 'ok', NULL, %s, 5)",
        (Jsonb(["S100TEST1"]),))
    analysis_db.commit()

    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "stale"
    assert result["annual"]  # 古いキャッシュは併せて返す

    _request_and_process(module, financial_env, analysis_db)
    result = _cached_history(module, analysis_db)
    assert result["status"] == "ok"
    assert len(result["qualitative_history"]) == len(SUPPLIED_ITEM_KEYS)
    version = analysis_db.execute(
        "SELECT mapping_version FROM edinet_financial_extractions"
        " WHERE stock_code = '9999'").fetchone()["mapping_version"]
    assert version == 12  # #976で版12へ（#973で版11）


def test_us_gaap_qualitative_still_supplied(
        analysis_db, financial_env):
    """米国基準で財務系列が対象外でも定性情報は保持・供給する。"""
    module = _require_financials_module()
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES, basis="個別")
    rows += _dei_rows("US GAAP")
    rows += _qualitative_rows()
    _seed_csv(financial_env, analysis_db, "S100TEST1", rows)
    _request_and_process(module, financial_env, analysis_db)

    assert len(_history_rows(analysis_db)) == len(ALL_ITEM_KEYS)
    tool = _require_tool_module()
    result = tool.fetch_financial_series(
        "9999", db=_db_factory, timeout_seconds=0,
        sleep=lambda seconds: None)
    assert result["status"] == "unsupported"
    assert "米国基準" in result["text"]
    for heading in HEADINGS:
        assert heading in result["text"], heading
    assert "配当政策です" in result["text"]


# ------------------------------------------------- 整形（文脈の小節）

def _history_entry(item_key, text, *, year=2026, shareholders=None,
                   submit=None, doc_id=None):
    return {
        "item_key": item_key, "text": text,
        "shareholders": shareholders or [],
        "period_start": date(year - 1, 4, 1),
        "period_end": date(year, 3, 31),
        "source": {
            "doc_id": doc_id or f"S100{year}",
            "doc_description":
                f"有価証券報告書－第{year - 1926}期"
                f"({year - 1}/04/01－{year}/03/31)",
            "submit_datetime": submit or datetime(year, 6, 25, 15, 0),
        },
    }


def _full_history(marker, *, year=2026, submit=None, doc_id=None):
    holders = [
        {"rank": 1, "name": "テスト信託銀行株式会社（信託口）",
         "shares": 1234567, "shareholding_ratio": 0.1234},
        {"rank": 2, "name": "テスト持株会",
         "shares": 500000, "shareholding_ratio": 0.05},
    ]
    texts = {
        "dividend_policy": f"{marker}配当政策です。",
        "business_description": f"{marker}事業の内容です。",
        "major_shareholders": f"{marker}大株主の文面です。",
        "shareholding_by_category": f"{marker}所有者別状況です。",
        "business_policy": f"{marker}経営方針です。",
        "business_risks": f"{marker}事業等のリスクです。",
        "management_analysis": f"{marker}経営者による分析です。",
    }
    return [
        _history_entry(
            key, texts[key], year=year, submit=submit, doc_id=doc_id,
            shareholders=holders if key == "major_shareholders"
            else None)
        for key in SUPPLIED_ITEM_KEYS]


def _format(history):
    tool = _require_tool_module()
    result = _series_result()
    if history is not None:
        result["qualitative_history"] = history
    return tool.format_financial_series(result)


def _section(text, heading):
    assert heading in text, f"{heading} の小節がありません:\n{text}"
    rest = text.split(heading, 1)[1]
    for other in HEADINGS + ["## 配当履歴", "出典（EDINET）"]:
        if other != heading and other in rest:
            rest = rest.split(other, 1)[0]
    return rest


def test_format_qualitative_latest_only_with_source():
    """最新有報分だけを出典付き小節で出し、古い文面は出さない。"""
    history = _full_history("新", year=2026) + \
        _full_history("旧", year=2025)
    text = _format(history)
    for heading in HEADINGS:
        section = _section(text, heading)
        assert "有価証券報告書" in section, heading
        assert "2026-06-25" in section, heading
        assert "旧" not in section, heading
    assert "新配当政策です" in _section(text, "## 配当政策")
    assert "新事業の内容です" in _section(text, "## 事業の内容")
    assert "新経営方針です" in _section(text, "## 経営方針・中期計画")
    assert "新所有者別状況です" in \
        _section(text, "## 大株主・所有者別状況")


def test_format_qualitative_correction_wins_same_period():
    """同一期間では提出日時の新しい訂正書類の分を出す。"""
    history = _full_history("元", year=2026)
    history += _full_history(
        "訂正", year=2026, submit=datetime(2026, 7, 1, 15, 0),
        doc_id="S100FIX")
    text = _format(history)
    section = _section(text, "## 配当政策")
    assert "訂正配当政策です" in section
    assert "元配当政策です" not in section
    assert "2026-07-01" in section


def test_format_major_shareholders_table():
    """大株主は表形式（名称・所有株式数・割合）で上位10名まで。"""
    holders = [
        {"rank": rank, "name": f"株主{rank}株式会社",
         "shares": rank * 100000, "shareholding_ratio": rank / 100}
        for rank in range(1, 13)]
    holders[1]["shares"] = None
    holders[1]["shareholding_ratio"] = None
    history = _full_history("新")
    for entry in history:
        if entry["item_key"] == "major_shareholders":
            entry["shareholders"] = holders
    section = _section(_format(history), "## 大株主・所有者別状況")
    assert "名称" in section and "所有株式数" in section
    assert "割合" in section
    assert "株主1株式会社" in section
    assert "100,000" in section
    assert "1.00%" in section or "1%" in section
    assert "株主10株式会社" in section
    assert "株主11株式会社" not in section
    # 欠けた値は0と断定せず横棒で示す。
    row2 = [line for line in section.splitlines()
            if "株主2株式会社" in line]
    assert row2 and "－" in row2[0]
    # 構造化行がある場合は文面ブロックを重複して出さない。
    assert "大株主の文面です" not in section
    # 所有者別状況は同じ小節に続ける。
    assert "新所有者別状況です" in section


def test_format_major_shareholders_text_only():
    """構造化行が無く文面だけある場合は文面を出す。"""
    history = _full_history("新")
    for entry in history:
        if entry["item_key"] == "major_shareholders":
            entry["shareholders"] = []
    section = _section(_format(history), "## 大株主・所有者別状況")
    assert "新大株主の文面です" in section
    assert "新所有者別状況です" in section


def _require_qualitative_module():
    try:
        from app.core import ai_qualitative_history
    except Exception as e:
        raise AssertionError(
            "app.core.ai_qualitative_history モジュールがありません"
            f"（整形の置き場所の契約）: {e}")
    for name in ("format_qualitative_history",
                 "BUSINESS_POLICY_MAX_CHARS"):
        assert hasattr(ai_qualitative_history, name), (
            f"app.core.ai_qualitative_history に {name} がありません")
    return ai_qualitative_history


def test_format_business_policy_truncation():
    """経営方針は上限で切り捨て、その旨と上限字数を明示する。"""
    module = _require_qualitative_module()
    limit = module.BUSINESS_POLICY_MAX_CHARS
    assert limit == 4000
    long_text = "あ" * limit + "末尾マーカーです。"
    history = _full_history("新")
    for entry in history:
        if entry["item_key"] == "business_policy":
            entry["text"] = long_text
    section = _section(_format(history), "## 経営方針・中期計画")
    assert "あ" * 100 in section
    assert "末尾マーカー" not in section
    assert "切り捨て" in section
    assert "4,000" in section or "4000" in section


def test_format_business_policy_within_limit_not_truncated():
    """上限以内の経営方針は切り捨て注記を出さず全文を出す。"""
    module = _require_qualitative_module()
    limit = module.BUSINESS_POLICY_MAX_CHARS
    history = _full_history("新")
    for entry in history:
        if entry["item_key"] == "business_policy":
            entry["text"] = "い" * limit
    section = _section(_format(history), "## 経営方針・中期計画")
    assert "い" * limit in section
    assert "切り捨て" not in section


def test_format_other_items_truncated_at_item_limit():
    """配当政策など従来項目も項目ごとの上限で切り捨てを明示する。

    #993で従来項目にも上限を追加したため、全文前提だった
    旧テストを仕様変更に合わせて更新した。
    """
    history = _full_history("新")
    for entry in history:
        if entry["item_key"] == "dividend_policy":
            entry["text"] = "う" * 4500 + "配当末尾です。"
    section = _section(_format(history), "## 配当政策")
    assert section.count("う") == 1200
    assert "配当末尾です" not in section
    assert "切り捨て" in section
    assert "1,200" in section


def test_format_qualitative_absent_item_out_of_scope():
    """最新有報に無い項目は古い書類で補わず対象外と明示する。"""
    history = _full_history("旧", year=2025)
    latest = _full_history("新", year=2026)
    for entry in latest:
        if entry["item_key"] == "business_description":
            entry["text"] = None
    text = _format(history + latest)
    section = _section(text, "## 事業の内容")
    assert "対象外" in section
    assert "旧事業の内容です" not in section
    assert "推測" in section
    # 他の項目は通常どおり出る。
    assert "新配当政策です" in _section(text, "## 配当政策")


def test_format_qualitative_all_absent_out_of_scope():
    """ブロックが無い銘柄（REIT等）は対象外を明示し落ちない。"""
    history = [
        _history_entry(key, None) for key in SUPPLIED_ITEM_KEYS]
    text = _format(history)
    for heading in HEADINGS:
        section = _section(text, heading)
        assert "対象外" in section, heading
        assert "推測" in section, heading


def test_format_qualitative_missing_history_is_insufficient():
    """履歴が無い旧キャッシュは対象外と断定せず不足を明示する。"""
    for history in (None, []):
        text = _format(history)
        for heading in HEADINGS:
            section = _section(text, heading)
            assert "不足" in section, heading
            assert "対象外です" not in section, heading
            assert "推測" in section, heading


def test_context_includes_qualitative_sections():
    """相談文脈（append_context_values）に定性情報の小節が入る。"""
    _require_tool_module()
    edinet_text = _format(_full_history("新"))

    def edinet_fetcher(code, **kwargs):
        return {"status": "ok", "stock_code": code,
                "text": edinet_text, "reason": None,
                "series": {"annual": [], "interim": None}}

    def jgb_fetcher(*args, **kwargs):
        return {"reference_date": date(2026, 12, 10),
                "yield_percent": 1.234,
                "source_url": "https://example.invalid/jgb.csv",
                "fallback": False}

    ctx = ai_context.append_context_values(
        "## 基本情報\n銘柄名: テスト銘柄", "9999",
        jgb_fetcher=jgb_fetcher, edinet_fetcher=edinet_fetcher,
        jquants_fetcher=lambda code, **kwargs: {
            "status": "missing", "text": "業績予想はありません。",
            "reason": "未蓄積", "forecast": None})
    for heading in HEADINGS:
        assert heading in ctx, heading
    assert "新配当政策です" in ctx


def test_tool_description_and_guidance_mention_qualitative():
    """ツール説明・ガイダンスに定性情報が含まれることを示す。"""
    descriptions = [
        tool["function"]["description"] for tool in TOOL_DEFINITIONS
        if tool["function"]["name"] == "get_edinet_financial_series"]
    assert descriptions and "定性情報" in descriptions[0]
    assert "配当政策" in descriptions[0]
    assert "定性情報" in TOOL_CARD_GUIDANCE


def test_docs_mention_qualitative_history():
    """データ辞書とデータ取得元一覧に定性情報の追随がある。"""
    dictionary = (REPO_ROOT / "docs" / "data-dictionary.md").read_text(
        encoding="utf-8")
    assert "edinet_qualitative_history" in dictionary
    for key in ITEM_KEYS:
        assert key in dictionary, key
    sources = (REPO_ROOT / "docs" / "data-sources.md").read_text(
        encoding="utf-8")
    assert "定性情報" in sources
    assert "配当政策" in sources
    assert "履歴" in sources
