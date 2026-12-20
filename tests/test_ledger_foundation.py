"""Issue #127 基盤: 売買履歴ライフサイクル再設計の新データモデル。

今回固定するのはスキーマ上の振る舞いのみ（導出ロジック等は対象外）:

1. 証券会社マスタ brokers（name text 主キー）が新設される。
2. holding_events に新モデルの列（broker / event_date / price /
   abs_shares / abs_avg_price / corrects_event_id / voided_at /
   not_in_baseline 既定 false）が増える。
3. holding_events で差分イベント（delta_shares + price）と
   基点イベント（delta_shares 等は NULL、abs_* で表現）が両方
   表現でき、訂正は corrects_event_id で対象を指せる。kind は
   自由な文字列として種別ごとに読み戻せる。
4. holdings に broker が増え、一意キーが
   (code, account_type, broker) になる（インデックス名は
   holdings_code_account_uidx を維持、部分インデックスではない）。
5. 旧定義（2列）の一意インデックスを持つDBへ再適用すると
   3列へ張り替わる。
6. buy_lots / sales に broker が増える。
7. スキーマ適用が冪等である。

Red の確認: 実装前の現行スキーマでは brokers や新列が無いため、
各テストは「テーブル／列／インデックス定義が無い」理由で失敗する。
"""
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from conftest import (
    DB_AVAILABLE,
    TEST_DB_URL,
    run_alembic_upgrade,
    scratch_db_url,
)

NEW_EVENT_COLUMNS = {
    "broker": "text",
    "event_date": "date",
    "price": "numeric",
    "abs_shares": "integer",
    "abs_avg_price": "numeric",
    "corrects_event_id": "integer",
    "voided_at": "timestamp with time zone",
    "not_in_baseline": "boolean",
}

EVENT_KINDS = [
    "buy", "sell", "baseline", "baseline_correction",
    "correction", "ratio", "transfer", "other_acquisition",
]


# ---------------------------------------------------------------- helpers


def _conninfo(dbname):
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = dbname
    return make_conninfo(**parts)


@pytest.fixture()
def scratch_db():
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_ledger_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(_conninfo(scratch))
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def _apply_schema(conn):
    """スクラッチDBへ Alembic の baseline（upgrade head）を適用する。"""
    run_alembic_upgrade(scratch_db_url(conn.info.dbname))


def _columns(conn, table):
    return {
        row[0]: row[1]
        for row in conn.execute(
            "SELECT column_name, data_type FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        ).fetchall()
    }


def _insert_event(conn, kind="buy", **overrides):
    values = {
        "code": "9999",
        "account_type": "特定",
        "kind": kind,
        "source_type": "manual",
        "source_id": None,
        "delta_shares": 100,
        "shares_before": 0,
        "shares_after": 100,
    }
    values.update(overrides)
    cols = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    row = conn.execute(
        f"INSERT INTO holding_events ({cols}) VALUES ({marks})"
        " RETURNING id",
        tuple(values.values()),
    ).fetchone()
    conn.commit()
    return row[0]


# ---------------------------------------------------------------- brokers


def test_brokers_table_registers_name_and_rejects_duplicate(scratch_db):
    _apply_schema(scratch_db)
    cols = _columns(scratch_db, "brokers")
    assert "name" in cols, "brokers テーブル（または name 列）がありません"
    assert cols["name"] == "text"

    scratch_db.execute(
        "INSERT INTO brokers(name) VALUES (%s)", ("テスト証券",)
    )
    scratch_db.commit()
    row = scratch_db.execute(
        "SELECT name FROM brokers WHERE name = %s", ("テスト証券",)
    ).fetchone()
    assert row is not None and row[0] == "テスト証券"

    with pytest.raises(psycopg.errors.UniqueViolation):
        scratch_db.execute(
            "INSERT INTO brokers(name) VALUES (%s)", ("テスト証券",)
        )
    scratch_db.rollback()


# ----------------------------------------------------------- holding_events


def test_holding_events_has_new_model_columns(scratch_db):
    _apply_schema(scratch_db)
    cols = _columns(scratch_db, "holding_events")
    for name, data_type in NEW_EVENT_COLUMNS.items():
        assert name in cols, f"holding_events.{name} がありません"
        assert cols[name] == data_type, (
            f"holding_events.{name} の型が想定と違います: {cols[name]}"
        )


def test_holding_events_delta_event_roundtrip(scratch_db):
    _apply_schema(scratch_db)
    event_id = _insert_event(
        scratch_db, kind="buy", delta_shares=100, price=800,
        broker="テスト証券", event_date="2026-01-05",
    )
    row = scratch_db.execute(
        "SELECT kind, delta_shares, price, broker, event_date,"
        " not_in_baseline FROM holding_events WHERE id = %s",
        (event_id,),
    ).fetchone()
    assert row[0] == "buy"
    assert row[1] == 100
    assert float(row[2]) == 800
    assert row[3] == "テスト証券"
    assert row[4].isoformat() == "2026-01-05"
    assert row[5] is False


def test_holding_events_baseline_event_uses_absolute_values(scratch_db):
    _apply_schema(scratch_db)
    event_id = _insert_event(
        scratch_db, kind="baseline", delta_shares=None,
        shares_before=None, shares_after=None,
        abs_shares=300, abs_avg_price=750,
        broker="テスト証券", event_date="2026-01-31",
    )
    row = scratch_db.execute(
        "SELECT delta_shares, shares_before, shares_after,"
        " abs_shares, abs_avg_price FROM holding_events WHERE id = %s",
        (event_id,),
    ).fetchone()
    assert row[0] is None and row[1] is None and row[2] is None
    assert row[3] == 300
    assert float(row[4]) == 750


def test_holding_events_not_in_baseline_flag_roundtrip(scratch_db):
    _apply_schema(scratch_db)
    event_id = _insert_event(scratch_db, kind="buy", not_in_baseline=True)
    row = scratch_db.execute(
        "SELECT not_in_baseline FROM holding_events WHERE id = %s",
        (event_id,),
    ).fetchone()
    assert row[0] is True


def test_holding_events_correction_points_to_target(scratch_db):
    _apply_schema(scratch_db)
    target_id = _insert_event(scratch_db, kind="baseline",
                              delta_shares=None, shares_before=None,
                              shares_after=None, abs_shares=300,
                              abs_avg_price=750)
    correction_id = _insert_event(
        scratch_db, kind="baseline_correction", delta_shares=None,
        shares_before=None, shares_after=None, abs_shares=250,
        abs_avg_price=740, corrects_event_id=target_id,
    )
    row = scratch_db.execute(
        "SELECT corrects_event_id FROM holding_events WHERE id = %s",
        (correction_id,),
    ).fetchone()
    assert row[0] == target_id


def test_holding_events_voided_at_roundtrip(scratch_db):
    _apply_schema(scratch_db)
    event_id = _insert_event(scratch_db, kind="buy")
    scratch_db.execute(
        "UPDATE holding_events SET voided_at = now() WHERE id = %s",
        (event_id,),
    )
    scratch_db.commit()
    row = scratch_db.execute(
        "SELECT voided_at FROM holding_events WHERE id = %s",
        (event_id,),
    ).fetchone()
    assert row[0] is not None


@pytest.mark.parametrize("kind", EVENT_KINDS)
def test_holding_events_each_kind_roundtrips(scratch_db, kind):
    _apply_schema(scratch_db)
    if kind in ("baseline", "baseline_correction"):
        event_id = _insert_event(
            scratch_db, kind=kind, delta_shares=None, shares_before=None,
            shares_after=None, abs_shares=100, abs_avg_price=800,
        )
    else:
        event_id = _insert_event(scratch_db, kind=kind)
    row = scratch_db.execute(
        "SELECT kind FROM holding_events WHERE id = %s", (event_id,)
    ).fetchone()
    assert row[0] == kind


# ---------------------------------------------------------------- holdings


def test_holdings_broker_distinguishes_rows_and_rejects_exact_duplicate(
    scratch_db,
):
    _apply_schema(scratch_db)
    cols = _columns(scratch_db, "holdings")
    assert "broker" in cols, "holdings.broker がありません"

    for broker in ("証券A", "証券B"):
        scratch_db.execute(
            "INSERT INTO holdings(code, account_type, broker,"
            " avg_price, shares) VALUES ('9999', '特定', %s, 800, 100)",
            (broker,),
        )
    scratch_db.commit()
    count = scratch_db.execute(
        "SELECT count(*) FROM holdings WHERE code = '9999'"
    ).fetchone()[0]
    assert count == 2

    with pytest.raises(psycopg.errors.UniqueViolation):
        scratch_db.execute(
            "INSERT INTO holdings(code, account_type, broker,"
            " avg_price, shares) VALUES ('9999', '特定', '証券A', 900, 50)"
        )
    scratch_db.rollback()


def test_holdings_unique_index_is_three_columns_and_not_partial(scratch_db):
    _apply_schema(scratch_db)
    row = scratch_db.execute(
        "SELECT indexdef FROM pg_indexes"
        " WHERE indexname = 'holdings_code_account_uidx'"
    ).fetchone()
    assert row is not None, "holdings_code_account_uidx がありません"
    indexdef = row[0].upper()
    assert "UNIQUE" in indexdef
    assert "WHERE" not in indexdef, "部分インデックスのままです"
    for column in ("CODE", "ACCOUNT_TYPE", "BROKER"):
        assert column in indexdef, (
            f"一意インデックスに {column} が含まれていません: {row[0]}"
        )


def test_migration_replaces_two_column_unique_index(scratch_db):
    _apply_schema(scratch_db)
    scratch_db.execute("DROP INDEX holdings_code_account_uidx")
    scratch_db.execute(
        "CREATE UNIQUE INDEX holdings_code_account_uidx"
        " ON holdings (code, account_type)"
    )
    # Alembic では適用済みリビジョンは再実行されないため、旧形状の
    # DB は「baseline 未適用」として提示し直してから適用する
    # （baseline の SQL が旧定義を張り替えること自体は従来どおり固定する）。
    # 旧形状のDBには buy_lots.purchase_date があり baseline の
    # バックフィルが参照するため、0031 で落ちた列を足し戻す
    # （再適用の最後に 0031 が再び落とす）。
    scratch_db.execute(
        "ALTER TABLE buy_lots ADD COLUMN IF NOT EXISTS"
        " purchase_date date"
    )
    scratch_db.execute("DROP TABLE alembic_version")
    scratch_db.commit()

    _apply_schema(scratch_db)

    row = scratch_db.execute(
        "SELECT indexdef FROM pg_indexes"
        " WHERE indexname = 'holdings_code_account_uidx'"
    ).fetchone()
    assert row is not None
    indexdef = row[0].upper()
    assert "BROKER" in indexdef, (
        f"再適用後も一意インデックスが3列に張り替わっていません: {row[0]}"
    )
    assert "WHERE" not in indexdef


# ------------------------------------------------------------ buy_lots/sales


def test_buy_lots_and_sales_broker_roundtrip(scratch_db):
    _apply_schema(scratch_db)
    for table in ("buy_lots", "sales"):
        cols = _columns(scratch_db, table)
        assert "broker" in cols, f"{table}.broker がありません"

    scratch_db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, broker)"
        " VALUES ('9999', 'テスト銘柄', 800, 100, '証券A')"
    )
    scratch_db.execute(
        "INSERT INTO sales(code, name, sell_price, sell_shares, broker)"
        " VALUES ('9999', 'テスト銘柄', 1000, 100, '証券B')"
    )
    scratch_db.commit()
    buy = scratch_db.execute("SELECT broker FROM buy_lots").fetchone()
    sale = scratch_db.execute("SELECT broker FROM sales").fetchone()
    assert buy[0] == "証券A"
    assert sale[0] == "証券B"


# --------------------------------------------------------------- idempotency


def test_schema_application_is_idempotent_with_new_objects(scratch_db):
    _apply_schema(scratch_db)
    _apply_schema(scratch_db)
    assert "name" in _columns(scratch_db, "brokers")
    for name in NEW_EVENT_COLUMNS:
        assert name in _columns(scratch_db, "holding_events")
    assert "broker" in _columns(scratch_db, "holdings")
    assert "broker" in _columns(scratch_db, "buy_lots")
    assert "broker" in _columns(scratch_db, "sales")
