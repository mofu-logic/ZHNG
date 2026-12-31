"""Issue #114 PR1 レビュー要対応（B-1／B-2）の回帰テスト。

A-1（候補の配当変化を _store_quote で記録する経路）は、
配当変化の記録が jquants_apply へ移り _store_quote 自体が
デッドコードとして除去されたため、テストも除去した。
"""
from conftest import seed_settings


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


