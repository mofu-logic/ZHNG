"""Issue #865: 公的年金の受給見込額を円／月へ換算する
マイグレーションの仕様テスト。

既存の年額は現在の資産（asset_items）と名前付き保存済み
（saved_asset_state_items）の両方を12で割り、四捨五入（円単位）
で月額にする。公的年金以外の金額は変えない。downgrade は
月額を12倍して年額へ戻す（丸めで生じた数円の差は戻らない）。
"""
from conftest import run_alembic, scratch_db_url

_PREV = "0063_asset_trend_combinations"


def _amounts(conn):
    current = conn.execute(
        "SELECT kind, amount_yen FROM asset_items ORDER BY kind"
    ).fetchall()
    saved = conn.execute(
        "SELECT kind, amount_yen FROM saved_asset_state_items"
        " ORDER BY kind"
    ).fetchall()
    return dict(current), dict(saved)


def test_migration_converts_annual_to_monthly(scratch_db):
    url = scratch_db_url(scratch_db.info.dbname)
    run_alembic(url, "upgrade", _PREV)
    # 1,850,000 ÷ 12 = 154,166.66… → 四捨五入で 154,167
    scratch_db.execute(
        "INSERT INTO asset_items"
        "(category, kind, name, amount_yen, sort_order) VALUES"
        " ('pension', 'public_pension', '公的年金', 1850000, 1),"
        " ('pension', 'dc', '確定拠出年金', 3200000, 2)")
    state_id = scratch_db.execute(
        "INSERT INTO saved_asset_states(name) VALUES ('想定')"
        " RETURNING id").fetchone()[0]
    # 1,800,006 ÷ 12 = 150,000.5 → 四捨五入で 150,001
    scratch_db.execute(
        "INSERT INTO saved_asset_state_items"
        "(state_id, category, kind, name, amount_yen, sort_order)"
        " VALUES (%s, 'pension', 'public_pension', '公的年金',"
        " 1800006, 1),"
        " (%s, 'cash', 'bank_deposit', '銀行預金', 2500000, 1)",
        (state_id, state_id))
    scratch_db.commit()

    run_alembic(url, "upgrade", "head")
    current, saved = _amounts(scratch_db)
    assert current == {"public_pension": 154167, "dc": 3200000}
    assert saved == {"public_pension": 150001,
                     "bank_deposit": 2500000}

    run_alembic(url, "downgrade", _PREV)
    current, saved = _amounts(scratch_db)
    assert current == {"public_pension": 154167 * 12, "dc": 3200000}
    assert saved == {"public_pension": 150001 * 12,
                     "bank_deposit": 2500000}
