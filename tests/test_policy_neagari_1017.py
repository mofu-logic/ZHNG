"""Issue #1017 文言「値上がり」を「値上り」に変更する。

- 方針の語彙・複合値・選択肢・フィルタ値・保存値は新表記「値上り」。
- サマリーの「値上がり銘柄数」は「値上り銘柄数」（「値下がり」は不変）。
- 既存 DB の保存値はマイグレーションで置換し、downgrade で戻る。
- 旧表記の入力（API・画面入力・フィルタの URL／Cookie 保存値）は
  新表記に正規化して扱う。
"""
import re
from urllib.parse import quote, urlencode

from conftest import run_alembic, scratch_db_url, seed_settings


def _seed_stock(db, code="1017", name="テスト銘柄"):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
        (code, name))
    db.commit()


def _policy_of(db, code):
    row = db.execute(
        "SELECT policy FROM stock_judgments WHERE code = %s",
        (code,)).fetchone()
    return row["policy"] if row else None


def _cookie(params):
    return quote(urlencode(params, doseq=True), safe="")


# ------------------------------------------------------------ 表示・選択肢

def test_summary_label_uses_neagari(client, db):
    seed_settings(db)
    page = client.get("/summary").text
    assert "値上り銘柄数：" in page
    assert "値上がり銘柄数" not in page
    # 「値下がり」は今回変更しない
    assert "値下がり銘柄数：" in page


def test_policy_choices_use_neagari(client, db):
    seed_settings(db)
    _seed_stock(db)
    db.execute("INSERT INTO candidates(code) VALUES ('1017')")
    db.commit()
    for path in ("/", "/candidates", "/ai-screening", "/stocks/1017"):
        page = client.get(path).text
        assert "値上がり" not in page, path
    candidates = client.get("/candidates").text
    assert ">値上り</option>" in candidates
    assert ">値上り・配当</option>" in candidates
    assert ">値上り・配当・優待</option>" in candidates
    dashboard = client.get("/").text
    assert 'value="値上り"' in dashboard
    detail = client.get("/stocks/1017").text
    assert 'name="policy_part" value="値上り"' in detail


# ------------------------------------------------- 旧表記入力の正規化（保存）

def test_judgment_api_normalizes_old_policy(client, db):
    _seed_stock(db)
    r = client.put("/api/v1/stock-judgments/1017",
                   json={"policy": "値上がり・配当"})
    assert r.status_code == 200, r.text
    assert r.json()["policy"] == "値上り・配当"
    assert _policy_of(db, "1017") == "値上り・配当"


def test_candidate_api_normalizes_old_policy(client, db):
    _seed_stock(db)
    db.execute("INSERT INTO candidates(code) VALUES ('1017')")
    db.commit()
    r = client.put("/api/v1/candidates/1017",
                   json={"policy": "値上がり・優待"})
    assert r.status_code == 200, r.text
    assert r.json()["policy"] == "値上り・優待"
    assert _policy_of(db, "1017") == "値上り・優待"


def test_buy_api_normalizes_old_policy(client, db):
    _seed_stock(db)
    r = client.post("/api/v1/buys", json={
        "code": "1017", "name": "テスト銘柄", "avg_price": 1000,
        "shares": 100, "executed_shares": 100, "status": "約定済",
        "account_type": "特定", "executed_date": "2026-12-01",
        "policy": "値上がり",
    })
    assert r.status_code == 201, r.text
    assert r.json()["policy"] == "値上り"
    assert _policy_of(db, "1017") == "値上り"


# ------------------------------------------- 旧表記フィルタの正規化（URL）

def _seed_holding_with_policy(db, code, policy):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
        (code, f"銘柄{code}"))
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, '特定', 1000, 100)", (code,))
    db.execute(
        "INSERT INTO stock_judgments(code, policy) VALUES (%s, %s)",
        (code, policy))


def test_holdings_rows_filter_accepts_old_policy(client, db):
    seed_settings(db)
    _seed_holding_with_policy(db, "1111", "値上り")
    _seed_holding_with_policy(db, "2222", "配当")
    db.commit()
    r = client.get("/stocks/holdings/rows", params={"policy": ["値上がり"]})
    assert r.status_code == 200, r.text
    assert "1111" in r.text and "2222" not in r.text


def test_candidates_rows_filter_accepts_old_policy(client, db):
    seed_settings(db)
    for code, policy in (("1111", "値上り・配当"), ("2222", "配当")):
        db.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, %s, '東証')", (code, f"銘柄{code}"))
        db.execute("INSERT INTO candidates(code) VALUES (%s)", (code,))
        db.execute(
            "INSERT INTO stock_judgments(code, policy) VALUES (%s, %s)",
            (code, policy))
    db.commit()
    r = client.get("/stocks/candidates/rows",
                   params={"policy": "値上がり・配当"})
    assert r.status_code == 200, r.text
    assert "1111" in r.text and "2222" not in r.text


def test_ai_screening_rows_filter_accepts_old_policy(client, db):
    seed_settings(db)
    _seed_holding_with_policy(db, "1111", "値上り")
    _seed_holding_with_policy(db, "2222", "配当")
    db.commit()
    r = client.get("/ai-screening/rows", params={"policy": ["値上がり"]})
    assert r.status_code == 200, r.text
    assert "1111" in r.text and "2222" not in r.text


# ---------------------------------------- 旧表記フィルタの正規化（Cookie）

def test_dashboard_cookie_old_policy_restores_checked(client, db):
    seed_settings(db)
    _seed_holding_with_policy(db, "1111", "値上り")
    _seed_holding_with_policy(db, "2222", "配当")
    db.commit()
    client.cookies.set("filter_holdings",
                       _cookie([("policy", "値上がり")]))
    page = client.get("/").text
    tbody = page.split('id="holdings-tbody"')[1].split("</tbody>")[0]
    assert "1111" in tbody and "2222" not in tbody
    assert re.search(r'value="値上り"[^>]*checked', page)


def test_candidates_cookie_old_policy_restores_selected(client, db):
    seed_settings(db)
    for code, policy in (("1111", "値上り・配当"), ("2222", "配当")):
        db.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, %s, '東証')", (code, f"銘柄{code}"))
        db.execute("INSERT INTO candidates(code) VALUES (%s)", (code,))
        db.execute(
            "INSERT INTO stock_judgments(code, policy) VALUES (%s, %s)",
            (code, policy))
    db.commit()
    client.cookies.set("filter_candidates",
                       _cookie([("policy", "値上がり・配当")]))
    page = client.get("/candidates").text
    tbody = page.split('id="candidates-tbody"')[1].split("</tbody>")[0]
    assert "1111" in tbody and "2222" not in tbody
    assert re.search(r'<option[^>]*selected[^>]*>値上り・配当</option>',
                     page)


def test_ai_screening_cookie_old_policy_restores_checked(client, db):
    seed_settings(db)
    _seed_holding_with_policy(db, "1111", "値上り")
    _seed_holding_with_policy(db, "2222", "配当")
    db.commit()
    client.cookies.set("filter_ai-screening-table",
                       _cookie([("policy", "値上がり")]))
    page = client.get("/ai-screening").text
    assert "1111" in page and "2222" not in page
    assert re.search(r'value="値上り"[^>]*checked', page)


# ------------------------------------------------------------ マイグレーション

def test_migration_replaces_saved_policy_and_downgrade_restores(
        scratch_db):
    conn = scratch_db
    url = scratch_db_url(scratch_db.info.dbname)
    run_alembic(url, "upgrade", "0071_annual_income")
    conn.execute(
        "INSERT INTO stock_judgments(code, policy) VALUES"
        " ('1111', '値上がり'), ('2222', '値上がり・配当・優待'),"
        " ('3333', '配当・優待'), ('4444', NULL)")
    conn.commit()

    run_alembic(url, "upgrade", "head")

    rows = dict(conn.execute(
        "SELECT code, policy FROM stock_judgments").fetchall())
    assert rows == {
        "1111": "値上り", "2222": "値上り・配当・優待",
        "3333": "配当・優待", "4444": None,
    }

    run_alembic(url, "downgrade", "0071_annual_income")

    rows = dict(conn.execute(
        "SELECT code, policy FROM stock_judgments").fetchall())
    assert rows == {
        "1111": "値上がり", "2222": "値上がり・配当・優待",
        "3333": "配当・優待", "4444": None,
    }
