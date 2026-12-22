"""Issue #633: EDINET最新提出者名を引く書類種別を広げる。

仕様:
- 銘柄名の正（#631、stock_resolve.edinet_formal_name。夜間反映と
  新規登録の解決で共用）として引く「発行者本人の提出」の書類種別を、
  既存の 120/130/140/150/160/170/180/190 に加えて
  030/040/080/090/100/135/136/220/230/235/236 へ広げる。
  対象はこの19種別ちょうどとし、列挙に無い種別は対象にしない。
- 次の種別は使わない: 200/210（親会社等状況報告書。提出者は
  親会社）、240〜310（公開買付関係）、350/360（大量保有）。
  提出者が発行者本人と限らないため。
- 背景: 社名変更後の提出が発行登録書（080）で、既存の対象種別
  だけでは変更前の提出者名が使われ続けていた。
- 最新の提出を選ぶ規則・法人格「株式会社」の除去・提出者名が
  空等の提出を使わない規則・引けない場合の下位での補いは
  #631 の現行どおり変えない。市場・業種の反映も変えない。

このテストが固定する契約（実装担当向け）:
- 追加する11種別はそれぞれ、既存種別の古い提出より新しい提出が
  あれば、その提出者名（法人格除去）が正式名になる。
- 既存の8種別は従来どおり対象のまま。
- 対象外の種別だけの提出では正式名は引けず（None）、対象種別の
  提出より新しくても正式名を置き換えない。
- 夜間反映（jquants_apply.apply_jquants_updates）でも、社名変更後
  の提出が発行登録書（080）だけの銘柄は新しい名前へ更新され、
  12週間遅延のJ-Quantsマスタの旧名で巻き戻らない。市場・業種は
  現行どおりJ-Quantsマスタから反映する。
- docs/data-sources.md の対象書類の列挙（有価証券報告書・
  四半期／半期報告書・臨時報告書とその訂正だけ）は、広げた
  実態に合わせて同じPRで更新する（同文書の冒頭の約束どおり）。

固定しないこと:
- ADR 033 等の文書の扱い（adr-authoring のルールに従い実装側で
  判断する）。ただし対象種別の説明が実態と食い違う記述
  （stock_resolve のモジュール説明文・定数のコメント、
  既存テスト冒頭の種別列挙等）は実態に合わせること。

解析用DBは既存テスト（test_edinet_name_631 等）の流儀に従い、
本体テストDB名に "_analysis" を付けた別DBを使う。
実時刻・実ネットワークには依存しない。
"""
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from conftest import DB_AVAILABLE, TEST_DB_URL, scratch_db_url

# 既存の対象（#631）と、今回加える対象
EXISTING_DOC_TYPES = (
    "120", "130", "140", "150", "160", "170", "180", "190")
ADDED_DOC_TYPES = (
    "030", "040", "080", "090", "100",
    "135", "136", "220", "230", "235", "236")
# 使わない種別: 親会社等状況報告書・公開買付関係・大量保有
EXCLUDED_DOC_TYPES = (
    "200", "210",
    "240", "250", "260", "270", "280", "290", "300", "310",
    "350", "360")
# 対象の列挙に無い種別（対象は19種別ちょうど）
UNLISTED_DOC_TYPES = ("010", "020", "050", "060", "070", "110")


# ------------------------------------------------------------------ 共通

def _analysis_test_db_url():
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    return scratch_db_url(f"{base}_analysis")


def _ensure_analysis_test_db():
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = "postgres"
    with psycopg.connect(make_conninfo(**parts),
                         autocommit=True) as admin:
        exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s",
            (f"{base}_analysis",)).fetchone()
        if not exists:
            admin.execute(f'CREATE DATABASE "{base}_analysis"')


@pytest.fixture()
def analysis_db():
    """解析用テストDB（本体とは別DB）への接続。蓄積テーブルは空。"""
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    _ensure_analysis_test_db()
    conn = psycopg.connect(_analysis_test_db_url(), row_factory=dict_row)
    from app.edinet_documents import ensure_schema
    from app.jquants_master import ensure_master_schema
    ensure_schema(conn)
    ensure_master_schema(conn)
    conn.commit()
    conn.execute(
        "TRUNCATE edinet_documents, jquants_equities_master,"
        " jquants_fins_summary, jquants_fetch_progress")
    conn.commit()
    yield conn
    conn.rollback()
    conn.close()


def _seed_edinet(analysis_db, rows):
    """rows: (code, doc_type_code, submit_datetime, filer_name)。"""
    from app.edinet_documents import ensure_schema
    ensure_schema(analysis_db)
    for i, (code, doc_type, submitted, filer) in enumerate(rows):
        analysis_db.execute(
            "INSERT INTO edinet_documents(doc_id, sec_code, stock_code,"
            " doc_type_code, submit_datetime, filer_name)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (f"S100TEST{i}", f"{code}0", code, doc_type, submitted,
             filer))
    analysis_db.commit()


def _formal_name(analysis_db, code="1234"):
    from app.stock_resolve import edinet_formal_name
    return edinet_formal_name(analysis_db, code)


# ---------------------------------------------------------- 対象種別

@pytest.mark.parametrize("doc_type", ADDED_DOC_TYPES)
def test_added_doc_type_is_issuer_filing(analysis_db, doc_type):
    # 追加する種別の提出は発行者本人の提出として扱い、既存種別の
    # 古い提出より新しければ、その提出者名（法人格除去）が
    # 正式名になる
    _seed_edinet(analysis_db, [
        ("1234", "120", "2025-06-25 15:00+09", "株式会社旧名称"),
        ("1234", doc_type, "2026-12-01 15:00+09",
         f"株式会社新名称{doc_type}"),
    ])
    assert _formal_name(analysis_db) == f"新名称{doc_type}"


@pytest.mark.parametrize("doc_type", EXISTING_DOC_TYPES)
def test_existing_doc_type_stays_issuer_filing(analysis_db, doc_type):
    # 既存の対象種別は従来どおり正式名の出所になる（維持確認）
    _seed_edinet(analysis_db, [
        ("1234", doc_type, "2026-06-25 15:00+09",
         f"株式会社名称{doc_type}"),
    ])
    assert _formal_name(analysis_db) == f"名称{doc_type}"


@pytest.mark.parametrize(
    "doc_type", EXCLUDED_DOC_TYPES + UNLISTED_DOC_TYPES)
def test_non_issuer_doc_type_is_not_used(analysis_db, doc_type):
    # 対象外の種別だけでは正式名は引けない（呼び出し側が下位の
    # 名前で補う）
    _seed_edinet(analysis_db, [
        ("1234", doc_type, "2026-12-01 15:00+09", "株式会社他者名称"),
    ])
    assert _formal_name(analysis_db) is None


def test_newer_excluded_doc_types_do_not_override(analysis_db):
    # 対象外の種別（親会社等状況報告書・公開買付関係・大量保有）は
    # 対象種別の提出より新しくても正式名を置き換えない
    rows = [("1234", "120", "2026-12-01 15:00+09", "株式会社新名称")]
    rows += [
        ("1234", doc_type, f"2026-12-{day:02d} 15:00+09",
         "株式会社他者名称")
        for day, doc_type in enumerate(EXCLUDED_DOC_TYPES, start=2)]
    _seed_edinet(analysis_db, rows)
    assert _formal_name(analysis_db) == "新名称"


# ---------------------------------------------------------- 夜間反映

def test_apply_name_from_registration_statement_080(db, analysis_db):
    # 社名変更後の提出が発行登録書（080）だけの銘柄は、夜間反映で
    # 新しい名前へ更新され、J-Quantsマスタの旧名で巻き戻らない。
    # 市場・業種は現行どおりJ-Quantsマスタから反映する
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, %s, %s, %s)",
        ("1234", "旧名称", "名証（メイン）", "小売業"))
    db.commit()
    from app.jquants_master import (
        ensure_master_schema, parse_master_payload, store_master_rows)
    ensure_master_schema(analysis_db)
    store_master_rows(analysis_db, parse_master_payload({"data": [{
        "Date": "2026-09-25", "Code": "12340", "CoName": "マスタ旧名称",
        "MktNm": "プライム", "S33Nm": "化学"}]}))
    analysis_db.commit()
    _seed_edinet(analysis_db, [
        ("1234", "120", "2025-06-25 15:00+09", "株式会社旧名称"),
        ("1234", "080", "2026-12-18 15:00+09", "株式会社新名称"),
    ])
    from app.jquants_apply import apply_jquants_updates
    result = apply_jquants_updates(db, analysis_db)
    assert result["ng"] == 0
    row = db.execute(
        "SELECT name, market, industry FROM stocks WHERE code = %s",
        ("1234",)).fetchone()
    assert tuple(row.values()) == ("新名称", "東証（プライム）", "化学")


# ------------------------------------------------------------------ 文書

def test_docs_no_longer_list_only_old_doc_types():
    # 取得元一覧の対象書類の列挙が旧い8種別だけのまま残らない。
    # 文言そのものは固定しない
    sources = (
        Path(__file__).resolve().parent.parent
        / "docs" / "data-sources.md").read_text(encoding="utf-8")
    assert "EDINET" in sources and "提出者" in sources
    assert ("発行者本人の提出（有価証券報告書・四半期／半期報告書・"
            "臨時報告書とその訂正）") not in sources
