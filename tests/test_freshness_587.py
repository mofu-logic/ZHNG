"""Issue #587: 銘柄名・市場・業種の鮮度を上げる。

仕様:
- 相場表取り込み時（quotations.store.store_rows）に、登録済み銘柄の
  市場・業種を stocks へ反映する。反映対象は取り込んだ行に含まれる
  登録済み銘柄で、現在の stocks.market が空、または取り込み市場名で
  始まる銘柄のみ（重複上場で他市場の相場表が主市場の表示を
  上書きしない）。市場表示は「市場（区分）」形式（区分が無ければ
  市場名のみ）。業種は行の業種で更新し、業種が無い行では既存業種を
  消さない。業種表記は既存の対応表（INDUSTRY_ALIASES）で正式名へ
  寄せる。既存マスタ（quotation_master、市場ごと）より古い日付の
  取り込みでは反映しない。未登録銘柄は stocks に作らない。
  銘柄名は相場表の略称で上書きしない。
- 夜間反映（jquants_apply.apply_jquants_updates）で、登録銘柄の
  名前を EDINET 最新提出者名で更新する（当初は J-Quants
  マスタに無い銘柄だけだったが、Issue #631 で全銘柄へ広げ、
  EDINET を名前の正とした）。出所は解析用DB edinet_documents
  の発行者本人の提出（stock_resolve の既存規則と同じ書類
  種別・法人格「株式会社」除去・最新提出）。EDINETで引けない
  場合は、J-Quantsマスタにある銘柄はマスタの名前で補い、
  マスタにも無い銘柄は既存の名前を変えない。
- 相場表由来の業種の正式名化（INDUSTRY_ALIASES）は取り込み時
  反映・夜間反映・新規登録の解決で揃える。quotation_master に
  別名表記（情報・通信等）が入っていても、夜間反映が正式名化
  済みの業種を別名表記へ戻したり、新規登録が別名表記で
  登録したりしない。
- 空白・空文字の前処理も3経路で揃える。区分・業種の前後空白は
  除去し、空文字・空白のみの業種は「業種が無い」として既存業種を
  消さず、空白のみの区分は市場名のみとし、空白のみの
  stocks.market は空として取り込み時反映の対象にする。

解析用DBは既存テスト（test_jquants_487 等）の流儀に従い、
本体テストDB名に "_analysis" を付けた別DBを使う。
実時刻・実ネットワークには依存しない。
"""
import asyncio
from datetime import date

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from app.quotations import store as qstore
from app.quotations.parse_common import QuotationRow
from conftest import (
    DB_AVAILABLE,
    TEST_DB_URL,
    scratch_db_url,
    use_real_resolve_stock_info,
)

SNAP = date(2026, 12, 17)


# ------------------------------------------------------------------ 共通

def _row(code, segment=None, industry=None, short_name="略称",
         category=None, close=1000):
    return QuotationRow(
        code=code, open=close, high=close, low=close, close=close,
        prev_close=close, volume=100, traded=True,
        short_name=short_name, segment=segment, category=category,
        industry=industry)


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
                           snap_date=SNAP, short_name="略称"):
    db.execute(
        "INSERT INTO quotation_master(code, market, segment, category,"
        " industry, short_name, snap_date)"
        " VALUES (%s, %s, %s, NULL, %s, %s, %s)",
        (code, market, segment, industry, short_name, snap_date))
    db.commit()


# ------------------------------------------------------ 相場表取り込み反映

def test_store_rows_updates_market_and_industry_of_registered(db):
    _seed_stock(db, "1301", "極洋", "東証（スタンダード）", "小売業")
    # 取り込んだ行に含まれない登録銘柄は変えない
    _seed_stock(db, "9999", "対象外銘柄", "東証", "化学")
    counts = qstore.store_rows(db, "東証", SNAP, [
        _row("1301", segment="プライム", industry="卸売業",
             short_name="極洋略称"),
        # 未登録銘柄は stocks に作らない
        _row("8888", segment="プライム", industry="化学"),
    ])
    db.commit()
    assert counts["row_count"] == 2
    stock = _stock(db, "1301")
    # 区分の変更も同じ市場の取り込みで反映する。名前は略称で
    # 上書きしない
    assert tuple(stock.values()) == ("極洋", "東証（プライム）", "卸売業")
    assert _stock(db, "8888") is None
    assert tuple(_stock(db, "9999").values()) == (
        "対象外銘柄", "東証", "化学")


@pytest.mark.parametrize("empty_market", [None, "", " "])
def test_store_rows_fills_empty_market_from_any_market(db, empty_market):
    # 市場が空（空白のみを含む）の登録銘柄は、取り込んだ市場の
    # 表示で埋める
    _seed_stock(db, "8228", "マルイチ産商", empty_market, None)
    qstore.store_rows(db, "名証", SNAP, [
        _row("8228", segment="メイン", industry="卸売業")])
    db.commit()
    assert tuple(_stock(db, "8228").values()) == (
        "マルイチ産商", "名証（メイン）", "卸売業")


def test_store_rows_other_market_does_not_overwrite_main_market(db):
    # 重複上場: 主市場が東証の銘柄を名証の相場表で上書きしない
    # （市場表示も業種も主市場のまま）
    _seed_stock(db, "6623", "愛知電", "東証（プライム）", "電気機器")
    qstore.store_rows(db, "名証", SNAP, [
        _row("6623", segment="メイン", industry="小売業")])
    db.commit()
    assert tuple(_stock(db, "6623").values()) == (
        "愛知電", "東証（プライム）", "電気機器")


def test_store_rows_without_segment_and_industry(db):
    # 区分が無ければ市場名のみ。業種が無い行では既存業種を消さない
    _seed_stock(db, "1306", "指数投信銘柄", "東証（プライム）", "化学")
    qstore.store_rows(db, "東証", SNAP, [
        _row("1306", segment=None, industry=None,
             category="内国投資信託受益証券")])
    db.commit()
    assert tuple(_stock(db, "1306").values()) == (
        "指数投信銘柄", "東証", "化学")


@pytest.mark.parametrize("raw,expected", [
    ("情報・通信", "情報・通信業"),
    ("証券業", "証券、商品先物取引業"),
    ("REIT銘柄一覧", "REIT"),
])
def test_store_rows_normalizes_industry_aliases(db, raw, expected):
    # 業種表記は INDUSTRY_ALIASES で正式名へ寄せて保存する
    _seed_stock(db, "1234", "別名テスト", "東証", "化学")
    qstore.store_rows(db, "東証", SNAP, [
        _row("1234", segment="プライム", industry=raw)])
    db.commit()
    assert _stock(db, "1234")["industry"] == expected
    assert _stock(db, "1234")["market"] == "東証（プライム）"


def test_store_rows_older_than_existing_master_does_not_reflect(db):
    # 既存マスタより古い日付の取り込みでは stocks も巻き戻さない
    # （quotation_master を巻き戻さない既存規則と揃える）
    _seed_stock(db, "8228", "マルイチ産商", "名証（メイン）", "卸売業")
    _seed_quotation_master(db, "8228", "名証", "メイン", "卸売業",
                           snap_date=date(2026, 12, 17))
    qstore.store_rows(db, "名証", date(2026, 12, 16), [
        _row("8228", segment="ネクスト", industry="小売業")])
    db.commit()
    assert tuple(_stock(db, "8228").values()) == (
        "マルイチ産商", "名証（メイン）", "卸売業")
    master = db.execute(
        "SELECT segment, industry, snap_date FROM quotation_master"
        " WHERE code = '8228' AND market = '名証'").fetchone()
    assert tuple(master.values()) == (
        "メイン", "卸売業", date(2026, 12, 17))


def test_store_rows_same_date_as_existing_master_reflects(db):
    # 同日の再取り込み（訂正版）は古い取り込みではないので反映する
    _seed_stock(db, "8228", "マルイチ産商", "名証（メイン）", "卸売業")
    _seed_quotation_master(db, "8228", "名証", "メイン", "卸売業",
                           snap_date=SNAP)
    qstore.store_rows(db, "名証", SNAP, [
        _row("8228", segment="ネクスト", industry="小売業")])
    db.commit()
    assert tuple(_stock(db, "8228").values()) == (
        "マルイチ産商", "名証（ネクスト）", "小売業")


def test_store_rows_older_than_other_market_master_still_reflects(db):
    # 古さの判定は取り込み市場ごとの既存マスタに対して行う。
    # 他市場の新しいマスタがあるだけでは反映を止めない
    _seed_stock(db, "1301", "極洋", "東証", "小売業")
    _seed_quotation_master(db, "1301", "名証", "メイン", "小売業",
                           snap_date=date(2026, 12, 18))
    qstore.store_rows(db, "東証", SNAP, [
        _row("1301", segment="プライム", industry="卸売業")])
    db.commit()
    assert tuple(_stock(db, "1301").values()) == (
        "極洋", "東証（プライム）", "卸売業")


# ---------------------------------------------------------- 夜間反映（EDINET）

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


def test_apply_updates_name_from_latest_edinet_issuer(db, analysis_db):
    # J-Quantsマスタに無い銘柄は、発行者本人の最新提出の提出者名
    # （法人格除去）で名前を更新する。市場・業種は従来どおり
    # 相場表由来マスタで埋める
    _seed_stock(db, "8228", "(株)マルイチ", "名証", None)
    _seed_quotation_master(db, "8228", "名証", "メイン", "卸売業")
    _seed_jquants_master(
        analysis_db, [("9999", "無関係銘柄", "プライム", "化学")])
    _seed_edinet(analysis_db, [
        ("8228", "120", "2025-06-25 15:00+09", "株式会社旧名称"),
        ("8228", "180", "2026-04-01 15:00+09", "株式会社マルイチ産商"),
        # 大量保有報告書は提出者が発行者と限らないため使わない
        ("8228", "350", "2026-11-01 15:00+09", "大株主ファンド株式会社"),
        # 提出者名が空の提出も使わない
        ("8228", "120", "2026-12-01 15:00+09", ""),
    ])
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "8228").values()) == (
        "マルイチ産商", "名証（メイン）", "卸売業")


def test_apply_edinet_name_strips_suffix_and_works_without_quotation(
        db, analysis_db):
    # 後置の法人格も除く。相場表由来マスタに無い銘柄でも名前は
    # 更新し、市場・業種は既存のまま変えない
    _seed_stock(db, "2928", "(株)ＲＩＺＡＰ", "札証", "小売業")
    _seed_edinet(analysis_db, [
        ("2928", "160", "2026-10-15 15:00+09",
         "ＲＩＺＡＰグループ株式会社")])
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "2928").values()) == (
        "ＲＩＺＡＰグループ", "札証", "小売業")


def test_apply_edinet_all_issuer_doc_types(db, analysis_db):
    # 既存の対象種別（120/130/140/150/160/170/180/190）が
    # 引き続き発行者本人の提出として扱われること。#633 で
    # 加えた11種別は test_edinet_doctypes_633.py で固定する
    doc_types = ("120", "130", "140", "150",
                 "160", "170", "180", "190")
    codes = [f"100{i}" for i in range(len(doc_types))]
    for code in codes:
        _seed_stock(db, code, "旧名称", "名証", "化学")
    _seed_edinet(analysis_db, [
        (code, doc_type, "2026-06-25 15:00+09", f"株式会社新名称{code}")
        for code, doc_type in zip(codes, doc_types)])
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    for code in codes:
        assert _stock(db, code)["name"] == f"新名称{code}"


def test_apply_edinet_name_for_alphanumeric_code(db, analysis_db):
    _seed_stock(db, "641A", "旧名称", "東証（グロース）", "サービス業")
    _seed_edinet(analysis_db, [
        ("641A", "120", "2026-06-25 15:00+09", "株式会社上場直後")])
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert _stock(db, "641A")["name"] == "上場直後"


def test_apply_keeps_name_when_edinet_cannot_be_resolved(db, analysis_db):
    # 発行者提出が無い・提出者名が法人格だけ・蓄積に無い銘柄は
    # 既存の名前を変えない
    _seed_stock(db, "6076", "(株)アメイズ", "福証", "サービス業")
    _seed_stock(db, "1111", "法人格だけ銘柄", "福証", "化学")
    _seed_stock(db, "2222", "蓄積なし銘柄", "札証", "小売業")
    _seed_edinet(analysis_db, [
        ("6076", "350", "2026-11-01 15:00+09", "大株主ファンド株式会社"),
        ("1111", "120", "2026-06-25 15:00+09", "株式会社"),
    ])
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert _stock(db, "6076")["name"] == "(株)アメイズ"
    assert _stock(db, "1111")["name"] == "法人格だけ銘柄"
    assert _stock(db, "2222")["name"] == "蓄積なし銘柄"


def test_apply_keeps_name_when_edinet_table_missing(db, analysis_db):
    # edinet_documents テーブル自体が無くても夜間反映は失敗せず、
    # 名前は既存のまま（stock_resolve の既存規則と揃える）
    _seed_stock(db, "6076", "(株)アメイズ", "福証", None)
    _seed_quotation_master(db, "6076", "福証", "本則", "サービス業")
    analysis_db.execute("DROP TABLE IF EXISTS edinet_documents")
    analysis_db.commit()
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "6076").values()) == (
        "(株)アメイズ", "福証（本則）", "サービス業")


def test_apply_edinet_name_wins_over_jquants_master(db, analysis_db):
    # Issue #631 で反転: J-Quantsマスタにある銘柄でも、名前は
    # EDINETのより新しい提出者名を正とする（市場・業種は
    # 従来どおりマスタから反映する）
    _seed_stock(db, "1234", "旧名称", "名証", "小売業")
    _seed_jquants_master(
        analysis_db, [("1234", "正式名称", "プライム", "化学")])
    _seed_edinet(analysis_db, [
        ("1234", "180", "2026-12-01 15:00+09", "株式会社別名称")])
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "1234").values()) == (
        "別名称", "東証（プライム）", "化学")


# ------------------------------------ 相場表由来業種の正式名化の一致

_ALIASES = [
    ("情報・通信", "情報・通信業"),
    ("証券業", "証券、商品先物取引業"),
    ("REIT銘柄一覧", "REIT"),
]


@pytest.mark.parametrize("raw,expected", _ALIASES)
def test_apply_normalizes_quotation_industry_aliases(
        db, analysis_db, raw, expected):
    # 夜間反映でも相場表由来の業種を正式名へ寄せる。取り込み時
    # 反映で正式名化した業種を、quotation_master の別名表記へ
    # 戻さない
    _seed_stock(db, "1234", "別名テスト", "東証（プライム）", expected)
    _seed_quotation_master(db, "1234", "東証", "プライム", raw)
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "1234").values()) == (
        "別名テスト", "東証（プライム）", expected)


def _conn_ctx(conn):
    class _Ctx:
        def __enter__(self):
            return conn

        def __exit__(self, *exc):
            return False
    return _Ctx()


@pytest.mark.parametrize("raw,expected", _ALIASES)
def test_resolve_normalizes_quotation_industry_aliases(
        db, analysis_db, monkeypatch, raw, expected):
    # 新規登録の解決でも相場表由来の業種を正式名へ寄せて返す
    from app import stock_resolve
    from app.jquants_fins import ensure_jquants_schema
    ensure_jquants_schema(analysis_db)
    analysis_db.commit()
    _seed_quotation_master(
        db, "1234", "東証", "プライム", raw, short_name="別名テスト")
    monkeypatch.setattr(
        stock_resolve, "_analysis_db", lambda: _conn_ctx(analysis_db))
    monkeypatch.setattr(
        stock_resolve, "_main_db", lambda: _conn_ctx(db))
    use_real_resolve_stock_info(monkeypatch)
    market, name, price, fields = asyncio.run(
        stock_resolve.resolve_stock_info("1234", allow_no_price=True))
    assert market == "東証（プライム）"
    assert name == "別名テスト"
    assert fields["業種"] == expected


# -------------------------------------- 空白・空文字の前処理の一致

@pytest.mark.parametrize("blank_industry", ["", " "])
def test_apply_quotation_blank_industry_keeps_existing(
        db, analysis_db, blank_industry):
    # 夜間反映でも、空文字・空白のみの業種は「業種が無い」として
    # 既存業種を上書きしない。区分の前後空白も除去する
    _seed_stock(db, "1234", "空白テスト", "東証", "化学")
    _seed_quotation_master(
        db, "1234", "東証", " プライム ", blank_industry)
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "1234").values()) == (
        "空白テスト", "東証（プライム）", "化学")


def test_apply_quotation_padded_alias_and_segment_normalized(
        db, analysis_db):
    # 空白付きの別名業種も正式名へ寄せ、区分の空白も表示に入れない
    _seed_stock(db, "1234", "空白テスト", "東証", "化学")
    _seed_quotation_master(
        db, "1234", "東証", " プライム ", " 情報・通信 ")
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "1234").values()) == (
        "空白テスト", "東証（プライム）", "情報・通信業")


def test_apply_quotation_blank_segment_is_market_only(db, analysis_db):
    # 空白のみの区分は区分が無いものとして市場名のみにする
    _seed_stock(db, "1234", "空白テスト", "東証（プライム）", "小売業")
    _seed_quotation_master(db, "1234", "東証", " ", "化学")
    result = _apply(db, analysis_db)
    assert result["ng"] == 0
    assert tuple(_stock(db, "1234").values()) == (
        "空白テスト", "東証", "化学")


def test_resolve_quotation_padded_alias_and_segment_normalized(
        db, analysis_db, monkeypatch):
    # 新規登録の解決でも空白付きの区分・別名業種を寄せて返す
    # （3経路の前処理を揃える守りのテスト）
    from app import stock_resolve
    from app.jquants_fins import ensure_jquants_schema
    ensure_jquants_schema(analysis_db)
    analysis_db.commit()
    _seed_quotation_master(
        db, "1234", "東証", " プライム ", " 情報・通信 ",
        short_name="空白テスト")
    monkeypatch.setattr(
        stock_resolve, "_analysis_db", lambda: _conn_ctx(analysis_db))
    monkeypatch.setattr(
        stock_resolve, "_main_db", lambda: _conn_ctx(db))
    use_real_resolve_stock_info(monkeypatch)
    market, name, price, fields = asyncio.run(
        stock_resolve.resolve_stock_info("1234", allow_no_price=True))
    assert market == "東証（プライム）"
    assert name == "空白テスト"
    assert fields["業種"] == "情報・通信業"
