"""Issue #624 判断の事実を銘柄側に寄せ候補削除で消えないようにする。

判断の事実（メモ・目標価格・判断更新日）を銘柄側
（stock_judgments）に寄せ、candidates は検討中という状態と
優先度だけを持つ。候補削除は状態変更に徹し、判断の記録は
消えない。再登録すると判断が戻る。合意済みの見え方以外は
変えない。

テスト作成担当の前提（実装担当への申し送り）:

- 移す列は名前を変えず stock_judgments.memo /
  stock_judgments.target_price /
  stock_judgments.judgment_updated_on とし、candidates から
  その3列を落とす（#582 で policy を移したのと同じ形）。
- 候補の「メモ」と保有の「判断メモ」（judgment_note）、候補の
  「判断更新日」と保有の「判断日」（judgment_on）は現行どおり
  別々の事実として残す。混ぜると銘柄詳細の見え方が変わるため。
- 優先度は candidates 側に残るので、候補削除で消え、再登録では
  戻らない（戻るのは判断の記録だけ）。
- 候補登録の入力は現行どおり銘柄コードだけ。メモ・目標価格は
  登録後の編集（PUT /api/v1/candidates/{code}）で入れる。
- 判断の事実が何も無い候補には stock_judgments の行を作らない
  （#582 で方針がどこにも無い銘柄に判断行を作らなかったのと
  同じ）。既存の判断行（方針・判断メモ等）は移行で上書きしない。
- 判断更新日が進む条件は現行どおり（方針・メモ・希望購入価格・
  優先度のいずれかが実際に変わったとき。銘柄詳細で方針を変えた
  ときも進む）。値が変わらない保存では進まない。
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from conftest import run_alembic, scratch_db_url
from test_fetch import make_fake_client

CODE = "6240"


def _today():
    return datetime.now(ZoneInfo("Asia/Tokyo")).date()


def _judgment(db, code=CODE):
    """stock_judgments の行を dict で返す（無ければ None）。

    列がまだ移っていない状態でも、列不在の DB エラーではなく
    値の不一致として赤になるよう SELECT * で引く。
    """
    row = db.execute(
        "SELECT * FROM stock_judgments WHERE code = %s", (code,)
    ).fetchone()
    return dict(row) if row is not None else None


def _candidate(db, code=CODE):
    row = db.execute(
        "SELECT * FROM candidates WHERE code = %s", (code,)
    ).fetchone()
    return dict(row) if row is not None else None


def _columns(conn, table):
    rows = conn.execute(
        "SELECT column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    ).fetchall()
    if rows and isinstance(rows[0], dict):
        return {r["column_name"]: r["data_type"] for r in rows}
    return {r[0]: r[1] for r in rows}


def _register(client, monkeypatch, code=CODE):
    monkeypatch.setattr(httpx, "AsyncClient", make_fake_client())
    r = client.post("/api/v1/candidates", json={"code": code})
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------------------ 移行


def test_migration_moves_judgment_facts_to_stock_judgments(scratch_db):
    conn = scratch_db
    url = scratch_db_url(scratch_db.info.dbname)
    run_alembic(url, "upgrade", "0039_drop_dividend_benefits")
    # 既存の判断行あり＋候補の判断あり -> 両方とも残り、混ざらない
    conn.execute(
        "INSERT INTO stock_judgments(code, judgment_on, judgment_note,"
        " policy, funding_target)"
        " VALUES ('1111', '2026-12-01', '保有の判断メモ', '配当', false)")
    conn.execute(
        "INSERT INTO candidates(code, memo, target_price,"
        " judgment_updated_on, priority)"
        " VALUES ('1111', '候補メモ', 900, '2026-12-05', 'A')")
    # 判断行なし・候補の判断あり -> 判断行を作って移す
    conn.execute(
        "INSERT INTO candidates(code, memo, target_price,"
        " judgment_updated_on, priority)"
        " VALUES ('2222', '決算を見る', 1200, '2026-12-06', 'B')")
    # 優先度だけの候補 -> 判断の事実が無いので判断行は作らない
    conn.execute(
        "INSERT INTO candidates(code, priority) VALUES ('3333', 'C')")
    # 判断行だけ（候補でない）-> そのまま。候補の事実は空のまま
    conn.execute(
        "INSERT INTO stock_judgments(code, judgment_note, policy)"
        " VALUES ('4444', '保有だけ', '優待')")
    # メモだけの候補 -> メモだけ移り、他は空のまま
    conn.execute(
        "INSERT INTO candidates(code, memo) VALUES ('5555', 'メモだけ')")
    conn.commit()

    run_alembic(url, "upgrade", "head")

    # candidates は検討中という状態と優先度だけを持つ
    assert set(_columns(conn, "candidates")) == {
        "code", "added_at", "priority"}
    judgment_cols = _columns(conn, "stock_judgments")
    assert judgment_cols.get("memo") == "text"
    assert judgment_cols.get("target_price") == "numeric"
    assert judgment_cols.get("judgment_updated_on") == "date"
    assert "priority" not in judgment_cols

    rows = {
        r[0]: r[1:]
        for r in conn.execute(
            "SELECT code, memo, target_price, judgment_updated_on,"
            " judgment_note, policy, judgment_on"
            " FROM stock_judgments").fetchall()
    }
    assert set(rows) == {"1111", "2222", "4444", "5555"}
    memo, target, updated, note, policy, judgment_on = rows["1111"]
    assert memo == "候補メモ"
    assert float(target) == 900
    assert str(updated) == "2026-12-05"
    assert note == "保有の判断メモ"  # 判断メモで上書きしない
    assert policy == "配当"
    assert str(judgment_on) == "2026-12-01"  # 判断日も混ぜない
    memo, target, updated, note, policy, judgment_on = rows["2222"]
    assert memo == "決算を見る"
    assert float(target) == 1200
    assert str(updated) == "2026-12-06"
    assert note is None and policy is None and judgment_on is None
    memo, target, updated, note, policy, _ = rows["4444"]
    assert memo is None and target is None and updated is None
    assert note == "保有だけ" and policy == "優待"
    memo, target, updated, *_ = rows["5555"]
    assert memo == "メモだけ" and target is None and updated is None

    priorities = dict(conn.execute(
        "SELECT code, priority FROM candidates").fetchall())
    assert priorities == {
        "1111": "A", "2222": "B", "3333": "C", "5555": None}


# ------------------------------------------------- 登録・編集の保存先


def test_register_and_edit_candidate_saves_judgment_on_stock(
        client, db, monkeypatch):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES (%s, '2026-11-25', 1000)", (CODE,))
    db.commit()
    body = _register(client, monkeypatch)
    assert body["memo"] is None and body["target_price"] is None

    r = client.put(
        f"/api/v1/candidates/{CODE}",
        json={"memo": "決算を見る", "target_price": 1200,
              "priority": "A"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["memo"] == "決算を見る"
    assert body["target_price"] == 1200.0
    assert body["priority"] == "A"
    assert body["judgment_updated_on"] == _today().isoformat()
    assert body["reached"] is True  # 1000 <= 1200、見え方は現行どおり

    # メモ・目標価格・判断更新日の保存先は stock_judgments
    judgment = _judgment(db)
    assert judgment is not None
    assert judgment.get("memo") == "決算を見る"
    assert float(judgment["target_price"]) == 1200
    assert judgment.get("judgment_updated_on") == _today()
    # candidates 側には判断の事実を持たない（優先度だけ）
    candidate = _candidate(db)
    assert candidate["priority"] == "A"
    assert "memo" not in candidate
    assert "target_price" not in candidate
    assert "judgment_updated_on" not in candidate

    # 一覧（API・画面）でも同じ値が見える
    rows = client.get("/api/v1/candidates").json()
    assert rows[0]["memo"] == "決算を見る"
    assert rows[0]["target_price"] == 1200.0
    page = client.get("/candidates").text
    assert "決算を見る" in page
    assert _today().isoformat() in page


def test_candidate_edit_partial_update_and_judgment_date(
        client, db, monkeypatch):
    _register(client, monkeypatch)
    r = client.put(
        f"/api/v1/candidates/{CODE}",
        json={"policy": "配当・優待", "memo": "決算を見る",
              "target_price": 1200, "priority": "B"})
    assert r.status_code == 200, r.text
    # 判断更新日を過去に置き、進む／進まないを決定的に見る
    assert "judgment_updated_on" in _columns(db, "stock_judgments")
    db.execute(
        "UPDATE stock_judgments SET judgment_updated_on = '2026-12-01'"
        " WHERE code = %s", (CODE,))
    db.commit()

    # 値が変わらない保存では判断更新日は進まない
    r = client.put(
        f"/api/v1/candidates/{CODE}",
        json={"memo": "決算を見る", "target_price": 1200})
    assert r.status_code == 200, r.text
    assert _judgment(db)["judgment_updated_on"].isoformat() == "2026-12-01"

    # 一部だけの更新では送らなかった項目が残る
    r = client.put(
        f"/api/v1/candidates/{CODE}", json={"memo": "新しいメモ"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["memo"] == "新しいメモ"
    assert body["target_price"] == 1200.0
    assert body["policy"] == "配当・優待"
    assert body["priority"] == "B"
    assert body["judgment_updated_on"] == _today().isoformat()
    judgment = _judgment(db)
    assert judgment["memo"] == "新しいメモ"
    assert float(judgment["target_price"]) == 1200

    # 明示した null はその項目だけを消す（判断の記録の行は残る）
    r = client.put(f"/api/v1/candidates/{CODE}", json={"memo": None})
    assert r.status_code == 200, r.text
    assert r.json()["memo"] is None
    assert r.json()["target_price"] == 1200.0
    judgment = _judgment(db)
    assert judgment is not None and judgment["memo"] is None
    assert float(judgment["target_price"]) == 1200

    # 銘柄詳細で方針を変えたときも判断更新日が進む（現行どおり）
    db.execute(
        "UPDATE stock_judgments SET judgment_updated_on = '2026-12-01'"
        " WHERE code = %s", (CODE,))
    db.commit()
    r = client.put(
        f"/api/v1/stock-judgments/{CODE}", json={"policy": "優待"})
    assert r.status_code == 200, r.text
    assert _judgment(db)["judgment_updated_on"] == _today()


# ------------------------------------------- 削除で消えず、再登録で戻る


def test_delete_candidate_keeps_judgment_and_reregister_restores(
        client, db, monkeypatch):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES (%s, '2026-11-25', 1000)", (CODE,))
    db.commit()
    _register(client, monkeypatch)
    r = client.put(
        f"/api/v1/candidates/{CODE}",
        json={"policy": "配当・優待", "memo": "決算を見る",
              "target_price": 1200, "priority": "A"})
    assert r.status_code == 200, r.text
    # 判断更新日を過去に置き、削除・再登録で書き換わらないことを見る
    assert "judgment_updated_on" in _columns(db, "stock_judgments")
    db.execute(
        "UPDATE stock_judgments SET judgment_updated_on = '2026-12-01'"
        " WHERE code = %s", (CODE,))
    db.commit()

    # 候補削除は状態変更に徹する：候補からは消えるが判断は残る
    assert client.delete(f"/api/v1/candidates/{CODE}").status_code == 204
    assert client.get("/api/v1/candidates").json() == []
    assert _candidate(db) is None
    judgment = _judgment(db)
    assert judgment is not None
    assert judgment.get("memo") == "決算を見る"
    assert float(judgment["target_price"]) == 1200
    assert judgment.get("judgment_updated_on").isoformat() == "2026-12-01"
    assert judgment["policy"] == "配当・優待"
    # 検討中でない間は到達候補にも出ない（現行どおり）
    assert CODE not in client.get("/summary").text

    # 再登録すると判断が戻る。優先度は候補側の状態なので戻らない
    body = _register(client, monkeypatch)
    assert body["memo"] == "決算を見る"
    assert body["target_price"] == 1200.0
    assert body["judgment_updated_on"] == "2026-12-01"
    assert body["priority"] is None
    assert body["reached"] is True
    rows = client.get("/api/v1/candidates").json()
    assert rows[0]["memo"] == "決算を見る"
    assert rows[0]["target_price"] == 1200.0
    page = client.get("/candidates").text
    assert "決算を見る" in page and "2026-12-01" in page
    assert CODE in client.get("/summary").text


# ------------------------------------- 見え方の維持（銘柄詳細・AI文脈）


def test_stock_detail_and_ai_context_keep_memos_distinct(
        client, db, monkeypatch):
    _register(client, monkeypatch)
    r = client.put(
        f"/api/v1/candidates/{CODE}",
        json={"memo": "候補メモ", "target_price": 900, "priority": "A"})
    assert r.status_code == 200, r.text
    # 保有の判断（判断メモ・判断日）は候補のメモ・判断更新日と別
    db.execute(
        "INSERT INTO stock_judgments(code, judgment_note, judgment_on)"
        " VALUES (%s, '保有の判断メモ', '2026-12-01')"
        " ON CONFLICT(code) DO UPDATE SET"
        " judgment_note = EXCLUDED.judgment_note,"
        " judgment_on = EXCLUDED.judgment_on", (CODE,))
    db.commit()

    page = client.get(f"/stocks/{CODE}").text
    assert "保有の判断メモ" in page
    assert "候補メモ" in page
    assert 'value="900' in page  # 希望購入価格の入力欄
    assert "2026-12-01" in page  # 判断日
    assert _today().isoformat() in page  # 判断更新日

    from app.core.ai_context import _judgment_lines
    text = "\n".join(_judgment_lines(db, CODE))
    assert "保有の判断メモ" in text
    assert "候補メモ" in text
    assert "900" in text
    assert "優先度=A" in text


def test_ai_context_candidate_memo_only_has_no_holding_judgment(
        client, db, monkeypatch):
    # 候補のメモ等だけでは保有の判断は未登録。判断行が候補側の
    # 事実で作られても「保有の判断」行は出さない（#624）。
    _register(client, monkeypatch)
    r = client.put(
        f"/api/v1/candidates/{CODE}",
        json={"memo": "候補メモだけ", "target_price": 900,
              "priority": "A"})
    assert r.status_code == 200, r.text

    from app.core.ai_context import _judgment_lines
    text = "\n".join(_judgment_lines(db, CODE))
    assert "保有の判断" not in text
    assert "購入候補の判断: メモ=候補メモだけ" in text
    assert "希望購入価格=900円" in text
    assert "優先度=A" in text


def test_candidate_rows_filter_sort_and_csv_read_judgment(
        client, db, monkeypatch):
    # 到達フィルタ・メモ／目標価格ソート・CSV が銘柄側の判断を読む
    for code, memo, target in (("6240", "あメモ", 1200),
                               ("6241", "いメモ", 800)):
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price)"
            " VALUES (%s, '2026-11-25', 1000)", (code,))
        db.commit()
        _register(client, monkeypatch, code=code)
        r = client.put(
            f"/api/v1/candidates/{code}",
            json={"memo": memo, "target_price": target})
        assert r.status_code == 200, r.text

    reached = client.get("/stocks/candidates/rows?reached=1").text
    assert "6240" in reached and "6241" not in reached

    by_target = client.get(
        "/stocks/candidates/rows?sort=target_price&dir=desc").text
    assert by_target.index("6240") < by_target.index("6241")
    by_memo = client.get("/stocks/candidates/rows?sort=memo&dir=desc").text
    assert by_memo.index("6241") < by_memo.index("6240")

    csv_text = client.get("/stocks/candidates/export.csv").content.decode(
        "utf-8-sig")
    assert "あメモ" in csv_text and "いメモ" in csv_text
    assert "1,200" in csv_text
    assert _today().isoformat() in csv_text
