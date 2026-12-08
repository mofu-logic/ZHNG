"""銘柄マスタ名の優先表示（2026-12-08 ろじさん決定）。

仕様:
1. 注文と株式イベント画面（/orders-and-stock-events）の買い注文・
   売り注文の一覧で表示する銘柄名は、登録時のコピー
   （buy_lots.name／sales.name）ではなく、銘柄マスタ stocks.name の
   現在名を優先する。マスタに無いコードの場合は従来どおり登録時の
   名前を表示する（フォールバック）。
2. 銘柄名でのソートは、表示される名前（解決後の名前）で並ぶ。
3. 削除確認などで使う行データの名前（削除ボタンの data-name）も、
   表示と同じ解決後の名前になる。

検証は画面の行フラグメント
（GET /orders-and-stock-events/buys/rows、
 GET /orders-and-stock-events/sales/rows の HTML 応答）で行う。
"""
import re


def _seed_stock(db, code, name):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
        (code, name),
    )
    db.commit()


def _seed_buy(db, code, name):
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " executed_shares, order_start_date, executed_date, status,"
        " account_type) VALUES (%s, %s, 1000, 100, 100,"
        " '2026-01-10', '2026-02-01', '約定済', '特定')",
        (code, name),
    )
    db.commit()


def _seed_sale(db, code, name):
    db.execute(
        "INSERT INTO sales(code, name, sell_price, sell_shares,"
        " executed_shares, order_start_date, executed_date,"
        " account_type, profit, status) VALUES (%s, %s, 1100, 100,"
        " 100, '2026-02-10', '2026-02-15', '特定', 10000, '約定済')",
        (code, name),
    )
    db.commit()


def _display_names(fragment):
    return re.findall(r'<span class="name">([^<]*)</span>', fragment)


def _delete_names(fragment):
    return re.findall(r'data-del="(?:buys|sales)"[^>]*data-name="([^"]*)"',
                      fragment)


def _codes(fragment):
    return re.findall(r"quote/(\d{4})", fragment)


def _buy_fragment(client, **params):
    r = client.get("/orders-and-stock-events/buys/rows", params=params)
    assert r.status_code == 200, r.text
    return r.text


def _sale_fragment(client, **params):
    r = client.get("/orders-and-stock-events/sales/rows", params=params)
    assert r.status_code == 200, r.text
    return r.text


# ------------------------------------------------------------- 買い

def test_buy_rows_display_master_name_not_registered_name(client, db):
    _seed_stock(db, "8001", "マスタ現在名")
    _seed_buy(db, "8001", "登録時の名前")
    body = _buy_fragment(client)
    assert _display_names(body) == ["マスタ現在名"]
    # 削除確認などで使う行データの名前も解決後の名前になる。
    assert _delete_names(body) == ["マスタ現在名"]
    assert "登録時の名前" not in body


def test_buy_rows_fallback_to_registered_name_when_no_master(client, db):
    # マスタに無いコードでは登録時の名前を表示する。
    _seed_buy(db, "8009", "登録時の名前")
    body = _buy_fragment(client)
    assert _display_names(body) == ["登録時の名前"]
    assert _delete_names(body) == ["登録時の名前"]


def test_buy_rows_sort_by_resolved_master_name(client, db):
    # 登録時名の順（アルファ=8001 < ガンマ=8002）と解決後の順
    # （アルファ=8002 < ガンマ=8001）が逆になる組み合わせ。
    _seed_stock(db, "8001", "ガンマ")
    _seed_stock(db, "8002", "アルファ")
    _seed_buy(db, "8001", "アルファ")
    _seed_buy(db, "8002", "ガンマ")
    body = _buy_fragment(client, sort="name", dir="asc")
    assert _display_names(body) == ["アルファ", "ガンマ"]
    assert _codes(body) == ["8002", "8001"]
    body = _buy_fragment(client, sort="name", dir="desc")
    assert _codes(body) == ["8001", "8002"]


# ------------------------------------------------------------- 売り

def test_sale_rows_display_master_name_not_registered_name(client, db):
    _seed_stock(db, "8001", "マスタ現在名")
    _seed_sale(db, "8001", "登録時の名前")
    body = _sale_fragment(client)
    assert _display_names(body) == ["マスタ現在名"]
    # 削除確認などで使う行データの名前も解決後の名前になる。
    assert _delete_names(body) == ["マスタ現在名"]
    assert "登録時の名前" not in body


def test_sale_rows_fallback_to_registered_name_when_no_master(client, db):
    # マスタに無いコードでは登録時の名前を表示する。
    _seed_sale(db, "8009", "登録時の名前")
    body = _sale_fragment(client)
    assert _display_names(body) == ["登録時の名前"]
    assert _delete_names(body) == ["登録時の名前"]


def test_sale_rows_sort_by_resolved_master_name(client, db):
    # 登録時名の順（アルファ=8001 < ガンマ=8002）と解決後の順
    # （アルファ=8002 < ガンマ=8001）が逆になる組み合わせ。
    _seed_stock(db, "8001", "ガンマ")
    _seed_stock(db, "8002", "アルファ")
    _seed_sale(db, "8001", "アルファ")
    _seed_sale(db, "8002", "ガンマ")
    body = _sale_fragment(client, sort="name", dir="asc")
    assert _display_names(body) == ["アルファ", "ガンマ"]
    assert _codes(body) == ["8002", "8001"]
    body = _sale_fragment(client, sort="name", dir="desc")
    assert _codes(body) == ["8001", "8002"]
