"""Issue #582 方針を銘柄に対して1つに一元化する。

方針の正は stock_judgments.policy の1つだけとし、購入候補
（candidates.policy）と買い履歴（buy_lots.policy）の複写を落とす。
- 移行の優先順位は保有の判断、無ければ候補、無ければ買い履歴の最新。
- 候補の編集・買い注文の追加で方針を変えたら銘柄の方針へ反映する。
  買い注文で方針を送らなければ既存の方針（候補の方針を含む）は残る。
- 保有一覧・銘柄詳細・購入候補・買い注文一覧・AI相談文脈で
  同じ方針が見える。銘柄詳細の方針は1つの節（判断）にまとめる。
"""
import re

from conftest import run_alembic, scratch_db_url


def _seed_stock(db, code="5820", name="テスト銘柄"):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
        (code, name))
    db.commit()


def _policy_of(db, code):
    row = db.execute(
        "SELECT policy FROM stock_judgments WHERE code = %s",
        (code,)).fetchone()
    return row["policy"] if row else None


# ------------------------------------------------------------ 移行

def test_migration_priority_and_column_drop(scratch_db):
    conn = scratch_db
    url = scratch_db_url(scratch_db.info.dbname)
    run_alembic(url, "upgrade", "0035_benefit_record_months")
    # 保有の判断あり（候補・買い履歴と食い違う）-> 判断が勝つ
    conn.execute(
        "INSERT INTO stock_judgments(code, policy) VALUES ('1111', '配当')")
    conn.execute(
        "INSERT INTO candidates(code, policy) VALUES ('1111', '優待')")
    conn.execute(
        "INSERT INTO buy_lots(code, policy, executed_date)"
        " VALUES ('1111', '値上がり', '2026-12-01')")
    # 判断なし・候補あり -> 候補（買い履歴より優先）
    conn.execute(
        "INSERT INTO candidates(code, policy) VALUES ('2222', '優待')")
    conn.execute(
        "INSERT INTO buy_lots(code, policy, executed_date)"
        " VALUES ('2222', '配当', '2026-12-01')")
    # 判断の行はあるが方針が空・候補あり -> 候補で埋める
    conn.execute(
        "INSERT INTO stock_judgments(code, policy, judgment_note)"
        " VALUES ('3333', NULL, 'メモ')")
    conn.execute(
        "INSERT INTO candidates(code, policy) VALUES ('3333', '配当・優待')")
    # 買い履歴だけ -> 最新の買い（約定日、無ければ注文日、最後は id）
    conn.execute(
        "INSERT INTO buy_lots(code, policy, executed_date)"
        " VALUES ('4444', '配当', '2026-11-01')")
    conn.execute(
        "INSERT INTO buy_lots(code, policy, executed_date)"
        " VALUES ('4444', '値上がり・配当', '2026-12-01')")
    conn.execute(
        "INSERT INTO buy_lots(code, policy, order_start_date)"
        " VALUES ('4444', '優待', '2026-12-10')")
    # 方針がどこにも無い銘柄は判断の行を作らない
    conn.execute("INSERT INTO candidates(code) VALUES ('5555')")
    conn.commit()

    run_alembic(url, "upgrade", "head")

    rows = dict(conn.execute(
        "SELECT code, policy FROM stock_judgments").fetchall())
    assert rows == {
        "1111": "配当", "2222": "優待", "3333": "配当・優待",
        "4444": "優待",
    }
    cols = {
        (r[0], r[1]) for r in conn.execute(
            "SELECT table_name, column_name"
            " FROM information_schema.columns"
            " WHERE column_name = 'policy'").fetchall()
    }
    # 共通View（#956）は読み取り用に方針を出す。実体は判断だけ。
    assert cols == {("stock_judgments", "policy"),
                    ("stock_list_view", "policy")}


# ------------------------------------------------- 候補経由の反映

def test_candidate_policy_update_writes_stock_policy(client, db):
    _seed_stock(db)
    db.execute("INSERT INTO candidates(code) VALUES ('5820')")
    db.commit()
    r = client.put("/api/v1/candidates/5820", json={"policy": "配当・優待"})
    assert r.status_code == 200, r.text
    assert r.json()["policy"] == "配当・優待"
    assert _policy_of(db, "5820") == "配当・優待"
    # 候補一覧（API）でも同じ値が見える
    rows = client.get("/api/v1/candidates").json()
    assert [row["policy"] for row in rows] == ["配当・優待"]
    # 方針を送らない更新では方針は消えない
    r = client.put("/api/v1/candidates/5820", json={"memo": "メモ"})
    assert r.status_code == 200, r.text
    assert r.json()["policy"] == "配当・優待"
    assert _policy_of(db, "5820") == "配当・優待"


# --------------------------------------------------- 買い経由の反映

def _buy_payload(**over):
    payload = {
        "code": "5820", "name": "テスト銘柄", "avg_price": 1000,
        "shares": 100, "executed_shares": 100, "status": "約定済",
        "account_type": "特定", "executed_date": "2026-12-01",
    }
    payload.update(over)
    return payload


def test_buy_without_policy_keeps_candidate_policy(client, db):
    _seed_stock(db)
    db.execute("INSERT INTO candidates(code) VALUES ('5820')")
    db.execute(
        "INSERT INTO stock_judgments(code, policy)"
        " VALUES ('5820', '配当・優待')")
    db.commit()
    r = client.post("/api/v1/buys", json=_buy_payload())
    assert r.status_code == 201, r.text
    # 候補を買っても方針が引き継がれる（応答・保有一覧・候補一覧）
    assert r.json()["policy"] == "配当・優待"
    assert _policy_of(db, "5820") == "配当・優待"
    page = client.get("/").text
    assert "配当・優待" in page
    rows = client.get("/api/v1/candidates").json()
    assert rows[0]["policy"] == "配当・優待"


def test_buy_with_policy_change_reflects_to_stock_policy(client, db):
    _seed_stock(db)
    db.execute(
        "INSERT INTO stock_judgments(code, policy) VALUES ('5820', '配当')")
    db.commit()
    r = client.post("/api/v1/buys", json=_buy_payload(policy="値上がり"))
    assert r.status_code == 201, r.text
    assert r.json()["policy"] == "値上がり"
    assert _policy_of(db, "5820") == "値上がり"
    # 買い注文一覧（画面・API）でも銘柄の現在の方針が見える
    assert "値上がり" in client.get("/orders-and-stock-events").text
    buys = client.get("/api/v1/buys").json()
    assert buys[0]["policy"] == "値上がり"


def test_buy_dialog_shows_current_policy(client, db):
    _seed_stock(db)
    db.execute(
        "INSERT INTO stock_judgments(code, policy)"
        " VALUES ('5820', '配当・優待')")
    db.commit()
    page = client.get("/orders-and-stock-events").text
    # 銘柄コード入力に連動して現在の方針をチェックへ反映する
    assert "STOCK_POLICIES" in page
    assert re.search(r'STOCK_POLICIES = \{"5820":', page)
    assert "syncBuyPolicyChecks" in page


# ------------------------------------------------------- 銘柄詳細

def test_stock_detail_policy_in_one_section(client, db):
    _seed_stock(db)
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('5820', '特定', 1000, 100)")
    db.execute("INSERT INTO candidates(code, priority) VALUES ('5820', 'A')")
    db.execute(
        "INSERT INTO stock_judgments(code, policy, judgment_note)"
        " VALUES ('5820', '配当・優待', '判断メモ')")
    db.commit()
    page = client.get("/stocks/5820").text
    # 方針の編集欄は1組だけ（保有／候補で分かれない）
    assert page.count('type="checkbox" name="policy_part"') == 3
    assert 'name="c_policy_part"' not in page
    assert page.split("<h2>判断</h2>")[1].split("<h2>")[0].count(">方針<") == 1
    # 判断の節は1つで、候補の項目も同じ節にある
    assert "<h2>判断</h2>" in page
    assert "<h2>保有の判断</h2>" not in page
    assert "<h2>購入候補の判断</h2>" not in page
    section = page.split("<h2>判断</h2>")[1].split("<h2>")[0]
    assert 'name="policy_part"' in section
    assert 'name="c_priority"' in section
    checked = re.findall(
        r'name="policy_part" value="([^"]+)"[^>]*checked', section)
    assert set(checked) == {"配当", "優待"}


def test_stock_detail_candidate_only_policy_editable(client, db):
    _seed_stock(db)
    db.execute("INSERT INTO candidates(code) VALUES ('5820')")
    db.execute(
        "INSERT INTO stock_judgments(code, policy) VALUES ('5820', '優待')")
    db.commit()
    page = client.get("/stocks/5820").text
    section = page.split("<h2>判断</h2>")[1].split("<h2>")[0]
    boxes = re.findall(r'<input type="checkbox" name="policy_part"[^>]*>',
                       section)
    assert len(boxes) == 3
    assert all("disabled" not in b for b in boxes)


# ------------------------------------------------------- AI相談文脈

def test_ai_context_policy_appears_once(db):
    from app.core.ai_context import _judgment_lines
    _seed_stock(db)
    db.execute(
        "INSERT INTO stock_judgments(code, policy, judgment_note,"
        " funding_target, memo, target_price) VALUES ('5820',"
        " '配当・優待', '判断メモ', false, '候補メモ', 900)")
    db.execute(
        "INSERT INTO candidates(code, priority) VALUES ('5820', 'A')")
    db.commit()
    lines = _judgment_lines(db, "5820")
    text = "\n".join(lines)
    assert text.count("方針=") == 1
    assert "方針=配当・優待" in text
    assert "判断メモ" in text and "候補メモ" in text


# ------------------------------------------- レビュー修正（PR #593）

def test_buy_dialog_unchanged_policy_sends_null(client, db):
    # 語彙外部分を含む方針はチェックボックスに写らないため、
    # 方針に触れていない購入では null（送らない）にして落とさない。
    _seed_stock(db)
    db.execute(
        "INSERT INTO stock_judgments(code, policy)"
        " VALUES ('5820', '配当・長期保有')")
    db.commit()
    page = client.get("/orders-and-stock-events").text
    assert "buyPolicyToSend" in page
    assert "policy: buyPolicyToSend()" in page
    # null で買えば語彙外部分も含め方針は残る（API 側の契約）
    r = client.post("/api/v1/buys", json=_buy_payload(policy=None))
    assert r.status_code == 201, r.text
    assert r.json()["policy"] == "配当・長期保有"
    assert _policy_of(db, "5820") == "配当・長期保有"


def _candidate_updated_on(db, code="5820"):
    row = db.execute(
        "SELECT judgment_updated_on FROM stock_judgments WHERE code = %s",
        (code,)).fetchone()
    return row["judgment_updated_on"]


def test_stock_detail_policy_change_advances_candidate_date(client, db):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    _seed_stock(db)
    db.execute(
        "INSERT INTO candidates(code) VALUES ('5820')")
    db.execute(
        "INSERT INTO stock_judgments(code, policy, judgment_updated_on)"
        " VALUES ('5820', '配当', '2026-12-01')")
    db.commit()
    # 変わらない方針の保存では候補の判断更新日は進まない
    r = client.put("/api/v1/stock-judgments/5820", json={"policy": "配当"})
    assert r.status_code == 200, r.text
    assert str(_candidate_updated_on(db)) == "2026-12-01"
    # 銘柄詳細で方針を変えたら、購入候補画面経由と同じく
    # 候補の判断更新日も当日へ進む
    r = client.put("/api/v1/stock-judgments/5820", json={"policy": "優待"})
    assert r.status_code == 200, r.text
    today = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    assert _candidate_updated_on(db) == today
    rows = client.get("/api/v1/candidates").json()
    assert rows[0]["judgment_updated_on"] == today.isoformat()


def test_buy_policy_change_advances_candidate_date(client, db):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    _seed_stock(db)
    db.execute(
        "INSERT INTO candidates(code) VALUES ('5820')")
    db.execute(
        "INSERT INTO stock_judgments(code, policy, judgment_updated_on)"
        " VALUES ('5820', '配当', '2026-12-01')")
    db.commit()
    r = client.post("/api/v1/buys", json=_buy_payload(policy="優待"))
    assert r.status_code == 201, r.text
    today = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    assert _candidate_updated_on(db) == today


def test_stock_detail_judgment_failure_skips_candidate_save(client, db):
    _seed_stock(db)
    db.execute("INSERT INTO candidates(code) VALUES ('5820')")
    db.execute(
        "INSERT INTO stock_judgments(code, policy)"
        " VALUES ('5820', '配当・長期保有')")
    db.commit()
    page = client.get("/stocks/5820").text
    # 判断側の保存に失敗したら候補側の保存へ進まない（部分保存回避）
    assert "if (!view) return;" in page
    # 方針に触れていない保存では方針を送らず、語彙外部分を落とさない
    assert "delete payload.policy;" in page
