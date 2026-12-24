"""Issue #502 PR2: 新規登録の銘柄コード解決。

仕様記録: Issue #502 コメント 7832877849（進め方決定、PR2部分）と
7831445993（新規登録解決の現状・検証結果）。PR1（#519）で
quotation_master(code, market, segment, category, industry,
short_name, snap_date) が本体DBに保持され、登録済み銘柄への
市場・業種反映は完了済み。本PRは読み側（解決）だけを変える。

現行の解決経路（2026-12-18確認）:
- 実体は app.stock_resolve.resolve_stock_info(code, allow_no_price)。
  銘柄名・市場・業種はJ-Quants銘柄マスタ（解析用DB、東証のみ、
  12週間遅延）だけから引き、マスタに無いコードは理由付き
  RuntimeError。価格は daily_snapshots の最新終値、配当予想・
  PER・指標はJ-Quants財務サマリーから fields に入れる。
- 入口は保有追加・保有インポート、購入候補登録、
  配当・優待マスタ登録、売買・銘柄変更イベント、
  GET /api/v1/stocks/resolve/{code}（既存名優先、無ければ解決）。
  優先順位は resolve_stock_info 自体に実装し、全入口で同じ結果に
  なる形を契約とする。既存stocks行が不完全（名前・市場・業種の
  空欄、業種「その他」）な場合も、保有追加・インポート・売買
  （名前指定時を含む）・銘柄変更で解決して空欄だけを埋める
  （レビュー往復1回目。既存の空でない値は上書きしない）。

このテストが固定する契約（実装担当向け）:
- 市場・業種の優先順位は既存stocks → J-Quantsマスタ →
  相場表由来マスタで、項目ごとに空でない上位の値を正とし、
  空の項目だけ下位で埋める（名前だけある既存行でも市場・業種は
  下位から引ける）。重複上場は東証（J-Quants）を正とし、相場表
  由来で上書きしない。銘柄名の優先順位は Issue #631 で
  EDINET最新提出者名を正とする形へ変わった（下記）。
  価格・配当予想・指標は従来どおり
  daily_snapshots／J-Quants財務サマリーから引く（既存stocksが
  正でも価格・配当は解決する）。
- 相場表由来マスタの市場間優先は東証＞名証＞福証＞札証。市場
  表示は区分があれば「名証（メイン）」形式、無ければ市場名のみ。
  業種があれば fields["業種"] に入れ、無ければキー自体を入れない
  （保存側は空欄になる）。
- 銘柄名はEDINET書類蓄積（edinet_documents.filer_name）の
  発行者本人の提出から引く正式名を正とする（Issue #631 で
  相場表由来の場合だけから全銘柄へ広げた）。対象の書類種別は
  有価証券届出書・発行登録書・有価証券報告書・確認書・
  四半期報告書・半期報告書・臨時報告書・自己株券買付状況
  報告書・内部統制報告書とその訂正・追補（19種別、#633）。
  親会社等状況報告書・公開買付関係・大量保有
  報告書等、提出者が発行者と限らない書類は使わない。最新の
  発行者提出の提出者名を使い、法人格「株式会社」（前置・
  後置）は除く。引けない場合（蓄積に無い、発行者提出が無い、
  提出者名が空、edinet_documents テーブル自体が無い）は
  既存stocks → J-Quantsマスタ → 相場表の略称（short_name）の
  順で名前を補う（既存名はJ-Quantsマスタ名で置き換えない）。
  EDINETコードリストの新規取得はしない。
- 配当予想が引けない銘柄（最新予想開示に配当予想が無い2928が
  実例）は fields に配当キーを入れず、空欄で登録できる。
  古い開示の配当予想を持ち出さない（latest_forecast の従来
  契約どおり）。
- どこにも無いコードのエラーは、相場表の最新取り込み日
  （quotation_master の最大 snap_date）を添え、銘柄コードの
  確認と相場表取り込み後の再試行という対処が分かる文にする
  （良いメッセージ条件: 納得できる・対処が分かる）。相場表が
  未取り込み（マスタ空）の場合も、その旨と対処が分かる文に
  する。登録入口では従来どおり502で理由を detail に出し、
  何も登録しない。名前解決は404のまま detail に解決失敗の
  理由（取り込み日と対処）を出す。候補価格ガードは購入候補の
  登録入口のみにあり（名前解決には適用しない）、拒否は502で
  detail に implausible quote rejected を含む理由を出す。
- ETF・REIT等のカテゴリ銘柄も解決対象に含める（判断記録:
  現行のJ-Quants経路はETF・REITを除外していない。市場区分
  「その他」は「東証」。業種「その他」は空扱いとし、下位
  （相場表由来の「REIT」等）で埋め、無ければ空欄にする
  （レビュー往復1回目、ADR 025 Decision 3に合わせた）。
  相場表由来でもカテゴリで除外せず揃える。業種は保持値どおり
  REITは「REIT」、ETF系は「ETF」（#651）、出資証券・名証監理等は空欄、区分が
  無ければ市場名のみで登録可）。
- 価格が必須（allow_no_price=False）で終値が無い場合は従来
  どおり理由付き RuntimeError。allow_no_price=True では
  price=None で解決できる（保有・マスタ・売買の従来契約）。
- tests/conftest.py の解析用DBテーブル空化（jquants_* と同じ
  DOブロック）に edinet_documents を足し、テスト間で提出者名が
  漏れないようにする（このファイルの略称期待テストは自前でも
  空にする）。
- docs/data-sources.md と ARCHITECTURE.md の「新規登録は理由を
  示して中止」等の旧記述を実態に合わせる（文書テストは概念の
  有無だけを固定し、文言を過剰に固定しない）。ADR 021 の
  「新規登録できない」は当時の決定記録のため、扱いは
  adr-authoring のルールに従い実装側で判断する。

固定しないこと:
- 解析用DBへ接続できない場合に相場表由来だけで解決するか
  （現行は接続失敗で全体が失敗する。仕様に無いため現行維持を
  前提とし、変える場合は別途判断）。
- 既存stocksの「(株)」付き旧表記を正式名へ寄せるかどうか
  （既存が正のため本PRでは変えない）。
"""
import asyncio
from datetime import date
from pathlib import Path

import pytest

from conftest import use_real_resolve_stock_info
from test_jquants_487 import _row

SNAP = date(2026, 12, 17)

KNOWN = {
    # code: (market, segment, category, industry, short_name)
    "8228": ("名証", "メイン", None, "卸売業", "マルイチ産商"),
    "2928": ("札証", "アンビシャス", "単独上場", "小売業",
             "ＲＩＺＡＰ Ｇ"),
    "6076": ("福証", "本則", "単独上場", "サービス業", "アメイズ"),
}


def _conn(db):
    class _Ctx:
        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False
    return _Ctx()


def _wire(db, monkeypatch):
    """実解決をテストDBへ向け、差し替えを実体に戻す。"""
    from app import stock_resolve
    monkeypatch.setattr(stock_resolve, "_analysis_db", lambda: _conn(db))
    monkeypatch.setattr(stock_resolve, "_main_db", lambda: _conn(db))
    use_real_resolve_stock_info(monkeypatch)
    return stock_resolve


def _resolve(db, monkeypatch, code, **kwargs):
    stock_resolve = _wire(db, monkeypatch)
    kwargs.setdefault("allow_no_price", True)
    return asyncio.run(stock_resolve.resolve_stock_info(code, **kwargs))


def _seed_quotation(db, rows):
    """rows: (code, market, segment, category, industry, short_name)。"""
    for code, market, segment, category, industry, short in rows:
        db.execute(
            "INSERT INTO quotation_master(code, market, segment,"
            " category, industry, short_name, snap_date)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (code, market, segment, category, industry, short, SNAP))
    db.commit()


def _seed_known(db, *codes):
    _seed_quotation(db, [(code, *KNOWN[code]) for code in codes])


def _seed_jquants_master(db, entries):
    """entries: (code, name, market_name, sector33_name)。"""
    from app.jquants_master import (
        ensure_master_schema, parse_master_payload, store_master_rows)
    ensure_master_schema(db)
    payload = {"data": [
        {"Date": "2026-09-25", "Code": f"{code}0", "CoName": name,
         "MktNm": market_name, "S33Nm": sector}
        for code, name, market_name, sector in entries]}
    store_master_rows(db, parse_master_payload(payload))
    db.commit()


def _seed_fins(db, rows):
    from app.jquants_fins import (
        ensure_jquants_schema, parse_fins_payload, store_rows)
    ensure_jquants_schema(db)
    store_rows(db, parse_fins_payload({"data": rows}))
    db.commit()


def _seed_edinet(db, rows):
    """rows: (code, doc_type_code, submit_datetime, filer_name)。"""
    from app.edinet_documents import ensure_schema
    ensure_schema(db)
    db.execute("TRUNCATE edinet_documents")
    for i, (code, doc_type, submitted, filer) in enumerate(rows):
        db.execute(
            "INSERT INTO edinet_documents(doc_id, sec_code, stock_code,"
            " doc_type_code, submit_datetime, filer_name)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (f"S100TEST{i}", f"{code}0", code, doc_type, submitted,
             filer))
    db.commit()


def _clean_edinet(db):
    """略称を期待するテスト用にEDINET蓄積を空にする。"""
    from app.edinet_documents import ensure_schema
    ensure_schema(db)
    db.execute("TRUNCATE edinet_documents")
    db.commit()


def _seed_stock(db, code, name, market=None, industry=None):
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, %s, %s, %s)", (code, name, market, industry))
    db.commit()


def _seed_snapshot(db, code, close, prev_close=None):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES (%s, %s, %s, %s)",
        (code, SNAP, close, prev_close))
    db.commit()


def _stock(db, code):
    return db.execute(
        "SELECT name, market, industry FROM stocks WHERE code = %s",
        (code,)).fetchone()


# ------------------------------------------------------------ 既知3銘柄

def test_resolve_8228_nagoya_with_edinet_formal_name(db, monkeypatch):
    _seed_known(db, "8228")
    _seed_edinet(db, [("8228", "120", "2026-06-25 15:00+09",
                       "株式会社マルイチ産商")])
    _seed_fins(db, [_row(code="82280", disc_date="2026-08-12",
                         FDivAnn="40", FEPS="200")])
    _seed_snapshot(db, "8228", 1000, 990)
    market, name, price, fields = _resolve(db, monkeypatch, "8228")
    assert market == "名証（メイン）"
    assert name == "マルイチ産商"  # 法人格を除いた正式名
    assert price == 1000.0
    assert fields["業種"] == "卸売業"
    assert fields["1株配当（会社予想）"] == 40.0
    assert fields["配当予想開示日"] == date(2026, 8, 12)


def test_resolve_2928_sapporo_short_name_and_no_dividend(db, monkeypatch):
    _clean_edinet(db)
    _seed_known(db, "2928")
    # 最新の予想開示に配当予想が無い実例。古い開示の配当は出さない
    _seed_fins(db, [
        _row(disc_no="202602120001", code="29280",
             disc_date="2026-02-12", FDivAnn="10"),
        _row(disc_no="202608140001", code="29280",
             disc_date="2026-08-14", FDivAnn="", FDivFY=""),
    ])
    _seed_snapshot(db, "2928", 500, 490)
    market, name, price, fields = _resolve(db, monkeypatch, "2928")
    assert market == "札証（アンビシャス）"
    assert name == "ＲＩＺＡＰ Ｇ"  # EDINETが引けなければ略称
    assert price == 500.0
    assert fields["業種"] == "小売業"
    assert "1株配当（会社予想）" not in fields
    assert "配当利回り（会社予想）" not in fields


def test_resolve_2928_edinet_suffix_formal_name(db, monkeypatch):
    _seed_known(db, "2928")
    _seed_edinet(db, [("2928", "160", "2026-10-15 15:00+09",
                       "ＲＩＺＡＰグループ株式会社")])
    market, name, _price, fields = _resolve(db, monkeypatch, "2928")
    assert market == "札証（アンビシャス）"
    assert name == "ＲＩＺＡＰグループ"  # 後置の法人格も除く
    assert fields["業種"] == "小売業"


def test_resolve_6076_fukuoka_without_fins_or_price(db, monkeypatch):
    _clean_edinet(db)
    _seed_known(db, "6076")
    market, name, price, fields = _resolve(db, monkeypatch, "6076")
    assert market == "福証（本則）"
    assert name == "アメイズ"
    assert price is None  # allow_no_price では価格なしで解決できる
    assert fields["業種"] == "サービス業"
    assert "1株配当（会社予想）" not in fields


def test_resolve_tse_just_listed_from_quotation_only(db, monkeypatch):
    # 東証上場直後: J-Quantsマスタ（12週間遅延）に無く相場表にある
    _clean_edinet(db)
    _seed_quotation(db, [("641A", "東証", "グロース", "内国株式",
                          "サービス業", "上場直後テスト")])
    _seed_snapshot(db, "641A", 1500, 1400)
    market, name, price, fields = _resolve(db, monkeypatch, "641a")
    assert market == "東証（グロース）"
    assert name == "上場直後テスト"
    assert price == 1500.0
    assert fields["業種"] == "サービス業"


# ------------------------------------------------------------ 優先順位

def test_resolve_existing_stock_wins_over_jquants_and_quotation(
        db, monkeypatch):
    _seed_stock(db, "1234", "既存名称", "名証（メイン）", "卸売業")
    _seed_jquants_master(db, [("1234", "正式名称", "プライム", "化学")])
    _seed_quotation(db, [("1234", "東証", "プライム", "内国株式",
                          "化学", "略称テスト")])
    _seed_fins(db, [_row(code="12340", FDivAnn="30")])
    _seed_snapshot(db, "1234", 1000, 990)
    market, name, price, fields = _resolve(db, monkeypatch, "1234")
    assert (market, name) == ("名証（メイン）", "既存名称")
    assert fields["業種"] == "卸売業"
    # 価格・配当予想は既存が正でも従来どおり解決する
    assert price == 1000.0
    assert fields["1株配当（会社予想）"] == 30.0


def test_resolve_existing_name_only_fills_market_industry_below(
        db, monkeypatch):
    # 売買の指定名だけで作られた行（市場・業種が空）でも埋まる
    _seed_stock(db, "8228", "指定された名称")
    _seed_known(db, "8228")
    market, name, _price, fields = _resolve(db, monkeypatch, "8228")
    assert name == "指定された名称"
    assert market == "名証（メイン）"
    assert fields["業種"] == "卸売業"


def test_resolve_jquants_wins_over_quotation_duplicate(db, monkeypatch):
    # 重複上場は東証（J-Quants）を正とし、相場表由来で上書きしない
    _seed_jquants_master(db, [("1234", "正式名称", "プライム",
                               "証券･商品先物取引業")])
    _seed_quotation(db, [
        ("1234", "東証", "スタンダード", "内国株式", "化学", "略称"),
        ("1234", "名証", "メイン", None, "化学", "略称")])
    market, name, _price, fields = _resolve(db, monkeypatch, "1234")
    assert (market, name) == ("東証（プライム）", "正式名称")
    assert fields["業種"] == "証券、商品先物取引業"


@pytest.mark.parametrize("markets,expected", [
    (["名証", "福証", "札証"], "名証（メイン）"),
    (["福証", "札証"], "福証（本則）"),
    (["東証", "名証"], "東証（グロース）"),
])
def test_resolve_quotation_market_priority(db, monkeypatch, markets,
                                           expected):
    segments = {"東証": "グロース", "名証": "メイン",
                "福証": "本則", "札証": "アンビシャス"}
    _seed_quotation(db, [
        ("2345", m, segments[m], "単独上場", "化学", "優先テスト")
        for m in markets])
    market, name, _price, fields = _resolve(db, monkeypatch, "2345")
    assert market == expected
    assert name == "優先テスト"
    assert fields["業種"] == "化学"


# ------------------------------------------------------------ EDINET正式名

def test_resolve_edinet_issuer_only_and_latest_wins(db, monkeypatch):
    _seed_known(db, "8228")
    _seed_edinet(db, [
        ("8228", "120", "2025-06-25 15:00+09", "株式会社旧名称"),
        ("8228", "180", "2026-04-01 15:00+09", "株式会社マルイチ産商"),
        # 大量保有報告書は提出者が発行者と限らないため使わない
        ("8228", "350", "2026-11-01 15:00+09", "大株主ファンド株式会社"),
    ])
    _market, name, _price, _fields = _resolve(db, monkeypatch, "8228")
    assert name == "マルイチ産商"


def test_resolve_edinet_non_issuer_only_falls_back_to_short(
        db, monkeypatch):
    _seed_known(db, "6076")
    _seed_edinet(db, [
        ("6076", "350", "2026-11-01 15:00+09", "大株主ファンド株式会社"),
        ("6076", "120", "2026-06-25 15:00+09", ""),  # 提出者名が空
    ])
    _market, name, _price, _fields = _resolve(db, monkeypatch, "6076")
    assert name == "アメイズ"


def test_resolve_without_edinet_table_falls_back_to_short(db, monkeypatch):
    _seed_known(db, "6076")
    db.execute("DROP TABLE IF EXISTS edinet_documents")
    db.commit()
    _market, name, _price, _fields = _resolve(db, monkeypatch, "6076")
    assert name == "アメイズ"


# ------------------------------------------------------------ カテゴリ

@pytest.mark.parametrize("row,expected_market,expected_industry", [
    # ETF: 区分なし・業種「ETF」（#651）。市場名のみで登録可
    (("1306", "東証", None, "内国投資信託受益証券", "ETF",
      "ＮＦＴＯＰＩＸ"), "東証", "ETF"),
    # REIT: 業種は既存慣習の「REIT」
    (("8951", "東証", None, "内国投資証券", "REIT",
      "テストＲＥＩＴ"), "東証", "REIT"),
    # 名証監理銘柄: 区分・業種が拾えない形でも登録可
    (("7630", "名証", None, "監理銘柄（確認中）", None,
      "壱番屋"), "名証", None),
])
def test_resolve_category_stocks(db, monkeypatch, row, expected_market,
                                 expected_industry):
    _clean_edinet(db)
    _seed_quotation(db, [row])
    market, name, _price, fields = _resolve(db, monkeypatch, row[0])
    assert market == expected_market
    assert name == row[5]
    assert fields.get("業種") == expected_industry


# ------------------------------------------------------------ エラー

def test_resolve_unknown_code_error_has_import_date_and_action(
        db, monkeypatch):
    _seed_known(db, "8228", "2928", "6076")
    with pytest.raises(RuntimeError) as excinfo:
        _resolve(db, monkeypatch, "0000")
    message = str(excinfo.value)
    # 取り込み日を添え、コード誤りか取り込み待ちか判断できる文
    assert "2026-12-17" in message
    assert "相場表" in message
    assert "銘柄コード" in message and "確認" in message
    assert "取り込み" in message
    assert "再試行" in message or "待" in message


def test_resolve_unknown_code_error_when_quotation_empty(db, monkeypatch):
    with pytest.raises(RuntimeError) as excinfo:
        _resolve(db, monkeypatch, "0000")
    message = str(excinfo.value)
    assert "相場表" in message
    assert "取り込" in message  # 未取り込みであることが分かる
    assert "銘柄コード" in message and "確認" in message


def test_resolve_price_required_without_close_is_error(db, monkeypatch):
    _seed_known(db, "6076")
    with pytest.raises(RuntimeError, match="終値"):
        _resolve(db, monkeypatch, "6076", allow_no_price=False)


# ------------------------------------------------------------ 登録入口

def _seed_broker(db, name="テスト証券"):
    # Issue #520: 手動追加は登録済み証券会社の指定が必須。
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING",
        (name,),
    )
    db.commit()


def test_holding_create_registers_nagoya_stock(client, db, monkeypatch):
    _seed_broker(db)
    _seed_known(db, "8228")
    _seed_edinet(db, [("8228", "120", "2026-06-25 15:00+09",
                       "株式会社マルイチ産商")])
    _wire(db, monkeypatch)
    r = client.post("/api/v1/holdings", json={
        "code": "8228", "broker": "テスト証券",
        "account_type": "特定",
        "avg_price": 900, "shares": 100})
    assert r.status_code == 201, r.text
    assert tuple(_stock(db, "8228").values()) == (
        "マルイチ産商", "名証（メイン）", "卸売業")


def test_candidate_create_registers_2928_with_empty_dividend(
        client, db, monkeypatch):
    _clean_edinet(db)
    _seed_known(db, "2928")
    _seed_fins(db, [
        _row(disc_no="202602120001", code="29280",
             disc_date="2026-02-12", FDivAnn="10"),
        _row(disc_no="202608140001", code="29280",
             disc_date="2026-08-14", FDivAnn="", FDivFY=""),
    ])
    _seed_snapshot(db, "2928", 500, 490)
    _wire(db, monkeypatch)
    r = client.post("/api/v1/candidates", json={"code": "2928"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["name"] == "ＲＩＺＡＰ Ｇ"
    assert body["dividend_forecast"] is None  # 空欄で登録可
    assert tuple(_stock(db, "2928").values()) == (
        "ＲＩＺＡＰ Ｇ", "札証（アンビシャス）", "小売業")


def test_master_create_registers_6076_with_empty_dividend(
        client, db, monkeypatch):
    _clean_edinet(db)
    _seed_known(db, "6076")
    _wire(db, monkeypatch)
    r = client.post("/api/v1/dividend-benefits", json={"code": "6076"})
    assert r.status_code == 201, r.text
    assert r.json()["dividend_forecast"] is None
    assert tuple(_stock(db, "6076").values()) == (
        "アメイズ", "福証（本則）", "サービス業")


def test_buy_and_sale_resolve_unknown_regional_stock(
        client, db, monkeypatch):
    _clean_edinet(db)
    _seed_known(db, "8228", "6076")
    _wire(db, monkeypatch)
    r = client.post("/api/v1/buys", json={
        "code": "8228", "avg_price": 900, "shares": 100,
        "executed_date": "2026-12-18", "status": "約定済",
        "account_type": "特定"})
    assert r.status_code == 201, r.text
    assert r.json()["name"] == "マルイチ産商"
    assert _stock(db, "8228")["market"] == "名証（メイン）"
    # 保有のない銘柄の売りは口座区分付きだと連動チェックで
    # 422になるため、連動なし履歴として登録し解決だけを見る
    r = client.post("/api/v1/sales", json={
        "code": "6076", "buy_price": 800, "sell_price": 1000,
        "sell_shares": 100, "executed_shares": 100,
        "status": "自動"})
    assert r.status_code == 201, r.text
    assert r.json()["name"] == "アメイズ"
    assert _stock(db, "6076")["market"] == "福証（本則）"


def test_holdings_import_registers_unknown_regional_stock(
        client, db, monkeypatch):
    _clean_edinet(db)
    _seed_known(db, "8228")
    db.execute("INSERT INTO brokers(name) VALUES ('テスト証券')")
    db.commit()
    _wire(db, monkeypatch)
    csv = ("コード,口座,平均取得単価,株数\n"
           "8228,特定,900,100\n").encode("utf-8")
    r = client.post(
        "/api/v1/holdings/import",
        files={"file": ("holdings.csv", csv, "text/csv")},
        data={"code_col": "コード", "account_type_col": "口座",
              "avg_price_col": "平均取得単価", "shares_col": "株数",
              "broker": "テスト証券"})
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    assert r.json()["failed"] == 0
    assert tuple(_stock(db, "8228").values()) == (
        "マルイチ産商", "名証（メイン）", "卸売業")


def test_resolve_endpoint_and_candidate_create_regional_stock(
        client, db, monkeypatch):
    _clean_edinet(db)
    _seed_known(db, "2928")
    _seed_snapshot(db, "2928", 500, 490)
    _wire(db, monkeypatch)
    r = client.get("/api/v1/stocks/resolve/2928")
    assert r.status_code == 200, r.text
    assert r.json() == {"code": "2928", "name": "ＲＩＺＡＰ Ｇ"}
    # 名前解決だけではマスタへ登録しない（従来契約）
    assert _stock(db, "2928") is None
    # 候補登録では名前と一覧の価格（スナップショット終値）が返る
    # （旧プレビューが返していた名前・価格の検証の移行先）。
    r = client.post("/api/v1/candidates", json={"code": "2928"})
    assert r.status_code == 201, r.text
    assert r.json()["name"] == "ＲＩＺＡＰ Ｇ"
    assert r.json()["close_price"] == 500.0


def test_resolve_unknown_detail_has_date_and_action(
        client, db, monkeypatch):
    _seed_known(db, "8228")
    _wire(db, monkeypatch)
    r = client.get("/api/v1/stocks/resolve/0000")
    assert r.status_code == 404, r.text
    detail = r.json()["detail"]
    assert "2026-12-17" in detail
    assert "確認" in detail


def test_candidate_create_existing_stock_without_any_master(
        client, db, monkeypatch):
    # 既存stocksが正。J-Quantsにも相場表にも無くても登録できる
    _seed_stock(db, "7777", "既存銘柄", "名証（メイン）", "卸売業")
    _seed_snapshot(db, "7777", 1000, 990)
    _wire(db, monkeypatch)
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201, r.text
    assert r.json()["name"] == "既存銘柄"
    assert tuple(_stock(db, "7777").values()) == (
        "既存銘柄", "名証（メイン）", "卸売業")


def test_master_create_does_not_overwrite_existing_stock(
        client, db, monkeypatch):
    # 既存の正式名・市場・業種を相場表の略称等で上書きしない
    _seed_stock(db, "8228", "(株)マルイチ産商", "名証（メイン）",
                "卸売業")
    _seed_known(db, "8228")
    _wire(db, monkeypatch)
    r = client.post("/api/v1/dividend-benefits", json={"code": "8228"})
    assert r.status_code == 201, r.text
    assert tuple(_stock(db, "8228").values()) == (
        "(株)マルイチ産商", "名証（メイン）", "卸売業")


def test_register_unknown_code_502_with_date_and_nothing_stored(
        client, db, monkeypatch):
    _seed_broker(db)
    _seed_known(db, "8228")
    _wire(db, monkeypatch)
    responses = [
        client.post("/api/v1/holdings", json={
            "code": "0000", "broker": "テスト証券",
            "account_type": "特定",
            "avg_price": 900, "shares": 100}),
        client.post("/api/v1/candidates", json={"code": "0000"}),
        client.post("/api/v1/dividend-benefits", json={"code": "0000"}),
        client.post("/api/v1/buys", json={
            "code": "0000", "avg_price": 900, "shares": 100,
            "status": "約定済", "account_type": "特定"}),
    ]
    for r in responses:
        assert r.status_code == 502, r.text
        detail = r.json()["detail"]
        assert "2026-12-17" in detail
        assert "確認" in detail
    assert _stock(db, "0000") is None
    for table in ("holdings", "candidates", "benefits",
                  "buy_lots"):
        count = db.execute(
            f"SELECT count(*) c FROM {table} WHERE code = '0000'"
        ).fetchone()["c"]
        assert count == 0, table


# ------------------------------------------------------------ 文書

def test_docs_describe_new_registration_resolution():
    root = Path(__file__).resolve().parent.parent
    sources = (root / "docs" / "data-sources.md").read_text(
        encoding="utf-8")
    # 相場表由来マスタとEDINET提出者名が新規登録の解決に使われる
    assert "新規登録" in sources
    assert "相場表" in sources
    assert "EDINET" in sources and "提出者" in sources
    assert "新規登録は理由を示して中止" not in sources
    architecture = (root / "ARCHITECTURE.md").read_text(
        encoding="utf-8")
    assert "新規登録は理由を示して中止" not in architecture


# ------------------------------------------ レビュー往復1回目（#521）
# 要対応1（conftestのDROP位置）は再現手順で確認する（結果記録）。
# 推奨1: 既存行が不完全なら全入口で空欄を埋める。推奨2: 業種
# 「その他」は空扱いで下位で埋める。推奨4: 候補ヘルプ・README。

def test_resolve_jquants_other_industry_falls_to_quotation_reit(
        db, monkeypatch):
    _clean_edinet(db)
    _seed_jquants_master(db, [("8951", "テストＲＥＩＴ", "その他",
                               "その他")])
    _seed_quotation(db, [("8951", "東証", None, "内国投資証券",
                          "REIT", "テストＲＥＩＴ")])
    market, name, _price, fields = _resolve(db, monkeypatch, "8951")
    assert market == "東証"
    assert fields["業種"] == "REIT"


def test_resolve_jquants_other_industry_without_quotation_is_empty(
        db, monkeypatch):
    _seed_jquants_master(db, [("1306", "テストＥＴＦ", "その他",
                               "その他")])
    market, _name, _price, fields = _resolve(db, monkeypatch, "1306")
    assert market == "東証"
    assert "業種" not in fields


def test_resolve_existing_other_industry_filled_by_quotation(
        db, monkeypatch):
    _clean_edinet(db)
    _seed_stock(db, "8951", "テストＲＥＩＴ", "東証", "その他")
    _seed_quotation(db, [("8951", "東証", None, "内国投資証券",
                          "REIT", "テストＲＥＩＴ")])
    _market, _name, _price, fields = _resolve(db, monkeypatch, "8951")
    assert fields["業種"] == "REIT"


def test_holding_create_fills_incomplete_existing_stock(
        client, db, monkeypatch):
    _seed_broker(db)
    _clean_edinet(db)
    _seed_stock(db, "8228", "指定された名称")
    _seed_known(db, "8228")
    _wire(db, monkeypatch)
    r = client.post("/api/v1/holdings", json={
        "code": "8228", "broker": "テスト証券",
        "account_type": "特定",
        "avg_price": 900, "shares": 100})
    assert r.status_code == 201, r.text
    # 既存の名前は上書きせず、市場・業種の空欄だけ埋める
    assert tuple(_stock(db, "8228").values()) == (
        "指定された名称", "名証（メイン）", "卸売業")


def test_holding_create_fills_industry_only_gap(client, db, monkeypatch):
    _seed_broker(db)
    _clean_edinet(db)
    _seed_stock(db, "8228", "指定された名称", "名証（メイン）")
    _seed_known(db, "8228")
    _wire(db, monkeypatch)
    r = client.post("/api/v1/holdings", json={
        "code": "8228", "broker": "テスト証券",
        "account_type": "特定",
        "avg_price": 900, "shares": 100})
    assert r.status_code == 201, r.text
    assert tuple(_stock(db, "8228").values()) == (
        "指定された名称", "名証（メイン）", "卸売業")


def test_holding_create_fills_empty_name_of_regional_stock(
        client, db, monkeypatch):
    _seed_broker(db)
    _seed_stock(db, "8228", "", "名証（メイン）", "卸売業")
    _seed_known(db, "8228")
    _seed_edinet(db, [("8228", "120", "2026-06-25 15:00+09",
                       "株式会社マルイチ産商")])
    _wire(db, monkeypatch)
    r = client.post("/api/v1/holdings", json={
        "code": "8228", "broker": "テスト証券",
        "account_type": "特定",
        "avg_price": 900, "shares": 100})
    assert r.status_code == 201, r.text
    assert tuple(_stock(db, "8228").values()) == (
        "マルイチ産商", "名証（メイン）", "卸売業")


def test_holdings_import_fills_incomplete_existing_stock(
        client, db, monkeypatch):
    _clean_edinet(db)
    _seed_stock(db, "6076", "指定された名称")
    _seed_known(db, "6076")
    db.execute("INSERT INTO brokers(name) VALUES (%s)", ("テスト証券",))
    db.commit()
    _wire(db, monkeypatch)
    csv = ("コード,口座,平均取得単価,株数\n"
           "6076,特定,800,100\n").encode("utf-8")
    r = client.post(
        "/api/v1/holdings/import",
        files={"file": ("holdings.csv", csv, "text/csv")},
        data={"code_col": "コード", "account_type_col": "口座",
              "avg_price_col": "平均取得単価", "shares_col": "株数",
              "broker": "テスト証券"})
    assert r.status_code == 200, r.text
    assert r.json()["baselines"] == 1
    assert tuple(_stock(db, "6076").values()) == (
        "指定された名称", "福証（本則）", "サービス業")


def test_buy_with_supplied_name_fills_incomplete_existing_stock(
        client, db, monkeypatch):
    _clean_edinet(db)
    _seed_stock(db, "8228", "指定された名称")
    _seed_known(db, "8228")
    _wire(db, monkeypatch)
    r = client.post("/api/v1/buys", json={
        "code": "8228", "name": "指定された名称", "avg_price": 900,
        "shares": 100, "executed_date": "2026-12-18",
        "status": "約定済", "account_type": "特定"})
    assert r.status_code == 201, r.text
    assert tuple(_stock(db, "8228").values()) == (
        "指定された名称", "名証（メイン）", "卸売業")


def test_buy_and_sale_without_name_fill_incomplete_existing_stock(
        client, db, monkeypatch):
    _clean_edinet(db)
    _seed_stock(db, "8228", "指定された名称")
    _seed_stock(db, "6076", "別の指定名称")
    _seed_known(db, "8228", "6076")
    _wire(db, monkeypatch)
    r = client.post("/api/v1/buys", json={
        "code": "8228", "avg_price": 900, "shares": 100,
        "executed_date": "2026-12-18", "status": "約定済",
        "account_type": "特定"})
    assert r.status_code == 201, r.text
    assert tuple(_stock(db, "8228").values()) == (
        "指定された名称", "名証（メイン）", "卸売業")
    r = client.post("/api/v1/sales", json={
        "code": "6076", "buy_price": 800, "sell_price": 1000,
        "sell_shares": 100, "executed_shares": 100,
        "status": "自動"})
    assert r.status_code == 201, r.text
    assert tuple(_stock(db, "6076").values()) == (
        "別の指定名称", "福証（本則）", "サービス業")


def test_sale_with_supplied_name_fills_empty_name_stock(
        client, db, monkeypatch):
    # 名前が空の東証以外銘柄が売買入口でも空のまま残らない
    _clean_edinet(db)
    _seed_stock(db, "6076", "")
    _seed_known(db, "6076")
    _wire(db, monkeypatch)
    r = client.post("/api/v1/sales", json={
        "code": "6076", "name": "指定された名称", "buy_price": 800,
        "sell_price": 1000, "sell_shares": 100,
        "executed_shares": 100, "status": "自動"})
    assert r.status_code == 201, r.text
    assert tuple(_stock(db, "6076").values()) == (
        "アメイズ", "福証（本則）", "サービス業")


def test_code_change_fills_incomplete_new_code_stock(
        client, db, monkeypatch):
    _clean_edinet(db)
    _seed_stock(db, "9999", "旧テスト銘柄", "東証", "化学")
    _seed_stock(db, "8228", "指定された名称")
    _seed_known(db, "8228")
    db.execute("INSERT INTO brokers(name) VALUES (%s)", ("テスト証券",))
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s, %s, %s, 900, 100)",
        ("9999", "特定", "テスト証券"))
    db.commit()
    _wire(db, monkeypatch)
    r = client.post("/api/v1/stock-events", json={
        "kind": "code_change", "code": "9999", "new_code": "8228",
        "event_date": "2026-12-15", "allocated_shares": 100})
    assert r.status_code == 201, r.text
    assert tuple(_stock(db, "8228").values()) == (
        "指定された名称", "名証（メイン）", "卸売業")


def test_candidate_help_and_readme_describe_resolution():
    root = Path(__file__).resolve().parent.parent
    help_text = (root / "web" / "app" / "templates"
                 / "candidates.html").read_text(encoding="utf-8")
    # 東証のみと読める旧記述を残さず、相場表由来の解決に触れる
    assert "東証上場銘柄" not in help_text
    assert "相場表" in help_text
    # 取得元と解決順序の正は docs/data-sources.md。README は
    # そこへのポインタだけを持つ（#693）。
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "docs/data-sources.md" in readme
    sources = (root / "docs" / "data-sources.md").read_text(
        encoding="utf-8")
    assert "相場表由来" in sources
    assert "EDINET" in sources and "提出者" in sources
