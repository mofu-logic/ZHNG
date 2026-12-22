"""Issue #631: 銘柄名はEDINET最新提出者名を正とする。

仕様:
- 銘柄名の正は、EDINET蓄積の発行者本人の提出（有価証券報告書・
  四半期／半期報告書・臨時報告書とその訂正、書類種別
  120/130/140/150/160/170/180/190。対象種別は #633 で
  19種別へ拡大し、追加分は test_edinet_doctypes_633.py で
  固定する）のうち最新の提出者名から
  法人格「株式会社」（前置・後置）を除いた正式名とする。
  大量保有報告書（350）等、提出者が発行者と限らない書類は使わない。
  提出者名が空・空白のみ・法人格だけの提出も使わない。
- EDINETで引けない銘柄だけ、J-Quants銘柄マスタや相場表由来
  マスタ（quotation_master）で名前を補う。
- 市場・業種の反映は現行どおり変えない。画面の見え方も変えない。

このテストが固定する契約（実装担当向け）:
- 夜間反映（jquants_apply.apply_jquants_updates）: 登録済み銘柄の
  名前は EDINET > J-Quantsマスタ > 既存名 の順で決める。
  J-Quantsマスタにある銘柄でも、EDINETで引ければEDINETの名前で
  更新する（12週間遅延のマスタ名で新しい社名を巻き戻さない）。
  EDINETで引けなければ従来どおりJ-Quantsマスタの名前を反映する。
  どちらでも引けない場合は既存名を変えず、相場表の略称
  （short_name）では上書きしない（#587の規則を維持）。
  市場・業種は従来どおり、J-Quantsマスタがあればマスタから、
  無ければ相場表由来マスタから反映する（業種「その他」で既存
  業種を消さない規則も含む）。
- 新規登録の解決（stock_resolve.resolve_stock_info）: 名前は
  EDINET > 既存stocks > J-Quantsマスタ > 相場表由来マスタの
  略称 の順で決める。既存銘柄でもEDINETで引ければEDINETの名前を
  返し、EDINETで引けなければ既存名をJ-Quantsマスタ名で置き換え
  ない（既存名の保護は現行どおり）。未登録銘柄はEDINETで引けな
  ければJ-Quantsマスタ、それも無ければ相場表の略称で補う。
  市場・業種の優先順位（既存stocks → J-Quantsマスタ → 相場表
  由来マスタ、項目ごとに空だけ下位で埋める）は現行どおり。
- edinet_documents テーブル自体が無い場合も失敗せず、EDINETで
  引けないものとして下位の名前で補う（現行の落とし方を維持）。
- docs/data-sources.md の旧い優先順位の記述（J-Quantsマスタに
  ある銘柄の名前はEDINETで置き換えない等）は実態に合わせて
  同じPRで更新する（同文書の冒頭の約束どおり）。

固定しないこと:
- EDINETにだけあって既存・J-Quants・相場表のどこにも無いコードを
  解決できるようにするか（市場が引けないため、現行の
  「見つかりません」エラーとの兼ね合いは仕様に無い）。
- 相場表取り込み時（quotations.store.store_rows）の名前の扱い
  （現行どおり略称で上書きしない。名前の更新は夜間反映と解決が
  担う）。
- 名前解決プレビュー（GET /api/v1/stocks/resolve/{code}）が既存
  銘柄について保存済みの名前をそのまま返す現行の形。

解析用DBは既存テスト（test_freshness_587 等）の流儀に従い、
本体テストDB名に "_analysis" を付けた別DBを使う。
実時刻・実ネットワークには依存しない。
"""
import asyncio
from datetime import date
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from conftest import (
    DB_AVAILABLE,
    TEST_DB_URL,
    scratch_db_url,
    use_real_resolve_stock_info,
)

SNAP = date(2026, 12, 17)


# ------------------------------------------------------------------ 共通

def _seed_stock(db, code, name, market=None, industry=None):
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, %s, %s, %s)", (code, name, market, industry))
    db.commit()


def _stock(db, code):
    return db.execute(
        "SELECT name, market, industry FROM stocks WHERE code = %s",
        (code,)).fetchone()


def _seed_quotation_master(db, code, market, segment, industry,
                           short_name="略称"):
    db.execute(
        "INSERT INTO quotation_master(code, market, segment, category,"
        " industry, short_name, snap_date)"
        " VALUES (%s, %s, %s, NULL, %s, %s, %s)",
        (code, market, segment, industry, short_name, SNAP))
    db.commit()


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


def _seed_jquants_master(analysis_db, entries):
    """entries: (code, name, market_name, sector33_name) の一覧。"""
    from app.jquants_master import (
        ensure_master_schema, parse_master_payload, store_master_rows)
    ensure_master_schema(analysis_db)
    payload = {"data": [
        {"Date": "2026-09-25", "Code": f"{code}0", "CoName": name,
         "MktNm": market_name, "S33Nm": sector}
        for code, name, market_name, sector in entries]}
    store_master_rows(analysis_db, parse_master_payload(payload))
    analysis_db.commit()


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


def _apply(db, analysis_db):
    from app.jquants_apply import apply_jquants_updates
    return apply_jquants_updates(db, analysis_db)


def _conn_ctx(conn):
    class _Ctx:
        def __enter__(self):
            return conn

        def __exit__(self, *exc):
            return False
    return _Ctx()


def _resolve(db, analysis_db, monkeypatch, code):
    from app import stock_resolve
    monkeypatch.setattr(
        stock_resolve, "_analysis_db", lambda: _conn_ctx(analysis_db))
    monkeypatch.setattr(
        stock_resolve, "_main_db", lambda: _conn_ctx(db))
    use_real_resolve_stock_info(monkeypatch)
    return asyncio.run(
        stock_resolve.resolve_stock_info(code, allow_no_price=True))


# ---------------------------------------------------------- 夜間反映

def test_apply_edinet_name_wins_over_jquants_master(db, analysis_db):
    # J-Quantsマスタにある銘柄でも、名前はEDINET発行者本人の
    # 最新提出者名（法人格除去）を正とする。市場・業種は現行
    # どおりJ-Quantsマスタから反映し、相場表由来マスタでは
    # 上書きしない
    _seed_stock(db, "1234", "旧名称", "名証（メイン）", "小売業")
    _seed_quotation_master(db, "1234", "名証", "メイン", "小売業",
                           short_name="旧略称")
    _seed_jquants_master(
        analysis_db, [("1234", "マスタ旧名称", "プライム", "化学")])
    _seed_edinet(analysis_db, [
        ("1234", "120", "2025-06-25 15:00+09", "株式会社旧名称"),
        ("1234", "180", "2026-12-01 15:00+09", "株式会社新名称"),
        # 大量保有報告書は提出者が発行者と限らないため使わない
        ("1234", "350", "2026-12-10 15:00+09", "大株主ファンド株式会社"),
    ])
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "1234").values()) == (
        "新名称", "東証（プライム）", "化学")


def test_apply_jquants_name_used_when_edinet_missing(db, analysis_db):
    # EDINETに発行者提出が無い銘柄だけ、J-Quantsマスタの名前で
    # 補う（市場・業種もマスタから、現行どおり）
    _seed_stock(db, "1234", "旧名称", "名証（メイン）", "小売業")
    _seed_jquants_master(
        analysis_db, [("1234", "マスタ名称", "プライム", "化学")])
    _seed_edinet(analysis_db, [
        ("9999", "120", "2026-06-25 15:00+09", "株式会社無関係銘柄")])
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "1234").values()) == (
        "マスタ名称", "東証（プライム）", "化学")


def test_apply_jquants_name_used_when_edinet_unusable(db, analysis_db):
    # 発行者提出でない・提出者名が空／空白のみ／法人格だけの
    # 場合はEDINETで引けないものとして、J-Quantsマスタの名前で
    # 補う
    cases = [
        ("1111", [("1111", "350", "2026-11-01 15:00+09",
                   "大株主ファンド株式会社")]),
        ("2222", [("2222", "120", "2026-06-25 15:00+09", "")]),
        ("3333", [("3333", "120", "2026-06-25 15:00+09", " ")]),
        ("4444", [("4444", "120", "2026-06-25 15:00+09", "株式会社")]),
    ]
    for code, _rows in cases:
        _seed_stock(db, code, "旧名称", "東証", "小売業")
    _seed_jquants_master(analysis_db, [
        (code, f"マスタ名称{code}", "プライム", "化学")
        for code, _rows in cases])
    _seed_edinet(analysis_db, [
        row for _code, rows in cases for row in rows])
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    for code, _rows in cases:
        assert _stock(db, code)["name"] == f"マスタ名称{code}"


def test_apply_edinet_name_without_jquants_keeps_quotation_market(
        db, analysis_db):
    # J-Quantsマスタに無い銘柄は従来どおりEDINETの名前を使い、
    # 市場・業種は相場表由来マスタで埋める（#587の維持確認）
    _seed_stock(db, "8228", "(株)マルイチ", "名証", None)
    _seed_quotation_master(db, "8228", "名証", "メイン", "卸売業",
                           short_name="マルイチ産商")
    _seed_edinet(analysis_db, [
        ("8228", "180", "2026-04-01 15:00+09", "マルイチ産商株式会社")])
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "8228").values()) == (
        "マルイチ産商", "名証（メイン）", "卸売業")


def test_apply_keeps_existing_name_without_edinet_and_jquants(
        db, analysis_db):
    # EDINETでもJ-Quantsマスタでも引けない場合は既存名を変えず、
    # 相場表の略称では上書きしない。市場・業種は相場表由来
    # マスタで埋める（現行どおり）
    _seed_stock(db, "2928", "ＲＩＺＡＰグループ", "札証", None)
    _seed_quotation_master(db, "2928", "札証", "アンビシャス",
                           "小売業", short_name="ＲＩＺＡＰ Ｇ")
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "2928").values()) == (
        "ＲＩＺＡＰグループ", "札証（アンビシャス）", "小売業")


def test_apply_edinet_table_missing_falls_back_to_jquants(
        db, analysis_db):
    # edinet_documents テーブル自体が無くても夜間反映は失敗せず、
    # J-Quantsマスタの名前で補う
    _seed_stock(db, "1234", "旧名称", "名証（メイン）", "小売業")
    _seed_jquants_master(
        analysis_db, [("1234", "マスタ名称", "プライム", "化学")])
    analysis_db.execute("DROP TABLE IF EXISTS edinet_documents")
    analysis_db.commit()
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "1234").values()) == (
        "マスタ名称", "東証（プライム）", "化学")


def test_apply_edinet_name_keeps_other_industry_rule(db, analysis_db):
    # 市場・業種の現行規則は名前の出所が変わっても維持する:
    # J-Quantsの業種「その他」では既存業種（REIT等）を消さず、
    # 市場区分「その他」は「東証」と表示する
    _seed_stock(db, "8951", "旧投資法人", "東証", "REIT")
    _seed_jquants_master(
        analysis_db, [("8951", "マスタ旧名称", "その他", "その他")])
    _seed_edinet(analysis_db, [
        ("8951", "120", "2026-06-25 15:00+09", "新名称投資法人")])
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "8951").values()) == (
        "新名称投資法人", "東証", "REIT")


# ------------------------------------------------------ 新規登録の解決

def test_resolve_edinet_name_wins_over_jquants_and_quotation(
        db, analysis_db, monkeypatch):
    # 未登録銘柄でも名前はEDINET最新提出者名（後置の法人格も
    # 除去）を正とし、J-Quantsマスタ名・相場表の略称では
    # 置き換えない。市場・業種は現行どおりJ-Quantsマスタを
    # 相場表由来マスタより優先する
    _seed_quotation_master(db, "1234", "名証", "メイン", "小売業",
                           short_name="旧略称")
    _seed_jquants_master(
        analysis_db, [("1234", "マスタ旧名称", "プライム", "化学")])
    _seed_edinet(analysis_db, [
        ("1234", "120", "2025-06-25 15:00+09", "旧名称株式会社"),
        ("1234", "140", "2026-11-10 15:00+09", "新名称株式会社"),
    ])
    market, name, _price, fields = _resolve(
        db, analysis_db, monkeypatch, "1234")
    assert (market, name) == ("東証（プライム）", "新名称")
    assert fields["業種"] == "化学"


def test_resolve_edinet_name_wins_over_existing_stock(
        db, analysis_db, monkeypatch):
    # 既存銘柄でも名前はEDINET最新提出者名を正とする。
    # 市場・業種は現行どおり既存stocksの値を優先する
    _seed_stock(db, "1234", "旧名称", "名証（メイン）", "卸売業")
    _seed_jquants_master(
        analysis_db, [("1234", "マスタ旧名称", "プライム", "化学")])
    _seed_edinet(analysis_db, [
        ("1234", "180", "2026-12-01 15:00+09", "株式会社新名称")])
    market, name, _price, fields = _resolve(
        db, analysis_db, monkeypatch, "1234")
    assert (market, name) == ("名証（メイン）", "新名称")
    assert fields["業種"] == "卸売業"


def test_resolve_jquants_name_when_edinet_missing(
        db, analysis_db, monkeypatch):
    # EDINETで引けない未登録銘柄はJ-Quantsマスタの名前で補い、
    # 相場表の略称では置き換えない
    _seed_quotation_master(db, "1234", "名証", "メイン", "小売業",
                           short_name="略称")
    _seed_jquants_master(
        analysis_db, [("1234", "マスタ名称", "プライム", "化学")])
    _seed_edinet(analysis_db, [
        ("1234", "350", "2026-11-01 15:00+09",
         "大株主ファンド株式会社")])
    market, name, _price, fields = _resolve(
        db, analysis_db, monkeypatch, "1234")
    assert (market, name) == ("東証（プライム）", "マスタ名称")
    assert fields["業種"] == "化学"


def test_resolve_quotation_short_name_when_only_quotation(
        db, analysis_db, monkeypatch):
    # EDINETでもJ-Quantsマスタでも引けない未登録銘柄は、
    # 相場表由来マスタの略称で補う（市場・業種も相場表由来）
    _seed_quotation_master(db, "8228", "名証", "メイン", "卸売業",
                           short_name="マルイチ産商")
    market, name, _price, fields = _resolve(
        db, analysis_db, monkeypatch, "8228")
    assert (market, name) == ("名証（メイン）", "マルイチ産商")
    assert fields["業種"] == "卸売業"


def test_resolve_existing_name_kept_when_edinet_missing(
        db, analysis_db, monkeypatch):
    # EDINETで引けない既存銘柄の名前は、J-Quantsマスタ名で
    # 置き換えない（既存名の保護は現行どおり。夜間反映とは
    # 役割が違う）
    _seed_stock(db, "1234", "既存名称", "名証（メイン）", "卸売業")
    _seed_jquants_master(
        analysis_db, [("1234", "マスタ名称", "プライム", "化学")])
    market, name, _price, fields = _resolve(
        db, analysis_db, monkeypatch, "1234")
    assert (market, name) == ("名証（メイン）", "既存名称")
    assert fields["業種"] == "卸売業"


def test_resolve_edinet_table_missing_falls_back_to_jquants(
        db, analysis_db, monkeypatch):
    # edinet_documents テーブル自体が無くても解決は失敗せず、
    # J-Quantsマスタの名前で補う
    _seed_jquants_master(
        analysis_db, [("1234", "マスタ名称", "プライム", "化学")])
    analysis_db.execute("DROP TABLE IF EXISTS edinet_documents")
    analysis_db.commit()
    market, name, _price, fields = _resolve(
        db, analysis_db, monkeypatch, "1234")
    assert (market, name) == ("東証（プライム）", "マスタ名称")
    assert fields["業種"] == "化学"


# ------------------------------------------------------------------ 文書

def test_docs_no_longer_describe_old_name_priority():
    # 取得元一覧の旧い優先順位（J-Quantsマスタにある銘柄の
    # 名前はEDINETで置き換えない／相場表由来の場合だけEDINETを
    # 使う）の記述を残さない。文言そのものは固定しない
    sources = (
        Path(__file__).resolve().parent.parent
        / "docs" / "data-sources.md").read_text(encoding="utf-8")
    assert "EDINET" in sources and "提出者" in sources
    assert "J-Quants銘柄マスタにある銘柄の名前は置き換えない" \
        not in sources
    assert "銘柄名が相場表由来になる場合だけ" not in sources
