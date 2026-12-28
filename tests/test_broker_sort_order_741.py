"""Issue #741 証券会社の並び順変更。

合意した見え方（モック）と仕様を固定する:
- brokers.sort_order で並び、取得3か所（設定/API・保有銘柄一覧・
  注文と株式イベント）は ORDER BY sort_order, name。
- 新規追加は末尾。↑↓で隣と入れ替えて即時保存する。
- 操作列は右寄せで 名称変更／削除／↑／↓ の順。先頭の↑と末尾の↓は
  無効化。削除ボタンは常に表示し、使用中は無効化する。
  「使用中のため削除できません」は出さず、件数は括弧なしで出す。
"""

import re
from urllib.parse import quote


def _seed(db, name, sort_order):
    db.execute(
        "INSERT INTO brokers(name, sort_order) VALUES (%s, %s)",
        (name, sort_order),
    )
    db.commit()


def _names(client):
    r = client.get("/api/v1/brokers")
    assert r.status_code == 200
    return [item["name"] for item in r.json()]


def _move(client, name, direction):
    return client.post(
        "/api/v1/brokers/" + quote(name, safe="") + "/move",
        json={"direction": direction},
    )


def _seed_three(db):
    _seed(db, "C証券", 0)
    _seed(db, "A証券", 1)
    _seed(db, "B証券", 2)


def test_list_follows_sort_order_not_name(client, db):
    _seed_three(db)
    assert _names(client) == ["C証券", "A証券", "B証券"]


def test_dashboard_and_orders_follow_sort_order(client, db):
    _seed(db, "甲証券", 0)
    _seed(db, "乙証券", 1)
    _seed(db, "丙証券", 2)
    for path in ("/", "/orders-and-stock-events"):
        page = client.get(path).text
        positions = [page.index(n) for n in ("甲証券", "乙証券", "丙証券")]
        assert positions == sorted(positions), path


def test_create_appends_to_end(client, db):
    _seed(db, "B証券", 0)
    _seed(db, "A証券", 1)
    r = client.post("/api/v1/brokers", json={"name": "0証券"})
    assert r.status_code == 201
    assert _names(client) == ["B証券", "A証券", "0証券"]


def test_move_down_and_up_swaps_neighbour(client, db):
    _seed_three(db)
    r = _move(client, "C証券", "down")
    assert r.status_code == 200
    assert _names(client) == ["A証券", "C証券", "B証券"]
    r = _move(client, "C証券", "up")
    assert r.status_code == 200
    assert _names(client) == ["C証券", "A証券", "B証券"]
    rows = db.execute(
        "SELECT sort_order FROM brokers ORDER BY sort_order, name"
    ).fetchall()
    assert [row["sort_order"] for row in rows] == [0, 1, 2]


def test_move_at_edge_is_noop(client, db):
    _seed_three(db)
    assert _move(client, "C証券", "up").status_code == 200
    assert _move(client, "B証券", "down").status_code == 200
    assert _names(client) == ["C証券", "A証券", "B証券"]


def test_move_missing_broker_is_404(client, db):
    assert _move(client, "無い証券", "up").status_code == 404


def test_move_invalid_direction_is_422(client, db):
    _seed(db, "A証券", 0)
    assert _move(client, "A証券", "left").status_code == 422


def test_move_after_delete_with_gap(client, db):
    _seed_three(db)
    assert client.delete(
        "/api/v1/brokers/" + quote("A証券", safe="")).status_code == 204
    assert _move(client, "B証券", "up").status_code == 200
    assert _names(client) == ["B証券", "C証券"]


def test_rename_keeps_position(client, db):
    _seed_three(db)
    r = client.put(
        "/api/v1/brokers/" + quote("A証券", safe=""),
        json={"name": "Z証券"},
    )
    assert r.status_code == 200
    assert _names(client) == ["C証券", "Z証券", "B証券"]


def _broker_rows(page):
    table = re.search(r'<table id="brokers">.*?</table>', page, re.S)
    assert table, "証券会社表がありません"
    return re.findall(r"<tr>(.*?)</tr>", table.group(0), re.S)[1:]


def test_settings_actions_layout_and_disabled(client, db):
    _seed(db, "A証券", 0)
    _seed(db, "B証券", 1)
    _seed(db, "C証券", 2)
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price, shares)"
        " VALUES ('9999', '特定', 'B証券', 800, 100)")
    db.commit()
    page = client.get("/settings").text
    rows = _broker_rows(page)
    assert len(rows) == 3
    for row in rows:
        labels = re.findall(r"<button[^>]*>([^<]+)</button>", row)
        assert labels == ["名称変更", "削除", "↑", "↓"], row
    # 先頭の↑・末尾の↓だけ無効化
    assert re.search(r'aria-label="A証券を上へ"[^>]*disabled'
                     r'|disabled[^>]*aria-label="A証券を上へ"', rows[0])
    assert "disabled" not in re.search(
        r'<button[^>]*aria-label="A証券を下へ"[^>]*>', rows[0]).group(0)
    assert "disabled" not in re.search(
        r'<button[^>]*aria-label="C証券を上へ"[^>]*>', rows[2]).group(0)
    assert re.search(r'aria-label="C証券を下へ"[^>]*disabled'
                     r'|disabled[^>]*aria-label="C証券を下へ"', rows[2])
    # 使用中（B証券）: 削除ボタンは表示され無効化、件数は括弧なし
    assert re.search(r'data-del-broker="B証券"[^>]*disabled'
                     r'|disabled[^>]*data-del-broker="B証券"', rows[1])
    assert "使用中のため削除できません" not in rows[1]
    assert "保有 1件" in rows[1]
    assert "（保有" not in rows[1]
    # 未使用は削除が有効
    assert "disabled" not in re.search(
        r'<button[^>]*data-del-broker="A証券"[^>]*>', rows[0]).group(0)
