"""Issue #962: stock_list_view.is_holding を落とすマイグレーション。

is_holding は本番未使用（保有画面は holdings との結合、購入候補は
is_candidate で絞る）ため、VIEW 定義から外す。downgrade では
0067 の定義（is_holding あり）に戻り、再 upgrade でも壊れない。
"""
from conftest import run_alembic, scratch_db_url

_PREV = "0067_stock_list_view"


def _columns(conn):
    return [r[0] for r in conn.execute(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_name = 'stock_list_view'"
        " ORDER BY ordinal_position").fetchall()]


def _rows(conn):
    return {r[0]: r[1:] for r in conn.execute(
        "SELECT code, total_shares, is_candidate"
        " FROM stock_list_view").fetchall()}


def test_migration_drops_is_holding_and_downgrade_restores(scratch_db):
    url = scratch_db_url(scratch_db.info.dbname)
    run_alembic(url, "upgrade", _PREV)
    scratch_db.execute(
        "INSERT INTO stocks(code, name) VALUES"
        " ('9999', '保有銘柄'), ('8888', '候補銘柄'),"
        " ('7777', '優待だけ銘柄')")
    scratch_db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('9999', '特定', 800, 100)")
    scratch_db.execute("INSERT INTO candidates(code) VALUES ('8888')")
    scratch_db.execute(
        "INSERT INTO benefits(code, benefit_status)"
        " VALUES ('7777', 'あり')")
    scratch_db.commit()
    assert "is_holding" in _columns(scratch_db)

    run_alembic(url, "upgrade", "head")
    assert "is_holding" not in _columns(scratch_db)
    # 母集団と残りの列の意味は変わらない。
    assert _rows(scratch_db) == {
        "9999": (100, False),
        "8888": (None, True),
        "7777": (None, False),
    }

    # VIEW を読んだトランザクションを閉じないと DROP VIEW が
    # ロック待ちになるため、マイグレーション前に確定させる。
    scratch_db.commit()
    run_alembic(url, "downgrade", _PREV)
    assert "is_holding" in _columns(scratch_db)
    flags = dict(scratch_db.execute(
        "SELECT code, is_holding FROM stock_list_view").fetchall())
    assert flags == {"9999": True, "8888": False, "7777": False}

    # 再 upgrade でも同じ形に戻る（再実行で壊れない）。
    scratch_db.commit()
    run_alembic(url, "upgrade", "head")
    assert "is_holding" not in _columns(scratch_db)
    assert _rows(scratch_db)["9999"] == (100, False)

    # stamp を 0066 へ戻して head を当て直す再適用でも壊れない
    # （0067 の CREATE OR REPLACE が列名付け替えで失敗しない）。
    scratch_db.commit()
    run_alembic(url, "stamp", "0066_per_disc_date")
    run_alembic(url, "upgrade", "head")
    assert "is_holding" not in _columns(scratch_db)
    assert _rows(scratch_db)["9999"] == (100, False)
