"""Issue #114 PR1 レビュー要対応（A-1／B-1／B-2）の回帰テスト。"""
import re
from datetime import date

from conftest import seed_settings

from app import fetch_service


def _seed_stock(db, code, name):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, %s)"
        " ON CONFLICT(code) DO NOTHING",
        (code, name, "東証"),
    )
    db.commit()


def test_candidate_same_day_double_change(db):
    # A-1: 同一 snap_date の2回目の取得では、当日スナップショットの
    # 直前値（50）を old_div とする。
    _seed_stock(db, "7777", "候補銘柄")
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, dividend_forecast)"
        " VALUES (%s, %s, 990, 980, 40)",
        ("7777", date(2026, 11, 24)),
    )
    db.commit()
    snap = date(2026, 11, 25)
    for div in (50, 60):
        fetch_service._store_quote(
            db, "7777", 1000, {"1株配当（会社予想）": div}, snap,
            update_dividend=False, store_snapshot=True,
        )
        db.commit()
    changes = db.execute(
        "SELECT old_div, new_div FROM dividend_changes"
        " WHERE code = %s ORDER BY id",
        ("7777",),
    ).fetchall()
    assert [(float(c["old_div"]), float(c["new_div"])) for c in changes] == [
        (40.0, 50.0), (50.0, 60.0),
    ]


def test_judgment_editor_initial_values_are_stock_judgments_only(client, db):
    # B-1: stock_judgments に行が無ければ編集初期値は空。
    # buy_lots 方針は表示用フォールバックに留める。
    _seed_stock(db, "9999", "テスト銘柄")
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, %s, 800, 100)",
        ("9999", "特定"),
    )
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, policy,"
        " executed_date, account_type, status)"
        " VALUES (%s, %s, 800, 100, %s, %s, %s, %s)",
        ("9999", "テスト銘柄", "配当", "2026-01-01", "特定", "約定済"),
    )
    db.commit()
    seed_settings(db)
    page = client.get("/").text
    # 表示は従来どおり buy_lots フォールバックで「配当」が出る。
    assert '<td class="nowrap">配当</td>' in page
    m = re.search(r"const JUDGMENTS = (\{.*?\});", page, re.S)
    assert m, "JUDGMENTS がページにありません"
    import json
    judgments = json.loads(m.group(1))
    assert judgments["9999"]["policy"] is None
    assert judgments["9999"]["judgment_on"] is None
    assert judgments["9999"]["judgment_note"] is None
    assert judgments["9999"]["funding_target"] is False


def test_master_filtered_empty_message(client, db):
    # B-2 の前提だったサーバ側フィルタは #252 で廃止された:
    # benefit_only=1 を付けてもサーバは絞り込まず、全行とともに
    # 返すため、絞り込み結果用の空文言も「まだありません」も
    # 出ない（クライアント側で絞った結果の表示は JS 側の責務）。
    _seed_stock(db, "8888", "銘柄8888")
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto) VALUES (%s, 40, 40)",
        ("8888",),
    )
    db.commit()
    page = client.get("/master?benefit_only=1").text
    assert "銘柄8888" in page
    assert "条件に合う銘柄がありません。" not in page
    assert "配当・優待マスタはまだありません。" not in page


def test_master_truly_empty_message(client, db):
    # B-2: マスタ自体が空のときは従来の文言のまま。
    page = client.get("/master").text
    assert "配当・優待マスタはまだありません。" in page
