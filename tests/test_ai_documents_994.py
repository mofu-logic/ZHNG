"""Issue #994: 蓄積書類（別書類種別23種）をAI相談から辿れるようにする。

合意済み仕様:

- 別書類種別（発行者提出13種・第三者提出10種）は書類CSV全行を
  ``edinet_issuer_documents`` / ``edinet_issuer_document_rows`` に
  蓄積済みだが、AI相談から辿れない。常時文脈へ全文を入れず
  「索引＋必要時取得」とする（ADR 053 Decision 4）。
- AI相談の文脈にだけ蓄積書類索引の節を足す。種別ごとの蓄積済み
  件数・最新提出日・状態別件数と、直近書類（種別ごとに直近2件
  まで、全体で提出日の新しい順に最大30件）を示す。各書類は
  提出日・種別名と種別コード・書類説明・提出者・対象期間・
  書類ID・状態・行数を示す。本文は検索・取得ツールで引く旨と、
  不足項目はWeb検索の前に蓄積書類を検索する旨を明記する。
  蓄積なし・取得失敗・解析用DB未設定でも相談を落とさず不足と
  明示する。AIスクリーニングの常時文脈には入れない。
- ``search_edinet_documents`` ツール: 対象銘柄の蓄積済み
  （status ok）書類の行だけを対象に、項目名・要素ID・値への
  部分一致（空白区切り複数語は同じ行に対するAND、LIKE
  ワイルドカードは文字として扱う）。提出日の新しい順に最大
  10書類、各書類最大5行、値の抜粋は300字までで切り捨てを
  明示し、総一致件数と上限で切った旨を示す。
- ``get_edinet_document`` ツール: 対象銘柄の蓄積分でない書類は
  他銘柄・存在しないを区別せず見つからない旨を返す。状態が
  ok でない場合は状態と理由を示して不足と明示する。ok の場合は
  メタ情報と、行を整形した本文を offset から最大8000字返し、
  全体の文字数と次の offset を示す。1行の値は4000字上限。
- ツール定義・案内に順序（まず検索、必要なら取得、得られな
  ければWeb検索）を明記し、文脈にある数値を探し直さない原則は
  変えない。execute_tool 経由で成否を emit_event に記録し、
  本文・検索結果はログに含めない。画面変更・ADR新規追加なし。
  検索は対象銘柄の蓄積行に限りN+1にしない。

本ファイルが固定する命名・引数の契約（実装担当への引き渡し）:

- 実体は ``app.core.ai_edinet_documents`` に置く。
  ``DOCUMENT_TYPE_NAMES``（23種別の日本語名）、
  ``DOCUMENT_STATUS_LABELS``（ok／failed／unavailable／no_csv／
  withdrawn の日本語表示）、純粋な整形関数
  ``format_document_index(index)`` /
  ``format_search_results(query, total_matches, total_documents,
  documents)`` / ``format_document(document, rows, offset=0)``、
  読み取り入口 ``fetch_document_index(stock_code, *, db=None)`` /
  ``search_accumulated_documents(stock_code, query,
  doc_type_code=None, *, db=None)`` /
  ``get_accumulated_document(stock_code, doc_id, offset=0, *,
  db=None)``。``db`` は接続ファクトリ（省略時は環境変数
  ANALYSIS_DATABASE_URL）。入口は例外を投げず
  ``{"status", "stock_code", "text", "reason"}`` を返す。
  status は索引が ok／no_documents／unavailable／invalid、
  検索が ok／no_matches／unavailable／invalid、取得が ok／
  not_found／not_stored（状態が ok でない）／unavailable／
  invalid。銘柄コードは正規化（小文字・5桁末尾0）して照合し、
  英数字4文字でなければ invalid。対象銘柄の正は
  ``edinet_issuer_documents.stock_code`` で、書類説明・提出者は
  ``edinet_documents`` から引く（無ければ不明と明示）。
- 索引の整形入力は ``{"stock_code", "summaries", "documents"}``。
  summaries の要素は ``doc_type_code`` / ``ok_count`` /
  ``latest_submit_date``（蓄積済みの最新提出日、無ければ None）/
  ``status_counts``（状態→件数）。documents の要素は書類dict
  （doc_id・stock_code・doc_type_code・parent_doc_id・
  period_start・period_end・submit_datetime・status・reason・
  row_count・filer_name・doc_description）。整形側でも種別ごと
  直近2件・全体30件の上限と提出日の新しい順を守る。節の見出し
  は文脈側が付ける ``## 蓄積書類索引`` とし、索引本文には
  ``### 種別ごとの蓄積状況`` と ``### 直近の書類`` を含める。
- 検索の整形入力 documents の要素は書類dictに ``matches``
  （行dict: row_no・element_id・item_name・context_id・unit・
  unit_id・value_text）を足した形。整形側でも最大10書類・
  各書類最大5行・抜粋300字を守り、抜粋には一致語が残る。
  部分一致はASCIIの大文字小文字を区別しない。doc_type_code の
  空文字は未指定として扱う。
- 取得の本文は、メタ情報の後に
  ``--- 本文ここから（全体N字、offset X） ---`` の行、本文の
  切り取り、``--- 本文ここまで ---`` の行、
  ``次のoffset: Y``（続きが無ければ ``次のoffset: なし``）の
  順で示す。offset は整形済み本文（メタ情報を除く）への文字
  位置で、全体の文字数以上（全体が0字のときの0を除く）・負・
  非整数は invalid。数字文字列の offset は受け付ける。
- ``append_context_values`` は ``include_document_index=False``
  と ``document_index_fetcher=None`` を受け取る。有効時だけ
  索引取得を既存の並行取得・上限時間の枠組みに乗せ、既定の
  取得関数は ``ai_context.fetch_document_index``（差し替え境界）。
  無効時は取得関数を呼ばず節も出さず、既存取得関数の呼び出し
  形（edinet は qualitative_item_keys 指定時のみ同名引数）も
  変えない。相談ルートだけ ``include_document_index=True`` を
  渡し、スクリーニングは渡さない（または False）。
- execute_tool のイベントは ``ai_tool.search_edinet_documents``
  / ``ai_tool.get_edinet_document`` で、stock_code・status・
  success・result_chars を含み、本文・検索結果・書類説明を
  含めない。検索の ok／no_matches と取得の ok／not_stored は
  成功、invalid／unavailable／not_found は失敗（ERROR）として
  記録する。ツール自体はスクリーニングでも使える
  （consultation_id=None で動く）。

数値・文面はすべて架空・合成。実ネットワークには依存しない。
"""
import re
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from app.core import ai_context, ai_screening, ai_tools
from app.core.ai_prompt import build_system_instruction
from app.core.ai_tool_definitions import (
    CALCULATE_TOOL_DEFINITIONS,
    TOOL_DEFINITIONS,
)
from app.timezones import JST
from conftest import DB_AVAILABLE, TEST_DB_URL, scratch_db_url

CODE = "9999"
SECRET_VALUE = "秘密の本文マーカー994"
SECRET_DESC = "秘密の書類説明994"

# 蓄積対象23種別と、種別名に含まれるべき語（訂正・撤回・追補を
# 区別できること）。
EXPECTED_TYPE_WORDS = {
    "030": ("有価証券届出書",), "040": ("有価証券届出書", "訂正"),
    "080": ("発行登録書",), "090": ("発行登録書", "訂正"),
    "100": ("発行登録", "追補"),
    "140": ("四半期報告書",), "150": ("四半期報告書", "訂正"),
    "180": ("臨時報告書",), "190": ("臨時報告書", "訂正"),
    "220": ("自己株券買付状況報告書",),
    "230": ("自己株券買付状況報告書", "訂正"),
    "235": ("内部統制報告書",), "236": ("内部統制報告書", "訂正"),
    "240": ("公開買付届出書",), "250": ("公開買付届出書", "訂正"),
    "260": ("公開買付", "撤回"),
    "270": ("公開買付報告書",), "280": ("公開買付報告書", "訂正"),
    "290": ("意見表明報告書",), "300": ("意見表明報告書", "訂正"),
    "310": ("対質問回答報告書",),
    "350": ("大量保有報告書", "変更報告書"),
    "360": ("大量保有報告書", "訂正"),
}
ALL_TYPE_CODES = tuple(EXPECTED_TYPE_WORDS)


def _module():
    try:
        from app.core import ai_edinet_documents
    except ImportError as e:
        raise AssertionError(
            "app.core.ai_edinet_documents がありません"
            f"（Issue #994 の実体）: {e}")
    return ai_edinet_documents


def _doc(doc_id="S100DOC01", **overrides):
    doc = {
        "doc_id": doc_id, "stock_code": CODE,
        "doc_type_code": "140", "parent_doc_id": None,
        "period_start": date(2026, 4, 1),
        "period_end": date(2026, 6, 30),
        "submit_datetime": datetime(2026, 8, 10, 15, 0, tzinfo=JST),
        "status": "ok", "reason": None, "row_count": 3,
        "filer_name": "テスト自動車株式会社",
        "doc_description": "四半期報告書－第101期第1四半期",
    }
    doc.update(overrides)
    return doc


def _row(value="値です", **overrides):
    row = {
        "row_no": 1, "csv_file_name": "test.csv",
        "element_id": "jpcrp_cor:NetSales",
        "item_name": "売上高", "context_id": "CurrentYearDuration",
        "relative_year": "当期", "consolidated_individual": "連結",
        "period_instant": None, "unit_id": "JPY", "unit": "円",
        "value_text": value,
    }
    row.update(overrides)
    return row


def _summary(code="140", ok=1, latest=date(2026, 8, 10),
             status_counts=None):
    return {"doc_type_code": code, "ok_count": ok,
            "latest_submit_date": latest,
            "status_counts": status_counts or {"ok": ok}}


def _line_with(text, *words):
    for line in text.splitlines():
        if all(word in line for word in words):
            return line
    raise AssertionError(f"{words} を含む行がありません:\n{text}")


def _recent_section(text):
    assert "直近の書類" in text, text
    return text.split("直近の書類", 1)[1]


# ------------------------------------------------------------- 純粋関数

def test_document_type_names_and_status_labels():
    module = _module()
    names = module.DOCUMENT_TYPE_NAMES
    assert set(names) == set(ALL_TYPE_CODES), names
    assert len(set(names.values())) == len(ALL_TYPE_CODES), names
    for code, words in EXPECTED_TYPE_WORDS.items():
        for word in words:
            assert word in names[code], (code, names[code])
    labels = module.DOCUMENT_STATUS_LABELS
    assert "蓄積済み" in labels["ok"]
    assert "失敗" in labels["failed"]
    assert "取得不可" in labels["unavailable"]
    assert "CSV" in labels["no_csv"] and "なし" in labels["no_csv"]
    assert "取下げ" in labels["withdrawn"]


def test_format_document_index_summaries_recent_and_guidance():
    module = _module()
    docs = [
        _doc("S100OLD140", submit_datetime=datetime(
            2025, 8, 10, 15, 0, tzinfo=JST)),
        _doc("S100NEW140", submit_datetime=datetime(
            2026, 8, 10, 15, 0, tzinfo=JST),
            doc_description="四半期報告書－最新", row_count=12),
        _doc("S100MID140", submit_datetime=datetime(
            2026, 2, 10, 15, 0, tzinfo=JST)),
        _doc("S100DOC180", doc_type_code="180",
             submit_datetime=datetime(2026, 9, 1, 9, 0, tzinfo=JST),
             doc_description="臨時報告書－取締役会決議",
             filer_name="テスト自動車株式会社", row_count=5,
             period_start=None, period_end=None),
        _doc("S100DOC350", doc_type_code="350",
             submit_datetime=datetime(2026, 7, 1, 9, 0, tzinfo=JST),
             doc_description="大量保有報告書",
             filer_name="テストファンド", row_count=8),
        _doc("S100DOC090", doc_type_code="090", status="no_csv",
             reason="書類CSVが無いため蓄積できません", row_count=0,
             submit_datetime=datetime(2026, 6, 1, 9, 0, tzinfo=JST),
             doc_description="訂正発行登録書"),
    ]
    text = module.format_document_index({
        "stock_code": CODE,
        "summaries": [
            _summary("180", ok=1, latest=date(2026, 9, 1),
                     status_counts={"ok": 1, "failed": 2}),
            _summary("140", ok=3, latest=date(2026, 8, 10)),
            _summary("090", ok=0, latest=None,
                     status_counts={"no_csv": 1}),
            _summary("350", ok=1, latest=date(2026, 7, 1)),
        ],
        "documents": docs,
    })
    # 種別ごとの蓄積済み件数・最新提出日・状態別件数。
    line140 = _line_with(text, "140", "四半期報告書")
    assert "3件" in line140 and "2026-08-10" in line140, line140
    line180 = _line_with(text, "180", "臨時報告書")
    assert "1件" in line180 and "2026-09-01" in line180, line180
    assert "失敗" in line180 and "2件" in line180, line180
    line090 = _line_with(text, "090", "発行登録書")
    assert "0件" in line090 and "CSV" in line090, line090
    assert re.search(r"最新[^\n]*(―|なし|不明)", line090), line090
    # 直近書類: 種別ごとに2件まで・新しい順・各書類の項目。
    recent = _recent_section(text)
    assert "S100OLD140" not in recent, recent
    order = [recent.index(doc_id) for doc_id in (
        "S100DOC180", "S100NEW140", "S100DOC350",
        "S100DOC090", "S100MID140")]
    assert order == sorted(order), recent
    for word in ("2026-09-01", "臨時報告書", "180",
                 "臨時報告書－取締役会決議", "テスト自動車株式会社",
                 "S100DOC180", "蓄積済み", "5行",
                 "大量保有報告書", "変更報告書", "350",
                 "テストファンド", "2026-04-01", "2026-06-30",
                 "12行", "CSV", "なし"):
        assert word in recent, word
    # 対象期間が無い書類は不明・―等で明示する（黙って落とさない）。
    line180_recent = _line_with(recent, "S100DOC180")
    assert re.search(r"対象期間[^\n]*(不明|―|なし)", line180_recent) \
        or "不明" in recent, recent
    # 本文はツールで引き、不足項目はWeb検索の前に検索する旨。
    assert "search_edinet_documents" in text
    assert "get_edinet_document" in text
    assert text.index("search_edinet_documents") < \
        text.index("Web"), text
    assert re.search(r"Web検索の前に[^\n]*search_edinet_documents"
                     r"|search_edinet_documents[^\n]*Web検索の前",
                     text), text
    assert "不足" in text


def test_format_document_index_caps_recent_at_30():
    module = _module()
    base = datetime(2024, 1, 1, 9, 0, tzinfo=JST)
    docs = []
    for i, code in enumerate(ALL_TYPE_CODES):
        for j in range(2):
            docs.append(_doc(
                f"DOC{i:02d}{j}", doc_type_code=code,
                submit_datetime=base + timedelta(days=i * 2 + j)))
    text = module.format_document_index({
        "stock_code": CODE, "summaries": [], "documents": docs})
    recent = _recent_section(text)
    found = re.findall(r"DOC\d{3}", recent)
    assert len(found) == 30, found
    assert found[0] == "DOC221", found
    assert "DOC000" not in found and "DOC001" not in found, found
    assert found == sorted(found, reverse=True), found


def test_format_search_results_caps_excerpt_and_total():
    module = _module()
    base = datetime(2026, 1, 1, 9, 0, tzinfo=JST)
    docs = []
    for i in range(12):
        matches = [
            _row(f"共通語 文書{i} 行{j}", row_no=j + 1,
                 item_name=f"項目{j}")
            for j in range(6)]
        docs.append({**_doc(
            f"SDOC{i:02d}",
            submit_datetime=base + timedelta(days=i),
            doc_description=f"臨時報告書{i}"),
            "doc_type_code": "180", "matches": matches})
    # 一致語が値の真ん中にある行は、抜粋に一致語が残る。
    docs[-1]["matches"][0] = _row(
        "x" * 500 + "探す語" + "y" * 500, row_no=1,
        item_name="真ん中の項目", element_id="jpcrp_cor:Middle",
        context_id="当期", unit="株", unit_id="shares")
    text = module.format_search_results("共通語", 72, 12, docs)
    assert "72" in text and "12" in text, text
    assert re.search(r"上限|切り捨て|表示.*まで", text), text
    assert "SDOC11" in text and "SDOC02" in text, text
    assert "SDOC01" not in text and "SDOC00" not in text, text
    assert text.index("SDOC11") < text.index("SDOC10"), text
    assert "行4" in text and "行5" not in text, text
    for word in ("2026-01-12", "臨時報告書", "臨時報告書11",
                 "テスト自動車株式会社", "2026-04-01",
                 "2026-06-30", "SDOC11", "真ん中の項目",
                 "jpcrp_cor:Middle", "当期", "株", "探す語"):
        assert word in text, word
    assert text.count("x") + text.count("y") <= 300, text
    assert "切り捨て" in text


def _body_chunk(text):
    match = re.search(
        r"--- 本文ここから（全体(\d+)字、offset (\d+)） ---\n"
        r"(.*)\n--- 本文ここまで ---", text, re.DOTALL)
    assert match, text
    return int(match.group(1)), int(match.group(2)), match.group(3)


def test_format_document_meta_body_offset_and_long_value():
    module = _module()
    rows = [
        _row(f"{i:04d}" + "x" * 996, row_no=i + 1,
             item_name=f"項目{i}", element_id=f"jpcrp_cor:Item{i}")
        for i in range(20)]
    doc = _doc("S100CORR1", doc_type_code="190",
               parent_doc_id="S100PARENT",
               doc_description="訂正臨時報告書－訂正分", row_count=20)
    text = module.format_document(doc, rows)
    for word in ("2026-08-10", "訂正", "臨時報告書", "190",
                 "訂正臨時報告書－訂正分", "テスト自動車株式会社",
                 "2026-04-01", "2026-06-30", "S100CORR1",
                 "S100PARENT", "20行"):
        assert word in text, word
    assert re.search(r"親書類|訂正関係|訂正元", text), text
    total, offset, chunk = _body_chunk(text)
    assert offset == 0 and len(chunk) == 8000, (total, len(chunk))
    assert total > 8000
    assert "0000" in chunk and "0019" not in chunk
    next_match = re.search(r"次のoffset: (\d+)", text)
    assert next_match and int(next_match.group(1)) == 8000, text

    text2 = module.format_document(doc, rows, offset=8000)
    total2, offset2, chunk2 = _body_chunk(text2)
    assert total2 == total and offset2 == 8000
    # offset を進めると最後まで読め、続きが無い旨が出る。
    seen = chunk
    current = 8000
    for _ in range(10):
        page = module.format_document(doc, rows, offset=current)
        _t, _o, part = _body_chunk(page)
        seen += part
        m = re.search(r"次のoffset: (\d+|なし)", page)
        assert m, page
        if m.group(1) == "なし":
            break
        current = int(m.group(1))
    else:
        raise AssertionError("次のoffsetが終わりません")
    assert len(seen) == total, (len(seen), total)
    assert "0019" in seen and "項目19" in seen
    assert "jpcrp_cor:Item19" in seen
    assert "CurrentYearDuration" in seen and "円" in seen

    # 1行の値は4000字上限で切り捨てを明示する。
    long_text = module.format_document(
        _doc(row_count=1),
        [_row("あ" * 4500 + "末尾マーカー", item_name="長い項目")])
    _t, _o, long_chunk = _body_chunk(long_text)
    assert long_chunk.count("あ") <= 4000, long_chunk.count("あ")
    assert "末尾マーカー" not in long_text
    assert "切り捨て" in long_text and "4000" in long_text


# ------------------------------------------------------------- 実DB往復

def _analysis_url():
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    return scratch_db_url(f"{base}_analysis")


def _ensure_analysis_db():
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_analysis"
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = "postgres"
    with psycopg.connect(make_conninfo(**parts),
                         autocommit=True) as admin:
        exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s",
            (scratch,)).fetchone()
        if not exists:
            admin.execute(f'CREATE DATABASE "{scratch}"')


@pytest.fixture()
def analysis_db():
    if not DB_AVAILABLE:
        pytest.skip(
            "test database not available (set TEST_DATABASE_URL)")
    _ensure_analysis_db()
    conn = psycopg.connect(_analysis_url(), row_factory=dict_row)
    from app import edinet_index
    edinet_index.ensure_schema(conn)
    conn.execute(
        "TRUNCATE edinet_issuer_document_rows,"
        " edinet_issuer_documents,"
        " edinet_issuer_document_targets, edinet_documents"
        " RESTART IDENTITY CASCADE")
    conn.commit()
    yield conn
    conn.rollback()
    conn.close()


def _factory():
    return psycopg.connect(_analysis_url(), row_factory=dict_row)


def _seed(conn, doc_id, *, stock_code=CODE, doc_type_code="140",
          status="ok", reason=None, submit=None,
          period_start=date(2026, 4, 1),
          period_end=date(2026, 6, 30), parent_doc_id=None,
          filer_name="テスト自動車株式会社",
          doc_description="四半期報告書－第101期第1四半期",
          index_stock_code=None, rows=(), row_count=None,
          with_index=True):
    submit = submit or datetime(2026, 8, 10, 15, 0, tzinfo=JST)
    if with_index:
        conn.execute(
            "INSERT INTO edinet_documents(doc_id, stock_code,"
            " doc_type_code, period_start, period_end,"
            " submit_datetime, filer_name, doc_description,"
            " parent_doc_id, csv_flag, xbrl_flag, legal_status,"
            " withdrawal_status)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,true,true,'1','0')"
            " ON CONFLICT(doc_id) DO UPDATE SET"
            " stock_code = EXCLUDED.stock_code,"
            " filer_name = EXCLUDED.filer_name,"
            " doc_description = EXCLUDED.doc_description",
            (doc_id, index_stock_code or stock_code, doc_type_code,
             period_start, period_end, submit, filer_name,
             doc_description, parent_doc_id))
    conn.execute(
        "INSERT INTO edinet_issuer_documents(doc_id, stock_code,"
        " doc_type_code, parent_doc_id, period_start, period_end,"
        " submit_datetime, status, reason, row_count,"
        " mapping_version, attempts)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,1)"
        " ON CONFLICT(doc_id) DO UPDATE SET"
        " stock_code = EXCLUDED.stock_code,"
        " status = EXCLUDED.status, reason = EXCLUDED.reason,"
        " row_count = EXCLUDED.row_count",
        (doc_id, stock_code, doc_type_code, parent_doc_id,
         period_start, period_end, submit, status, reason,
         len(rows) if row_count is None else row_count))
    conn.execute(
        "DELETE FROM edinet_issuer_document_rows WHERE doc_id = %s",
        (doc_id,))
    for i, row in enumerate(rows):
        r = _row(**row) if isinstance(row, dict) else _row(row)
        conn.execute(
            "INSERT INTO edinet_issuer_document_rows(doc_id, row_no,"
            " csv_file_name, element_id, item_name, context_id,"
            " relative_year, consolidated_individual, period_instant,"
            " unit_id, unit, value_text)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (doc_id, r["row_no"] if r["row_no"] != 1 else i + 1,
             r["csv_file_name"], r["element_id"], r["item_name"],
             r["context_id"], r["relative_year"],
             r["consolidated_individual"], r["period_instant"],
             r["unit_id"], r["unit"], r["value_text"]))
    conn.commit()


def test_fetch_document_index_db_roundtrip(analysis_db):
    module = _module()
    conn = analysis_db
    _seed(conn, "S100Q1NEW", submit=datetime(
        2026, 8, 10, 0, 30, tzinfo=JST),
        doc_description="四半期報告書－最新", rows=["a", "b"])
    _seed(conn, "S100Q1MID", submit=datetime(
        2026, 2, 10, 15, 0, tzinfo=JST))
    _seed(conn, "S100Q1OLD", submit=datetime(
        2025, 8, 10, 15, 0, tzinfo=JST))
    # 蓄積済みより新しい取得失敗があっても、最新提出日は
    # 蓄積済みの最新を指す。状態別件数には失敗が出る。
    _seed(conn, "S100Q1FAIL", status="failed",
          reason="EDINET APIへの接続に失敗しました",
          submit=datetime(2026, 11, 10, 15, 0, tzinfo=JST))
    _seed(conn, "S100DOC180", doc_type_code="180",
          submit=datetime(2026, 9, 1, 9, 0, tzinfo=JST),
          doc_description="臨時報告書－決議", rows=["x"])
    _seed(conn, "S100DOC090", doc_type_code="090", status="no_csv",
          reason="書類CSVが無いため蓄積できません",
          submit=datetime(2026, 6, 1, 9, 0, tzinfo=JST),
          doc_description="訂正発行登録書")
    # 第三者提出分: インデックス側の銘柄コードは提出者のもので、
    # 対象銘柄は edinet_issuer_documents.stock_code が正。
    _seed(conn, "S100DOC350", doc_type_code="350",
          index_stock_code="8888", filer_name="テストファンド",
          doc_description="大量保有報告書",
          submit=datetime(2026, 7, 1, 9, 0, tzinfo=JST),
          rows=["y"])
    # 逆に、インデックス側が対象銘柄でも蓄積側が他銘柄なら出ない。
    _seed(conn, "S100OTHER", stock_code="8888",
          index_stock_code=CODE, doc_description="他銘柄の書類",
          submit=datetime(2026, 12, 1, 9, 0, tzinfo=JST))
    # インデックス行が無い蓄積書類も、説明・提出者は不明として出る。
    _seed(conn, "S100NOIDX", doc_type_code="220", with_index=False,
          period_start=None, period_end=None,
          submit=datetime(2026, 5, 1, 9, 0, tzinfo=JST),
          rows=["z"])

    result = module.fetch_document_index(CODE, db=_factory)
    assert result["status"] == "ok", result
    assert result["stock_code"] == CODE
    text = result["text"]
    line140 = _line_with(text, "140", "四半期報告書")
    assert "3件" in line140 and "2026-08-10" in line140, line140
    assert "失敗" in line140 and "1件" in line140, line140
    recent = _recent_section(text)
    assert "S100Q1OLD" not in recent, recent
    assert "S100OTHER" not in text and "他銘柄の書類" not in text
    for word in ("S100Q1NEW", "2026-08-10", "四半期報告書－最新",
                 "2行", "S100DOC180", "臨時報告書", "S100DOC350",
                 "大量保有報告書", "変更報告書", "テストファンド",
                 "S100DOC090", "CSV", "S100NOIDX",
                 "自己株券買付状況報告書", "不明"):
        assert word in recent, word
    assert recent.index("S100DOC180") < recent.index("S100Q1NEW")
    assert "search_edinet_documents" in text
    assert "get_edinet_document" in text
    # 銘柄コードは正規化して引ける。
    again = module.fetch_document_index("99990", db=_factory)
    assert again["status"] == "ok" and again["stock_code"] == CODE


def test_fetch_document_index_caps_db(analysis_db):
    module = _module()
    base = datetime(2024, 1, 1, 9, 0, tzinfo=JST)
    for i, code in enumerate(ALL_TYPE_CODES):
        for j in range(2):
            _seed(analysis_db, f"DOC{i:02d}{j}",
                  doc_type_code=code,
                  submit=base + timedelta(days=i * 2 + j),
                  doc_description=f"書類{i}-{j}")
    result = module.fetch_document_index(CODE, db=_factory)
    assert result["status"] == "ok", result
    recent = _recent_section(result["text"])
    found = re.findall(r"DOC\d{3}", recent)
    assert len(found) == 30, found
    assert found[0] == "DOC221" and "DOC000" not in found


def test_fetch_document_index_missing_and_unavailable(
        analysis_db, monkeypatch):
    module = _module()
    result = module.fetch_document_index(CODE, db=_factory)
    assert result["status"] == "no_documents", result
    assert "蓄積" in result["text"] and "不足" in result["text"]
    assert "推測" in result["text"]

    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    result = module.fetch_document_index(CODE)
    assert result["status"] == "unavailable", result
    assert "ANALYSIS_DATABASE_URL" in result["text"]
    assert "不足" in result["text"]

    def broken():
        raise RuntimeError(
            "postgresql://stock:SECRET994@db:5432/stock_analysis")

    result = module.fetch_document_index(CODE, db=broken)
    assert result["status"] == "unavailable", result
    assert "不足" in result["text"]
    assert "SECRET994" not in result["text"]
    assert "SECRET994" not in str(result.get("reason"))

    result = module.fetch_document_index("99-9", db=_factory)
    assert result["status"] == "invalid", result
    assert "不足" in result["text"] or "エラー" in result["text"]

    # 蓄積テーブル自体が無い場合は、蓄積なしと区別して不足。
    analysis_db.execute(
        "DROP TABLE edinet_issuer_document_rows,"
        " edinet_issuer_documents,"
        " edinet_issuer_document_targets, edinet_documents CASCADE")
    analysis_db.commit()
    result = module.fetch_document_index(CODE, db=_factory)
    assert result["status"] == "unavailable", result
    assert "不足" in result["text"]


def _seed_search_docs(conn):
    _seed(conn, "S100SRCH1", doc_type_code="180",
          submit=datetime(2026, 9, 1, 9, 0, tzinfo=JST),
          doc_description="臨時報告書－業績",
          rows=[
              {"value_text": "売上は増加しました",
               "item_name": "業績の概況",
               "element_id": "jpcrp_cor:BusinessResults",
               "context_id": "当期", "unit": None,
               "unit_id": "―"},
              {"value_text": "売上は減少しました",
               "item_name": "業績の概況",
               "element_id": "jpcrp_cor:BusinessResults"},
              {"value_text": "利益は増加しました",
               "item_name": "利益の概況",
               "element_id": "jpcrp_cor:Profit"},
          ])
    _seed(conn, "S100SRCH2", doc_type_code="140",
          submit=datetime(2026, 8, 1, 9, 0, tzinfo=JST),
          doc_description="四半期報告書－業績",
          rows=[{"value_text": "売上は増加しました",
                 "item_name": "業績の概況",
                 "element_id": "jpcrp_cor:NetSales"}])
    # 蓄積済みでない書類・他銘柄の行は検索対象にしない。
    _seed(conn, "S100SRCHFAIL", doc_type_code="180",
          status="failed", reason="取得失敗",
          submit=datetime(2026, 10, 1, 9, 0, tzinfo=JST),
          rows=[{"value_text": "売上は増加しました 失敗分",
                 "item_name": "業績の概況"}])
    _seed(conn, "S100SRCHOTH", stock_code="8888",
          doc_type_code="180",
          submit=datetime(2026, 10, 2, 9, 0, tzinfo=JST),
          rows=[{"value_text": "売上は増加しました 他銘柄分",
                 "item_name": "業績の概況"}])


def test_search_accumulated_documents_db(analysis_db):
    module = _module()
    _seed_search_docs(analysis_db)

    # 複数語ANDは同じ行に対して判定する。
    result = module.search_accumulated_documents(
        CODE, "売上　増加", db=_factory)
    assert result["status"] == "ok", result
    text = result["text"]
    assert "S100SRCH1" in text and "S100SRCH2" in text, text
    assert text.index("S100SRCH1") < text.index("S100SRCH2"), text
    assert "売上は増加しました" in text
    assert "売上は減少しました" not in text, text
    assert "利益は増加しました" not in text, text
    assert "失敗分" not in text and "他銘柄分" not in text, text
    assert "2" in text  # 総一致（行・書類）

    # 項目名・要素IDでも引ける（ASCIIは大文字小文字を区別しない）。
    by_item = module.search_accumulated_documents(
        CODE, "業績の概況", db=_factory)
    assert by_item["status"] == "ok"
    assert "S100SRCH1" in by_item["text"]
    by_element = module.search_accumulated_documents(
        CODE, "netsales", db=_factory)
    assert by_element["status"] == "ok", by_element
    assert "S100SRCH2" in by_element["text"]
    assert "S100SRCH1" not in by_element["text"]
    # 語が項目名と値に分かれていても同じ行なら一致する。
    split = module.search_accumulated_documents(
        CODE, "業績 増加", db=_factory)
    assert split["status"] == "ok", split
    assert "売上は増加しました" in split["text"]

    # 種別で絞れる。空文字は未指定。
    only140 = module.search_accumulated_documents(
        CODE, "売上 増加", doc_type_code="140", db=_factory)
    assert "S100SRCH2" in only140["text"]
    assert "S100SRCH1" not in only140["text"]
    empty_type = module.search_accumulated_documents(
        CODE, "売上 増加", doc_type_code="", db=_factory)
    assert empty_type["status"] == "ok"
    # 銘柄コードは正規化して引ける。
    normalized = module.search_accumulated_documents(
        "99990", "売上 増加", db=_factory)
    assert normalized["status"] == "ok"
    assert normalized["stock_code"] == CODE

    # コンテキスト・単位・書類説明だけに現れる語では一致しない。
    for query in ("当期", "臨時報告書－業績"):
        miss = module.search_accumulated_documents(
            CODE, query, db=_factory)
        assert miss["status"] == "no_matches", (query, miss)
        assert "一致" in miss["text"] and "不足" in miss["text"]
        assert "推測" in miss["text"]


def test_search_like_wildcards_are_literal(analysis_db):
    module = _module()
    _seed(analysis_db, "S100WILD1", doc_type_code="180",
          rows=[
              {"value_text": "達成率100%です", "item_name": "進捗"},
              {"value_text": "達成率1000です", "item_name": "進捗"},
              {"value_text": "区分A_Bです", "item_name": "区分"},
              {"value_text": "区分AXBです", "item_name": "区分"},
              {"value_text": r"パスC:\tempです", "item_name": "パス"},
              {"value_text": r"パスC:tempです", "item_name": "パス"},
          ])
    percent = module.search_accumulated_documents(
        CODE, "100%", db=_factory)
    assert percent["status"] == "ok", percent
    assert "達成率100%です" in percent["text"]
    assert "達成率1000です" not in percent["text"]
    underscore = module.search_accumulated_documents(
        CODE, "A_B", db=_factory)
    assert "区分A_Bです" in underscore["text"]
    assert "区分AXBです" not in underscore["text"]
    backslash = module.search_accumulated_documents(
        CODE, r"C:\temp", db=_factory)
    assert backslash["status"] == "ok", backslash
    assert r"パスC:\tempです" in backslash["text"]
    assert r"パスC:tempです" not in backslash["text"]


def test_search_caps_and_total_db(analysis_db):
    module = _module()
    base = datetime(2026, 1, 1, 9, 0, tzinfo=JST)
    for i in range(12):
        _seed(analysis_db, f"SDOC{i:02d}", doc_type_code="180",
              submit=base + timedelta(days=i),
              doc_description=f"臨時報告書{i}",
              rows=[{"value_text": f"共通語 文書{i} 行{j}",
                     "item_name": f"項目{j}"} for j in range(6)])
    result = module.search_accumulated_documents(
        CODE, "共通語", db=_factory)
    assert result["status"] == "ok", result
    text = result["text"]
    assert "72" in text and "12" in text, text
    assert re.search(r"上限|切り捨て|表示.*まで", text), text
    assert "SDOC11" in text and "SDOC02" in text, text
    assert "SDOC01" not in text and "SDOC00" not in text, text
    assert text.index("SDOC11") < text.index("SDOC10"), text
    assert "行4" in text and "行5" not in text, text


def test_search_invalid_no_match_and_unavailable(
        analysis_db, monkeypatch):
    module = _module()
    _seed_search_docs(analysis_db)
    invalid_cases = [
        ("", "売上", None), ("99", "売上", None),
        ("99999", "売上", None), ("99-9", "売上", None),
        (CODE, "", None), (CODE, "　", None), (CODE, None, None),
        (CODE, 123, None),
        (CODE, "売上", "120"), (CODE, "売上", "999"),
        (CODE, "売上", "14"), (CODE, "売上", "abc"),
    ]
    for code, query, doc_type in invalid_cases:
        result = module.search_accumulated_documents(
            code, query, doc_type_code=doc_type, db=_factory)
        assert result["status"] == "invalid", (code, query, result)
        assert "エラー" in result["text"], result
        assert "売上は増加しました" not in result["text"], result

    miss = module.search_accumulated_documents(
        CODE, "存在しない語994", db=_factory)
    assert miss["status"] == "no_matches", miss
    assert "一致" in miss["text"] and "不足" in miss["text"]
    assert "推測" in miss["text"]

    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    result = module.search_accumulated_documents(CODE, "売上")
    assert result["status"] == "unavailable", result
    assert "不足" in result["text"]

    def broken():
        raise RuntimeError("SECRET994 を含む接続エラー")

    result = module.search_accumulated_documents(
        CODE, "売上", db=broken)
    assert result["status"] == "unavailable", result
    assert "SECRET994" not in result["text"]
    assert "SECRET994" not in str(result.get("reason"))

    analysis_db.execute(
        "DROP TABLE edinet_issuer_document_rows,"
        " edinet_issuer_documents,"
        " edinet_issuer_document_targets, edinet_documents CASCADE")
    analysis_db.commit()
    result = module.search_accumulated_documents(
        CODE, "売上", db=_factory)
    assert result["status"] == "unavailable", result
    assert "不足" in result["text"]


def test_get_accumulated_document_db(analysis_db):
    module = _module()
    rows = [
        {"value_text": f"{i:04d}" + "x" * 996,
         "item_name": f"項目{i}",
         "element_id": f"jpcrp_cor:Item{i}"}
        for i in range(20)]
    _seed(analysis_db, "S100CORR1", doc_type_code="190",
          parent_doc_id="S100PARENT",
          doc_description="訂正臨時報告書－訂正分",
          submit=datetime(2026, 8, 10, 15, 0, tzinfo=JST),
          rows=rows)
    result = module.get_accumulated_document(
        CODE, "S100CORR1", db=_factory)
    assert result["status"] == "ok", result
    text = result["text"]
    for word in ("2026-08-10", "訂正", "臨時報告書", "190",
                 "訂正臨時報告書－訂正分", "テスト自動車株式会社",
                 "2026-04-01", "2026-06-30", "S100CORR1",
                 "S100PARENT", "20行", "蓄積済み"):
        assert word in text, word
    total, offset, chunk = _body_chunk(text)
    assert offset == 0 and len(chunk) == 8000 and total > 8000
    assert re.search(r"次のoffset: 8000", text), text

    page2 = module.get_accumulated_document(
        CODE, "S100CORR1", offset=8000, db=_factory)
    assert page2["status"] == "ok", page2
    total2, offset2, chunk2 = _body_chunk(page2["text"])
    assert total2 == total and offset2 == 8000
    assert chunk2 != chunk
    # 数字文字列の offset も受け付ける（ツール引数の揺れ）。
    page2s = module.get_accumulated_document(
        CODE, "S100CORR1", offset="8000", db=_factory)
    assert page2s["status"] == "ok", page2s
    assert _body_chunk(page2s["text"])[2] == chunk2
    # 銘柄コードは正規化して引ける。
    normalized = module.get_accumulated_document(
        "99990", "S100CORR1", db=_factory)
    assert normalized["status"] == "ok"

    # 長い値は4000字で切り捨てを明示する。
    _seed(analysis_db, "S100LONG1", doc_type_code="180",
          rows=[{"value_text": "あ" * 4500 + "末尾マーカー",
                 "item_name": "長い項目"}])
    long_result = module.get_accumulated_document(
        CODE, "S100LONG1", db=_factory)
    assert long_result["status"] == "ok", long_result
    _t, _o, long_chunk = _body_chunk(long_result["text"])
    assert long_chunk.count("あ") <= 4000
    assert "末尾マーカー" not in long_result["text"]
    assert "切り捨て" in long_result["text"]
    assert "4000" in long_result["text"]


@pytest.mark.parametrize("status,reason,word", [
    ("failed", "EDINET APIへの接続に失敗しました", "失敗"),
    ("unavailable", "EDINET APIがHTTP 404を返しました", "取得不可"),
    ("no_csv", "書類CSVが無いため蓄積できません", "CSV"),
    ("withdrawn", "取下げ等のため取得対象にしません", "取下げ"),
])
def test_get_accumulated_document_not_stored(
        analysis_db, status, reason, word):
    module = _module()
    doc_type = "090" if status == "no_csv" else "180"
    _seed(analysis_db, "S100NOTOK", doc_type_code=doc_type,
          status=status, reason=reason,
          doc_description="状態確認用の書類",
          rows=[{"value_text": SECRET_VALUE, "item_name": "項目"}])
    result = module.get_accumulated_document(
        CODE, "S100NOTOK", db=_factory)
    assert result["status"] == "not_stored", result
    text = result["text"]
    assert word in text and reason in text, text
    assert "不足" in text and "推測" in text, text
    assert SECRET_VALUE not in text, text


def test_get_accumulated_document_not_found_and_invalid(
        analysis_db, monkeypatch):
    module = _module()
    _seed(analysis_db, "S100OTHER", stock_code="8888",
          doc_description=SECRET_DESC,
          rows=[{"value_text": SECRET_VALUE, "item_name": "項目"}])
    _seed(analysis_db, "S100MINE", doc_type_code="180",
          rows=[{"value_text": "私の書類の値", "item_name": "項目"}])

    other = module.get_accumulated_document(
        CODE, "S100OTHER", db=_factory)
    missing = module.get_accumulated_document(
        CODE, "S100NOPE99", db=_factory)
    for result in (other, missing):
        assert result["status"] == "not_found", result
        assert "対象銘柄の蓄積書類として見つかりません" \
            in result["text"], result
        assert SECRET_VALUE not in result["text"]
        assert SECRET_DESC not in result["text"]
    # 他銘柄と存在しないを区別しない（書類IDの写し以外は同じ）。
    assert other["text"].replace("S100OTHER", "DOC") == \
        missing["text"].replace("S100NOPE99", "DOC")

    for offset in (-1, "abc", 1.5, True, 10 ** 9):
        result = module.get_accumulated_document(
            CODE, "S100MINE", offset=offset, db=_factory)
        assert result["status"] == "invalid", (offset, result)
        assert "offset" in result["text"], result
        assert re.search(r"範囲外|不正|エラー", result["text"]), result
        assert "私の書類の値" not in result["text"], result
    # 全体の文字数ちょうどの offset も範囲外。
    ok = module.get_accumulated_document(
        CODE, "S100MINE", db=_factory)
    total, _o, _c = _body_chunk(ok["text"])
    at_end = module.get_accumulated_document(
        CODE, "S100MINE", offset=total, db=_factory)
    assert at_end["status"] == "invalid", at_end

    for code, doc_id in (("", "S100MINE"), ("99-9", "S100MINE"),
                         (CODE, ""), (CODE, "  "), (CODE, None)):
        result = module.get_accumulated_document(
            code, doc_id, db=_factory)
        assert result["status"] == "invalid", (code, doc_id, result)
        assert "エラー" in result["text"], result

    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    result = module.get_accumulated_document(CODE, "S100MINE")
    assert result["status"] == "unavailable", result
    assert "不足" in result["text"]

    def broken():
        raise RuntimeError("SECRET994 を含む接続エラー")

    result = module.get_accumulated_document(
        CODE, "S100MINE", db=broken)
    assert result["status"] == "unavailable", result
    assert "SECRET994" not in result["text"]
    assert "SECRET994" not in str(result.get("reason"))

    analysis_db.execute(
        "DROP TABLE edinet_issuer_document_rows,"
        " edinet_issuer_documents,"
        " edinet_issuer_document_targets, edinet_documents CASCADE")
    analysis_db.commit()
    result = module.get_accumulated_document(
        CODE, "S100MINE", db=_factory)
    assert result["status"] == "unavailable", result
    assert "不足" in result["text"]


class _CountingCursor:
    def __init__(self, cursor, queries):
        self._cursor = cursor
        self._queries = queries

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._queries.append(str(sql))
        return self._cursor.execute(sql, params)

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()


class _CountingConn:
    """クエリ数を数える接続ラッパー（N+1・書き込みの確認用）。"""

    def __init__(self, conn, queries):
        self._conn = conn
        self._queries = queries

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._conn.rollback()
        return False

    def execute(self, sql, params=None):
        self._queries.append(str(sql))
        return self._conn.execute(sql, params)

    def cursor(self, **kwargs):
        return _CountingCursor(self._conn.cursor(**kwargs),
                               self._queries)

    def rollback(self):
        self._conn.rollback()

    def commit(self):
        self._conn.commit()

    def close(self):
        self._conn.close()


def test_document_reads_are_bounded_and_read_only(analysis_db):
    module = _module()
    base = datetime(2026, 1, 1, 9, 0, tzinfo=JST)
    for i in range(15):
        _seed(analysis_db, f"S100CNT{i:02d}", doc_type_code="180",
              submit=base + timedelta(days=i),
              rows=[{"value_text": f"共通語 {i}-{j}",
                     "item_name": "項目"} for j in range(6)])

    def run(call, limit):
        queries = []

        def factory():
            return _CountingConn(_factory(), queries)

        result = call(factory)
        assert result["status"] == "ok", result
        assert len(queries) <= limit, queries
        for sql in queries:
            head = sql.strip().split(None, 1)[0].upper()
            assert head in ("SELECT", "WITH", "SHOW"), sql
        return result

    run(lambda db: module.fetch_document_index(CODE, db=db), 6)
    run(lambda db: module.search_accumulated_documents(
        CODE, "共通語", db=db), 6)
    run(lambda db: module.get_accumulated_document(
        CODE, "S100CNT14", db=db), 4)


# ------------------------------------------------- 文脈への索引の線引き

def _fake_fetchers(calls=None):
    def jgb_fetcher():
        return {"reference_date": date(2026, 12, 10),
                "yield_percent": 1.234,
                "source_url": "https://example.invalid/jgb.csv",
                "fallback": False}

    def edinet_fetcher(code):
        # 既定呼び出し形の維持: qualitative_item_keys を渡さない。
        if calls is not None:
            calls.append(code)
        return {"status": "ok", "stock_code": code,
                "text": "財務系列です。", "reason": None,
                "series": {"annual": [], "interim": None}}

    def jquants_fetcher(code):
        return {"status": "missing", "text": "業績予想はありません。",
                "reason": "未蓄積", "forecast": None}

    return {"jgb_fetcher": jgb_fetcher,
            "edinet_fetcher": edinet_fetcher,
            "jquants_fetcher": jquants_fetcher}


def _append(**kwargs):
    try:
        return ai_context.append_context_values(
            "## 基本情報", CODE, **_fake_fetchers(), **kwargs)
    except TypeError as e:
        raise AssertionError(
            "append_context_values が include_document_index /"
            f" document_index_fetcher を受け取れません: {e}")


def test_append_context_values_default_has_no_document_index(
        monkeypatch):
    calls = []
    monkeypatch.setattr(
        ai_context, "fetch_document_index",
        lambda code: calls.append(code) or {
            "status": "ok", "stock_code": code,
            "text": "索引です。", "reason": None})
    fetchers = _fake_fetchers()
    context = ai_context.append_context_values(
        "## 基本情報", CODE, **fetchers)
    assert "蓄積書類索引" not in context, context
    assert calls == []
    # 明示的に無効化しても同じで、取得関数は呼ばれない。
    context = _append(
        include_document_index=False,
        document_index_fetcher=lambda code: calls.append(code))
    assert "蓄積書類索引" not in context, context
    assert calls == []


def test_append_context_values_includes_document_index():
    seen = []

    def index_fetcher(code):
        seen.append(code)
        return {"status": "ok", "stock_code": code,
                "text": "索引の本文です。", "reason": None}

    context = _append(include_document_index=True,
                      document_index_fetcher=index_fetcher)
    assert seen == [CODE]
    assert "## 蓄積書類索引" in context, context
    assert "索引の本文です。" in context
    assert "財務系列です。" in context

    # 蓄積なし・取得不可でも節として不足を明示し、他は落とさない。
    for status, text in (
            ("no_documents", "蓄積書類はありません。不足として明示"),
            ("unavailable", "取得できませんでした。不足として明示")):
        context = _append(
            include_document_index=True,
            document_index_fetcher=lambda code, s=status, t=text: {
                "status": s, "stock_code": code, "text": t,
                "reason": "理由"})
        assert "## 蓄積書類索引" in context, context
        assert text in context, context
        assert "財務系列です。" in context


def test_append_context_values_document_index_failure_and_timeout(
        monkeypatch):
    events = []
    monkeypatch.setattr(
        ai_context, "emit_event",
        lambda event, **attrs: events.append((event, attrs)))

    def broken(code):
        raise RuntimeError("索引取得の失敗994")

    context = _append(include_document_index=True,
                      document_index_fetcher=broken)
    section = context.split("## 蓄積書類索引", 1)[1]
    assert "不足" in section and "推測" in section, context
    assert "財務系列です。" in context
    failures = [attrs for event, attrs in events
                if event == "ai_context.context_values_failed"]
    assert failures and failures[0].get("code") == CODE, events

    def slow(code):
        time.sleep(0.4)
        return {"status": "ok", "stock_code": code,
                "text": "遅い索引です。", "reason": None}

    started = time.monotonic()
    context = _append(include_document_index=True,
                      document_index_fetcher=slow,
                      timeout_seconds=0.05)
    elapsed = time.monotonic() - started
    assert elapsed < 0.35, elapsed
    section = context.split("## 蓄積書類索引", 1)[1]
    assert "不足" in section, context
    assert "遅い索引です。" not in context
    assert "財務系列です。" in context


def test_append_context_values_document_index_runs_in_parallel():
    barrier = threading.Barrier(4)

    def wait():
        barrier.wait(timeout=3)

    def jgb_fetcher():
        wait()
        return {"reference_date": date(2026, 12, 10),
                "yield_percent": 1.234,
                "source_url": "https://example.invalid/jgb.csv",
                "fallback": False}

    def edinet_fetcher(code):
        wait()
        return {"status": "ok", "stock_code": code,
                "text": "財務系列です。", "reason": None,
                "series": {"annual": [], "interim": None}}

    def jquants_fetcher(code):
        wait()
        return {"status": "missing", "text": "業績予想はありません。",
                "reason": "未蓄積", "forecast": None}

    def index_fetcher(code):
        wait()
        return {"status": "ok", "stock_code": code,
                "text": "索引の本文です。", "reason": None}

    context = ai_context.append_context_values(
        "## 基本情報", CODE, jgb_fetcher=jgb_fetcher,
        edinet_fetcher=edinet_fetcher,
        jquants_fetcher=jquants_fetcher,
        include_document_index=True,
        document_index_fetcher=index_fetcher, timeout_seconds=5)
    assert "索引の本文です。" in context, context
    assert "財務系列です。" in context, context


def test_append_context_values_default_index_fetcher(monkeypatch):
    calls = []
    monkeypatch.setattr(
        ai_context, "fetch_document_index",
        lambda code: calls.append(code) or {
            "status": "ok", "stock_code": code,
            "text": "既定の索引です。", "reason": None})
    context = _append(include_document_index=True)
    assert calls == [CODE]
    assert "既定の索引です。" in context, context


class _FakeCursor:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class _FakeConn:
    def execute(self, sql, params=None):
        if "ai_skills" in sql:
            return _FakeCursor({"id": 1, "markdown":
                                "---\nname: test-skill-994\n"
                                "description: テスト用\n---\n本文"})
        if "ai_connections" in sql:
            return _FakeCursor(
                {"id": 2, "name": "接続", "model": "model"})
        return _FakeCursor({"id": 3})

    def commit(self):
        pass


@contextmanager
def _fake_db():
    yield _FakeConn()


def test_consultation_route_enables_document_index(monkeypatch):
    from fastapi import BackgroundTasks

    from app.routes import ai_consultations as route

    calls = []
    monkeypatch.setattr(route, "db", _fake_db)
    monkeypatch.setattr(route, "stock_exists", lambda conn, code: True)
    monkeypatch.setattr(
        route, "build_context", lambda conn, code: "## 基本情報")
    monkeypatch.setattr(
        route, "collect_indicator_inputs", lambda conn, code: {})
    monkeypatch.setattr(
        route, "append_context_values",
        lambda context, code, **kwargs: calls.append(kwargs)
        or context)
    monkeypatch.setattr(
        route, "consultation_out", lambda row: {"id": row["id"]})
    monkeypatch.setattr(route, "emit_event", lambda *a, **k: None)
    route.api_ai_consultations_create(
        route.ConsultationIn(code=CODE, skill_id=1,
                             connection_id=2, request="相談"),
        BackgroundTasks())
    assert calls
    assert calls[0].get("include_document_index") is True, calls
    # 定性情報の拡張範囲（#993）も維持する。
    assert calls[0].get("qualitative_item_keys"), calls


def test_screening_does_not_enable_document_index(monkeypatch):
    calls = []
    monkeypatch.setattr(ai_screening, "db", _fake_db)
    monkeypatch.setattr(
        ai_screening, "build_context",
        lambda conn, code: "## 基本情報")
    monkeypatch.setattr(
        ai_screening, "collect_indicator_inputs",
        lambda conn, code: {})
    monkeypatch.setattr(
        ai_screening, "append_context_values",
        lambda context, code, **kwargs: calls.append(kwargs)
        or context)
    monkeypatch.setattr(
        ai_screening, "_post_chat", lambda *a, **k: {})
    monkeypatch.setattr(
        ai_screening, "_extract_answer",
        lambda body: "点数：1\n理由：確認")
    ai_screening._evaluate_stock(
        CODE, {"tools_enabled": False}, "評価", lambda: False)
    assert calls
    assert calls[0].get("include_document_index") is not True, calls


# ------------------------------------------- ツール定義・案内・配線

def _definitions_by_name():
    return {d["function"]["name"]: d["function"]
            for d in TOOL_DEFINITIONS}


def test_tool_definitions_for_document_tools():
    by_name = _definitions_by_name()
    assert {"web_search", "web_fetch", "read_result",
            "get_jgb_10y_yield", "get_edinet_financial_series",
            "calculate", "search_edinet_documents",
            "get_edinet_document"} <= set(by_name), by_name

    search = by_name["search_edinet_documents"]
    params = search["parameters"]
    assert set(params["properties"]) == {
        "stock_code", "query", "doc_type_code"}, params
    assert set(params["required"]) == {"stock_code", "query"}
    assert params["properties"]["stock_code"]["type"] == "string"
    assert params["properties"]["query"]["type"] == "string"
    assert params["properties"]["doc_type_code"]["type"] == "string"
    desc = search["description"]
    for word in ("蓄積", "対象銘柄", "項目名", "要素ID", "値",
                 "10書類", "5行", "300"):
        assert word in desc, (word, desc)

    get = by_name["get_edinet_document"]
    params = get["parameters"]
    assert set(params["properties"]) == {
        "stock_code", "doc_id", "offset"}, params
    assert set(params["required"]) == {"stock_code", "doc_id"}
    assert params["properties"]["doc_id"]["type"] == "string"
    assert params["properties"]["offset"]["type"] == "integer"
    desc = get["description"]
    for word in ("蓄積", "対象銘柄", "8000", "offset"):
        assert word in desc, (word, desc)

    # 最終フェーズは calculate だけのまま。
    assert {d["function"]["name"]
            for d in CALCULATE_TOOL_DEFINITIONS} == {"calculate"}
    # 1段目をWebだけに絞る経路（保有株のニュース・優待取得）へ
    # 新ツールを漏らさない。
    from app.core import ai_benefit_fetch, ai_ir_check
    stage1 = {d["function"]["name"]
              for d in ai_ir_check._STAGE1_TOOL_DEFINITIONS}
    assert stage1 == {"web_search", "web_fetch"}, stage1
    benefit = {d["function"]["name"]
               for d in ai_benefit_fetch._TOOL_DEFINITIONS}
    assert benefit == {"web_search", "web_fetch"}, benefit


def test_prompt_guidance_order_for_document_tools():
    guidance = build_system_instruction(
        tools_enabled=True, max_tool_rounds=7)
    assert "search_edinet_documents" in guidance
    assert "get_edinet_document" in guidance
    search_at = guidance.index("search_edinet_documents")
    get_at = guidance.index("get_edinet_document", search_at)
    web_at = guidance.index("web_search", get_at)
    assert search_at < get_at < web_at, guidance
    segment = guidance[max(0, search_at - 200):web_at + 100]
    assert "不足" in segment, segment
    assert re.search(r"まず|前に|優先", segment), segment
    # 文脈にある数値を探し直さない原則は変えない。
    assert "文脈にある数値" in guidance
    assert "探し直" in guidance
    # ツール無効時は案内自体を出さない。
    plain = build_system_instruction(tools_enabled=False)
    assert "search_edinet_documents" not in plain
    assert "get_edinet_document" not in plain
    assert "文脈にある数値" in plain


def test_execute_tool_document_search_and_get(
        analysis_db, monkeypatch):
    _seed(analysis_db, "S100TOOL1", doc_type_code="180",
          doc_description=SECRET_DESC,
          rows=[{"value_text": f"売上は増加しました {SECRET_VALUE}",
                 "item_name": "業績の概況"}])
    _seed(analysis_db, "S100TOOL090", doc_type_code="090",
          status="no_csv",
          reason="書類CSVが無いため蓄積できません",
          doc_description="訂正発行登録書")
    monkeypatch.setenv("ANALYSIS_DATABASE_URL", _analysis_url())
    events = []
    monkeypatch.setattr(
        ai_tools, "emit_event",
        lambda event, **attrs: events.append((event, attrs)))

    # スクリーニング経路と同じ consultation_id=None でも使える。
    result = ai_tools.execute_tool(
        "search_edinet_documents",
        {"stock_code": CODE, "query": "売上 増加"},
        consultation_id=None)
    assert "S100TOOL1" in result and SECRET_VALUE in result, result
    search_events = [attrs for event, attrs in events
                     if event == "ai_tool.search_edinet_documents"]
    assert len(search_events) == 1, events
    attrs = search_events[0]
    assert attrs.get("success") is True, attrs
    assert attrs.get("stock_code") == CODE, attrs
    assert attrs.get("status") == "ok", attrs
    assert attrs.get("result_chars") == len(result), attrs
    assert SECRET_VALUE not in repr(events)
    assert SECRET_DESC not in repr(events)

    events.clear()
    result = ai_tools.execute_tool(
        "get_edinet_document",
        {"stock_code": CODE, "doc_id": "S100TOOL1", "offset": "0"},
        consultation_id=42)
    assert SECRET_VALUE in result, result
    get_events = [attrs for event, attrs in events
                  if event == "ai_tool.get_edinet_document"]
    assert len(get_events) == 1, events
    attrs = get_events[0]
    assert attrs.get("success") is True, attrs
    assert attrs.get("consultation_id") == 42, attrs
    assert attrs.get("stock_code") == CODE, attrs
    assert attrs.get("status") == "ok", attrs
    assert attrs.get("result_chars") == len(result), attrs
    assert SECRET_VALUE not in repr(events)
    assert SECRET_DESC not in repr(events)

    # 状態が ok でない書類は、不足の明示として成功に記録する。
    events.clear()
    result = ai_tools.execute_tool(
        "get_edinet_document",
        {"stock_code": CODE, "doc_id": "S100TOOL090"},
        consultation_id=42)
    assert "CSV" in result and "不足" in result, result
    attrs = [a for e, a in events
             if e == "ai_tool.get_edinet_document"][0]
    assert attrs.get("success") is True, attrs
    assert attrs.get("status") in ("not_stored", "no_csv"), attrs


def test_execute_tool_document_errors_are_logged(
        analysis_db, monkeypatch):
    _seed(analysis_db, "S100TOOL1", doc_type_code="180",
          rows=[{"value_text": SECRET_VALUE, "item_name": "項目"}])
    monkeypatch.setenv("ANALYSIS_DATABASE_URL", _analysis_url())
    events = []
    monkeypatch.setattr(
        ai_tools, "emit_event",
        lambda event, **attrs: events.append((event, attrs)))

    result = ai_tools.execute_tool(
        "search_edinet_documents",
        {"stock_code": CODE, "query": "項目",
         "doc_type_code": "120"},
        consultation_id=7)
    assert "エラー" in result, result
    assert SECRET_VALUE not in result
    attrs = [a for e, a in events
             if e == "ai_tool.search_edinet_documents"][0]
    assert attrs.get("success") is False, attrs
    assert attrs.get("severity") == "ERROR", attrs
    assert attrs.get("status") == "invalid", attrs
    assert SECRET_VALUE not in repr(events)

    events.clear()
    result = ai_tools.execute_tool(
        "get_edinet_document",
        {"stock_code": CODE, "doc_id": "S100NOPE99"},
        consultation_id=7)
    assert "対象銘柄の蓄積書類として見つかりません" in result, result
    attrs = [a for e, a in events
             if e == "ai_tool.get_edinet_document"][0]
    assert attrs.get("success") is False, attrs
    assert attrs.get("severity") == "ERROR", attrs
    assert attrs.get("status") == "not_found", attrs
    assert SECRET_VALUE not in repr(events)

    # 一致なしは失敗ではなく、不足の明示として成功に記録する。
    events.clear()
    result = ai_tools.execute_tool(
        "search_edinet_documents",
        {"stock_code": CODE, "query": "存在しない語994"},
        consultation_id=7)
    assert "不足" in result, result
    attrs = [a for e, a in events
             if e == "ai_tool.search_edinet_documents"][0]
    assert attrs.get("success") is True, attrs
    assert attrs.get("status") == "no_matches", attrs
