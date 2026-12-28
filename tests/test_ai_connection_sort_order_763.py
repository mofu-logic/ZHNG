"""Issue #763 AIモデル接続の並び順変更。

合意した見え方（モック）と仕様を固定する:
- ai_connections.sort_order で並び、全取得（設定/API・銘柄詳細の
  AI相談・AIスクリーニング・保有株のニュースの選択肢と自動選択）は
  ORDER BY sort_order, id。
- 新規追加は末尾。↑↓で隣と入れ替えて即時保存し、連番へ詰め直す。
- 操作列は右寄せで 編集／削除／↑／↓ の順。先頭の↑と末尾の↓は
  無効化（1件は両方）。削除は常に表示・常に有効。
- 削除・編集（接続名変更・tools_enabled切替）で順は不変。
"""

import re

from conftest import seed_settings, seed_stock_holding


def _seed(db, name, sort_order, tools_enabled=True):
    row = db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model,"
        " tools_enabled, sort_order)"
        " VALUES (%s, 'http://model.invalid/v1', NULL, %s, %s, %s)"
        " RETURNING id",
        (name, "model-" + name, tools_enabled, sort_order),
    ).fetchone()
    db.commit()
    return row["id"]


def _names(client):
    r = client.get("/api/v1/ai-connections")
    assert r.status_code == 200
    return [item["name"] for item in r.json()]


def _move(client, conn_id, direction):
    return client.post(
        f"/api/v1/ai-connections/{conn_id}/move",
        json={"direction": direction},
    )


def _seed_three(db):
    """id順（A・B・C）と表示順（C・A・B）が食い違う状態。"""
    a = _seed(db, "接続A", 1)
    b = _seed(db, "接続B", 2)
    c = _seed(db, "接続C", 0)
    return a, b, c


def test_list_follows_sort_order_not_id(client, db):
    _seed_three(db)
    assert _names(client) == ["接続C", "接続A", "接続B"]


def test_create_appends_to_end(client, db):
    _seed(db, "接続B", 0)
    _seed(db, "接続A", 1)
    r = client.post("/api/v1/ai-connections", json={
        "name": "接続0",
        "endpoint": "http://model.invalid/v1",
        "model": "model-0",
    })
    assert r.status_code == 201, r.text
    assert _names(client) == ["接続B", "接続A", "接続0"]


def test_move_down_and_up_swaps_neighbour_and_renumbers(client, db):
    a, _b, c = _seed_three(db)
    # 欠番・飛び値があっても移動時に連番へ詰め直す
    db.execute("UPDATE ai_connections SET sort_order = sort_order * 10 + 5")
    db.commit()
    r = _move(client, c, "down")
    assert r.status_code == 200, r.text
    assert [item["name"] for item in r.json()] == ["接続A", "接続C", "接続B"]
    assert _names(client) == ["接続A", "接続C", "接続B"]
    r = _move(client, c, "up")
    assert r.status_code == 200, r.text
    assert _names(client) == ["接続C", "接続A", "接続B"]
    rows = db.execute(
        "SELECT sort_order FROM ai_connections ORDER BY sort_order, id"
    ).fetchall()
    assert [row["sort_order"] for row in rows] == [0, 1, 2]
    assert a  # id順と表示順が違う前提の確認用


def test_move_at_edge_is_noop(client, db):
    _a, b, c = _seed_three(db)
    assert _move(client, c, "up").status_code == 200
    assert _move(client, b, "down").status_code == 200
    assert _names(client) == ["接続C", "接続A", "接続B"]


def test_move_missing_connection_is_404(client, db):
    assert _move(client, 999999, "up").status_code == 404


def test_move_invalid_direction_is_422(client, db):
    a = _seed(db, "接続A", 0)
    assert _move(client, a, "left").status_code == 422


def test_delete_keeps_order_and_move_after_delete(client, db):
    a, b, _c = _seed_three(db)
    assert client.delete(f"/api/v1/ai-connections/{a}").status_code == 204
    assert _names(client) == ["接続C", "接続B"]
    assert _move(client, b, "up").status_code == 200
    assert _names(client) == ["接続B", "接続C"]


def test_edit_and_tools_toggle_keep_position(client, db):
    a, _b, _c = _seed_three(db)
    r = client.put(f"/api/v1/ai-connections/{a}", json={
        "name": "接続Z",
        "endpoint": "http://model.invalid/v1",
        "model": "model-接続A",
        "tools_enabled": False,
    })
    assert r.status_code == 200, r.text
    assert _names(client) == ["接続C", "接続Z", "接続B"]


def _connection_rows(page):
    table = re.search(r'<table id="ai-connections">.*?</table>', page, re.S)
    assert table, "AIモデル接続表がありません"
    return re.findall(r"<tr>(.*?)</tr>", table.group(0), re.S)[1:]


def test_settings_actions_layout_and_disabled(client, db):
    _seed_three(db)
    page = client.get("/settings?tab=ai").text
    assert ("↑↓で並び替えると、AIを選ぶ画面の選択肢の順と"
            "初期選択にも反映されます。") in page
    rows = _connection_rows(page)
    assert len(rows) == 3
    for row in rows:
        labels = re.findall(r"<button[^>]*>([^<]+)</button>", row)
        assert labels == ["編集", "削除", "↑", "↓"], row
        # 削除は常に有効
        delete_btn = re.search(
            r"<button[^>]*>削除</button>", row).group(0)
        assert "disabled" not in delete_btn, row
    # 先頭（接続C）の↑・末尾（接続B）の↓だけ無効化
    assert re.search(r'aria-label="接続Cを上へ"[^>]*disabled'
                     r'|disabled[^>]*aria-label="接続Cを上へ"', rows[0])
    assert "disabled" not in re.search(
        r'<button[^>]*aria-label="接続Cを下へ"[^>]*>', rows[0]).group(0)
    assert "disabled" not in re.search(
        r'<button[^>]*aria-label="接続Bを上へ"[^>]*>', rows[2]).group(0)
    assert re.search(r'aria-label="接続Bを下へ"[^>]*disabled'
                     r'|disabled[^>]*aria-label="接続Bを下へ"', rows[2])


def test_settings_single_connection_disables_both_moves(client, db):
    _seed(db, "接続A", 0)
    rows = _connection_rows(client.get("/settings?tab=ai").text)
    assert len(rows) == 1
    for direction in ("上へ", "下へ"):
        assert re.search(
            rf'aria-label="接続Aを{direction}"[^>]*disabled'
            rf'|disabled[^>]*aria-label="接続Aを{direction}"', rows[0])


def test_settings_no_connections_shows_note_only(client, db):
    page = client.get("/settings?tab=ai").text
    assert "モデル接続はまだ登録がありません。" in page
    assert _connection_rows(page) == []


def test_choice_screens_follow_sort_order(client, db):
    """銘柄詳細・AIスクリーニング・保有株のニュースの選択肢順と
    初期選択（先頭／tools有効な先頭）が並び順に従う。"""
    seed_settings(db)
    seed_stock_holding(db)
    db.execute(
        "INSERT INTO ai_skills(markdown) VALUES (%s)",
        ("---\nname: テストスキル\ndescription: 説明\n---\n本文",))
    db.commit()
    # 表示順: 接続C（tools無効）→ 接続A → 接続B
    _seed(db, "接続A", 1)
    _seed(db, "接続B", 2)
    _seed(db, "接続C", 0, tools_enabled=False)

    for path in ("/stocks/9999", "/ai-screening"):
        page = client.get(path).text
        positions = [page.index(n) for n in ("接続C", "接続A", "接続B")]
        assert positions == sorted(positions), path

    # 保有株のニュース: 選択肢は表示順、初期選択はtools有効な先頭
    # （接続A）で、無効な接続Cは選択できない
    from app.core.ai_ir_check import ir_check_connection_options
    from app.db import db as app_db
    with app_db() as conn:
        options = ir_check_connection_options(conn)
    assert [o["name"] for o in options] == ["接続C", "接続A", "接続B"]
    assert [o["name"] for o in options if o["selected"]] == ["接続A"]


def test_ir_auto_selection_follows_sort_order(client, db):
    """保有株のニュースの自動選択（connection_id省略）は
    tools有効な接続のうち表示順の先頭を使う。"""
    from app.core import ai_ir_check as ir

    _seed(db, "接続A", 1)
    _seed(db, "接続B", 0)
    _seed(db, "接続C", 2, tools_enabled=False)
    with ir.db() as conn:
        run = ir.start_ir_check(conn)
    assert run["connection_name"] == "接続B"


def test_migration_backfills_existing_rows_in_id_order(scratch_db_dict):
    """0055適用前（0054）の既存行は id順で採番され、見え方が変わらない。"""
    from conftest import run_alembic, run_alembic_upgrade, scratch_db_url

    url = scratch_db_url(scratch_db_dict.info.dbname)
    run_alembic(url, "upgrade", "0054_broker_sort_order")
    for name in ("接続B", "接続A", "接続C"):
        scratch_db_dict.execute(
            "INSERT INTO ai_connections(name, endpoint, model)"
            " VALUES (%s, 'http://model.invalid/v1', %s)",
            (name, "model-" + name))
    scratch_db_dict.commit()
    run_alembic_upgrade(url)
    rows = scratch_db_dict.execute(
        "SELECT name, sort_order FROM ai_connections"
        " ORDER BY sort_order, id").fetchall()
    assert [(r["name"], r["sort_order"]) for r in rows] == [
        ("接続B", 0), ("接続A", 1), ("接続C", 2)]
