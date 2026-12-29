"""Issue #114 PR1 レビュー要対応（B-1／B-2）の回帰テスト。

A-1（候補の配当変化を _store_quote で記録する経路）は、
配当変化の記録が jquants_apply へ移り _store_quote 自体が
デッドコードとして除去されたため、テストも除去した。
"""
from conftest import seed_settings, seed_dividend


def _seed_stock(db, code, name):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, %s)"
        " ON CONFLICT(code) DO NOTHING",
        (code, name, "東証"),
    )
    db.commit()


def test_judgment_editor_initial_values_are_stock_judgments_only(client, db):
    # B-1: stock_judgments に行が無ければ編集初期値は空。
    # 方針は銘柄に対して1つで、買い履歴の複写は無い（#582）。
    _seed_stock(db, "9999", "テスト銘柄")
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, %s, 800, 100)",
        ("9999", "特定"),
    )
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " executed_date, account_type, status)"
        " VALUES (%s, %s, 800, 100, %s, %s, %s)",
        ("9999", "テスト銘柄", "2026-01-01", "特定", "約定済"),
    )
    db.commit()
    seed_settings(db)
    page = client.get("/").text
    # 方針が未設定なら表示は空（買い履歴からの合成はしない）。
    assert '<td class="nowrap">配当</td>' not in page
    # 2026-12-08 の操作整理で、判断の編集ダイアログと JUDGMENTS の
    # 埋め込みは保有銘柄一覧から無くなった。編集初期値が
    # stock_judgments のみを正とすることは銘柄詳細画面側のテストで
    # 担保する。ここでは合成表示が無いことだけを確認する。
    assert "const JUDGMENTS" not in page


def test_master_filtered_empty_message(client, db):
    # B-2 の前提だったサーバ側フィルタは #252 で廃止された:
    # benefit_only=1 を付けてもサーバは絞り込まず、全行とともに
    # 返すため、絞り込み結果用の空文言も「まだありません」も
    # 出ない（クライアント側で絞った結果の表示は JS 側の責務）。
    _seed_stock(db, "8888", "銘柄8888")
    seed_dividend(db, "8888", 40)
    db.execute(
        "INSERT INTO benefits(code, benefit_status)"
        " VALUES ('8888', 'あり')")
    db.commit()
    page = client.get("/master?benefit_only=1").text
    assert "銘柄8888" in page
    assert "条件に合う銘柄がありません。" not in page
    # 空状態注記はその場更新のため常設するが、行があるときは
    # hidden で表示されない（#832）。
    assert 'id="mf-none-note" hidden' in page


def test_master_truly_empty_message(client, db):
    # B-2: マスタ自体が空のときは従来の文言のまま。
    page = client.get("/master").text
    assert "配当・優待マスタはまだありません。" in page
