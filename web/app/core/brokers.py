"""証券会社マスタのサービス層。

services.py から切り出した brokers 節（Issue #181 単位1）。
振る舞いは変えない（純粋な移動）。

db.py と config.py にのみ依存する services.py の方針を引き継ぎ、
このモジュールは他のサービス層モジュールに依存しない（循環
import を作らない）。関数は接続済みの conn を受け取り、
呼び出し側がコミットする。
"""

# ------------------------------------------------------------- brokers
# The brokers master (Issue #135a): names are the primary key, and the
# same name string is carried on holdings / buy_lots / sales /
# holding_events / investment_trusts rows, so a rename must
# propagate to all five tables
# in the caller's transaction.

BROKER_REFERENCE_TABLES = (
    "holdings", "buy_lots", "sales", "holding_events",
    "investment_trusts",
)

BROKER_REFERENCE_LABELS = {
    "holdings": "保有",
    "buy_lots": "買い履歴",
    "sales": "売り履歴",
    "holding_events": "保有イベント",
    "investment_trusts": "投資信託",
}


def broker_reference_counts(conn, name):
    """How many rows in each referencing table use this broker."""
    return {
        table: conn.execute(
            f"SELECT count(*) AS n FROM {table} WHERE broker = %s",
            (name,),
        ).fetchone()["n"]
        for table in BROKER_REFERENCE_TABLES
    }


def _nonzero_broker_references(counts):
    """(table, count) pairs with at least one reference, in table order."""
    return [
        (table, counts[table])
        for table in BROKER_REFERENCE_TABLES
        if counts[table]
    ]


def broker_reference_summary(counts):
    """Non-zero reference counts as text, e.g. 「保有（holdings）2件」."""
    return "、".join(
        f"{BROKER_REFERENCE_LABELS[table]}（{table}）{count}件"
        for table, count in _nonzero_broker_references(counts)
    )


def list_brokers(conn):
    """All registered brokers in display order, with reference counts."""
    rows = conn.execute(
        "SELECT name FROM brokers ORDER BY sort_order, name"
    ).fetchall()
    brokers = []
    for r in rows:
        counts = broker_reference_counts(conn, r["name"])
        brokers.append(dict(
            name=r["name"],
            references=counts,
            reference_total=sum(counts.values()),
            usage_text="、".join(
                f"{BROKER_REFERENCE_LABELS[table]} {count}件"
                for table, count in _nonzero_broker_references(counts)
            ),
        ))
    return brokers


def broker_exists(conn, name):
    row = conn.execute(
        "SELECT 1 AS x FROM brokers WHERE name = %s", (name,)
    ).fetchone()
    return row is not None


def create_broker(conn, name):
    """Register a broker at the end of the display order."""
    conn.execute(
        "INSERT INTO brokers(name, sort_order) VALUES (%s,"
        " (SELECT COALESCE(max(sort_order), -1) + 1 FROM brokers))",
        (name,),
    )


def move_broker(conn, name, direction):
    """Swap a broker with its neighbour in the display order.

    Returns False when the broker is not registered. Moving past
    either end is a no-op. All rows are renumbered from 0 so gaps
    left by deletions (or duplicate values) do not accumulate.
    """
    names = [
        r["name"] for r in conn.execute(
            "SELECT name FROM brokers ORDER BY sort_order, name"
        ).fetchall()
    ]
    if name not in names:
        return False
    i = names.index(name)
    j = i - 1 if direction == "up" else i + 1
    if 0 <= j < len(names):
        names[i], names[j] = names[j], names[i]
    for order, broker_name in enumerate(names):
        conn.execute(
            "UPDATE brokers SET sort_order = %s WHERE name = %s",
            (order, broker_name),
        )
    return True


def rename_broker(conn, old_name, new_name):
    """Rename a broker and propagate the new name to every table
    that carries it. Returns False when the broker is not registered."""
    cur = conn.execute(
        "UPDATE brokers SET name = %s WHERE name = %s",
        (new_name, old_name),
    )
    if cur.rowcount == 0:
        return False
    for table in BROKER_REFERENCE_TABLES:
        conn.execute(
            f"UPDATE {table} SET broker = %s WHERE broker = %s",
            (new_name, old_name),
        )
    # カラム設定の証券会社も名称変更に追随する（Issue #914）。
    # ただし削除を止める参照にはしない: 削除済みの証券会社を
    # 指す設定は残し、選択時に選び直しを促す。
    conn.execute(
        "UPDATE csv_import_presets SET broker = %s WHERE broker = %s",
        (new_name, old_name),
    )
    return True


def delete_broker(conn, name):
    """Delete a broker row. Returns False when it is not registered;
    the caller checks reference counts first."""
    cur = conn.execute(
        "DELETE FROM brokers WHERE name = %s", (name,)
    )
    return cur.rowcount > 0
