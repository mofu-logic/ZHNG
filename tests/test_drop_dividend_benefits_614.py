"""Issue #614「dividend_benefits テーブルを廃止し優待を銘柄の属性に
一元化する」の仕様テスト。

仕様（2026-12-21、ろじさん決定＋追加決定）:
- dividend_benefits テーブルを廃止する。
- 配当・優待マスタ画面の一覧は benefits から優待「あり」で絞って引く。
- マスタ画面の削除操作は廃止する（一覧から外すという意味自体が
  消える。優待レコードを消す操作にはしない）。
- ログの master.updated は「優待を更新した」という記録に寄せる。
- マスタ画面自体は残す。合意済みの見え方（上記の一覧の絞り込みと
  削除操作の廃止）以外は変えない。

解釈として固定する点（仕様文からの読み取り）:
- 「優待を更新した」記録のイベント名は既存の命名
  （benefit_memo.updated 等）に合わせ benefit.updated とし、
  master.updated は出さない。銘柄コードの属性は従来どおり付ける。
- マスタ画面・API の登録日（created_on）は見え方を変えないため、
  dividend_benefits から benefits 側へ移して保持する（マイグレーション
  で既存値を失わない）。
- 一覧 API（GET /api/v1/dividend-benefits）も画面と同じく優待
  「あり」だけを返す。単体取得・更新の入口（銘柄詳細のその場編集が
  使う PUT 含む）は従来どおり使える。
- 優待「あり」から「廃止」へ変えると一覧からは外れるが、優待
  レコード（体感額・内容など）は消えずに残る。
- 候補登録・保有登録など、従来マスタ行を作っていた入口は、
  テーブル廃止後もエラーにならず優待レコード（#605）を作る。

固定しない点: 優待「なし」「未設定」の銘柄の単体取得
（GET /api/v1/dividend-benefits/{code}）の可否、追加フォーム・
POST の細部（仕様に明記が無いため）。
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from conftest import run_alembic, scratch_db_url
from test_fetch import make_fake_client

# 現行 head。実装担当はこの上に廃止マイグレーションを積む前提。
CURRENT_HEAD = "0038_benefit_records_backfill"


# ------------------------------------------------------------ seed 補助


def _seed_stock(db, code, name=None):
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, %s, '東証（プライム）', '情報・通信業')",
        (code, name or f"テスト銘柄{code}"),
    )


def _seed_benefit(db, code, status, value=None, desc=None):
    _seed_stock(db, code)
    db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value,"
        " benefit_desc) VALUES (%s, %s, %s, %s)",
        (code, status, value, desc),
    )
    db.commit()


def _seed_all_statuses(db):
    """「あり」2銘柄と、それ以外の状態の銘柄を置く。"""
    _seed_benefit(db, "1001", "あり", value=3000, desc="自社製品詰め合わせ")
    _seed_benefit(db, "1002", "あり", value=1000, desc="商品券")
    _seed_benefit(db, "1003", "なし")
    _seed_benefit(db, "1004", "未設定")
    _seed_benefit(db, "1005", "廃止", value=2000, desc="旧優待")
    _seed_stock(db, "1006")  # 優待レコード自体が無い銘柄
    db.commit()


def _benefit_row(db, code):
    return db.execute(
        "SELECT * FROM benefits WHERE code = %s", (code,)
    ).fetchone()


# ------------------------------------------------------- テーブル廃止


def test_dividend_benefits_table_is_abolished(db):
    row = db.execute(
        "SELECT to_regclass('public.dividend_benefits') AS reg"
    ).fetchone()
    assert row["reg"] is None, (
        "dividend_benefits テーブルが残っています（廃止する仕様）"
    )


def test_migration_drops_table_and_preserves_benefit_facts(scratch_db):
    # 現行 head 時点の既存データ（マスタ行＋優待レコード）から
    # upgrade して、テーブルが消え、優待の事実と登録日が残ること。
    url = scratch_db_url(
        scratch_db.info.dbname)
    run_alembic(url, "upgrade", CURRENT_HEAD)
    scratch_db.execute(
        "INSERT INTO stocks(code, name) VALUES ('9999', 'テスト銘柄')")
    scratch_db.execute(
        "INSERT INTO dividend_benefits(code, created_on)"
        " VALUES ('9999', '2026-01-20')")
    scratch_db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value,"
        " benefit_desc) VALUES ('9999', 'あり', 3000, '自社製品')")
    scratch_db.commit()

    run_alembic(url, "upgrade", "head")

    reg = scratch_db.execute(
        "SELECT to_regclass('public.dividend_benefits')").fetchone()[0]
    assert reg is None, (
        "マイグレーション後も dividend_benefits テーブルが残っています"
    )
    row = scratch_db.execute(
        "SELECT benefit_status, benefit_value, benefit_desc"
        " FROM benefits WHERE code = '9999'").fetchone()
    assert row is not None, "優待レコードがマイグレーションで消えています"
    assert row[0] == "あり"
    assert float(row[1]) == 3000
    assert row[2] == "自社製品"
    cols = {
        r[0] for r in scratch_db.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_name = 'benefits'").fetchall()
    }
    assert "created_on" in cols, (
        "登録日（created_on）の置き場が benefits にありません"
        "（マスタ画面の見え方を変えないため移して保持する）"
    )
    created_on = scratch_db.execute(
        "SELECT created_on FROM benefits WHERE code = '9999'"
    ).fetchone()[0]
    assert str(created_on) == "2026-01-20", (
        f"登録日が引き継がれていません: {created_on!r}"
    )


# ------------------------------------------------- マスタ画面の一覧


def test_master_page_lists_only_benefit_ari(client, db):
    _seed_all_statuses(db)
    r = client.get("/master")
    assert r.status_code == 200, r.text
    page = r.text
    # 画面自体は残り、見出しと編集操作は従来どおり。
    assert "配当・優待マスタ" in page
    assert 'data-edit-benefit="1001"' in page
    assert 'data-edit-benefit="1002"' in page
    assert "自社製品詰め合わせ" in page
    assert "データ数：2件" in page
    # 「なし」「未設定」「廃止」、レコード無しは一覧に出ない。
    for code in ("1003", "1004", "1005", "1006"):
        assert f'data-edit-benefit="{code}"' not in page, (
            f"優待「あり」でない {code} がマスタ一覧に出ています"
        )


def test_master_rows_fragment_lists_only_benefit_ari(client, db):
    _seed_all_statuses(db)
    rows = client.get("/master/rows").text
    assert 'data-edit-benefit="1001"' in rows
    assert 'data-edit-benefit="1002"' in rows
    for code in ("1003", "1004", "1005", "1006"):
        assert f'data-edit-benefit="{code}"' not in rows
    # 状態フィルタも「あり」の母集団の中で効く。
    ari = client.get(
        "/master/rows", params={"benefit_status": "あり"}).text
    assert 'data-edit-benefit="1001"' in ari
    nashi = client.get(
        "/master/rows", params={"benefit_status": "なし"}).text
    assert "data-edit-benefit" not in nashi


def test_master_api_list_only_benefit_ari(client, db):
    _seed_all_statuses(db)
    r = client.get("/api/v1/dividend-benefits")
    assert r.status_code == 200, r.text
    assert [row["code"] for row in r.json()] == ["1001", "1002"]
    one = client.get("/api/v1/dividend-benefits/1001")
    assert one.status_code == 200, one.text
    assert one.json()["benefit_status"] == "あり"
    assert one.json()["benefit_value"] == 3000


# ------------------------------------------------------- 削除操作廃止


def test_master_page_has_no_delete_operation(client, db):
    _seed_benefit(db, "1001", "あり", value=3000, desc="自社製品")
    page = client.get("/master").text
    assert 'data-edit-benefit="1001"' in page
    assert "data-delete-benefit" not in page, (
        "マスタ画面に削除操作が残っています（廃止する仕様）"
    )


def test_delete_api_does_not_remove_benefit_record(client, db):
    _seed_benefit(db, "1001", "あり", value=3000, desc="自社製品")
    assert 'data-edit-benefit="1001"' in client.get("/master").text
    r = client.delete("/api/v1/dividend-benefits/1001")
    assert r.status_code in (404, 405), (
        f"削除操作が受け付けられています: {r.status_code} {r.text}"
    )
    row = _benefit_row(db, "1001")
    assert row is not None, "優待レコードが削除で消えています"
    assert row["benefit_status"] == "あり"
    assert float(row["benefit_value"]) == 3000


# ------------------------------------------- 状態変更と一覧の連動


def test_status_change_to_haishi_leaves_list_but_keeps_record(
        client, db):
    _seed_benefit(db, "1001", "あり", value=3000, desc="自社製品")
    assert 'data-edit-benefit="1001"' in client.get("/master").text
    r = client.put(
        "/api/v1/dividend-benefits/1001",
        json={"benefit_status": "廃止"},
    )
    assert r.status_code == 200, r.text
    page = client.get("/master").text
    assert 'data-edit-benefit="1001"' not in page, (
        "「廃止」にしてもマスタ一覧に残っています"
    )
    row = _benefit_row(db, "1001")
    assert row is not None, "「廃止」で優待レコードが消えています"
    assert row["benefit_status"] == "廃止"
    assert float(row["benefit_value"]) == 3000
    assert row["benefit_desc"] == "自社製品"


def test_status_change_to_ari_appears_in_master(client, db):
    _seed_benefit(db, "1001", "なし")
    r = client.put(
        "/api/v1/dividend-benefits/1001",
        json={"benefit_status": "あり", "benefit_value": 3000,
              "benefit_desc": "自社製品"},
    )
    assert r.status_code == 200, r.text
    page = client.get("/master").text
    assert 'data-edit-benefit="1001"' in page
    assert "自社製品" in page


def test_benefit_edit_is_reflected_in_master(client, db):
    _seed_benefit(db, "1001", "あり", value=1000, desc="旧内容")
    r = client.put(
        "/api/v1/dividend-benefits/1001",
        json={"benefit_value": 5000, "benefit_desc": "新内容"},
    )
    assert r.status_code == 200, r.text
    page = client.get("/master").text
    assert "新内容" in page
    assert "旧内容" not in page


# ------------------------------------------------------------- ログ


def test_benefit_update_logs_benefit_updated_not_master(client, db):
    _seed_benefit(db, "1001", "あり", value=1000, desc="自社製品")
    r = client.put(
        "/api/v1/dividend-benefits/1001",
        json={"benefit_value": 5000},
    )
    assert r.status_code == 200, r.text
    bodies = [
        row["body"] for row in db.execute(
            "SELECT body FROM app_logs"
            " WHERE body IN ('benefit.updated', 'master.updated')"
        ).fetchall()
    ]
    assert bodies == ["benefit.updated"], (
        "優待更新のログが「優待を更新した」記録（benefit.updated）"
        f"になっていません: {bodies!r}"
    )
    attrs = db.execute(
        "SELECT attributes FROM app_logs"
        " WHERE body = 'benefit.updated'").fetchone()["attributes"]
    assert attrs.get("code") == "1001"


# --------------------------------- 従来マスタ行を作っていた入口の回帰


def test_holding_registration_still_works_without_master_table(
        client, db):
    _seed_stock(db, "9999")
    db.execute("INSERT INTO brokers(name) VALUES ('テスト証券')")
    db.commit()
    r = client.post("/api/v1/holdings", json={
        "code": "9999", "broker": "テスト証券",
        "account_type": "特定", "avg_price": 800, "shares": 100,
    })
    assert r.status_code == 201, r.text
    row = _benefit_row(db, "9999")
    assert row is not None and row["benefit_status"] == "未設定"
    # 保有になっただけでは「あり」ではないので一覧には出ない。
    assert 'data-edit-benefit="9999"' not in client.get("/master").text


def test_candidate_registration_still_works_without_master_table(
        client, db, monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", make_fake_client())
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201, r.text
    row = _benefit_row(db, "7777")
    assert row is not None and row["benefit_status"] == "未設定"
    assert 'data-edit-benefit="7777"' not in client.get("/master").text


def test_stock_detail_still_works_without_master_table(client, db):
    _seed_benefit(db, "9999", "なし")
    r = client.get("/stocks/9999")
    assert r.status_code == 200, r.text
    assert "テスト銘柄9999" in r.text


# ------------------------------------------- 登録日は「あり」化で入れる
# レビュー要対応（PR #617）: created_on に DEFAULT CURRENT_DATE が
# あると、「なし」「未設定」の時点で登録日が入り、後日「あり」に
# なっても前倒しの日付が残る。登録日は「あり」になったときにのみ
# 入れ、マスタ行が無かった銘柄はマイグレーションでも空のままにする。


def test_migration_keeps_created_on_empty_without_master_row(scratch_db):
    url = scratch_db_url(scratch_db.info.dbname)
    run_alembic(url, "upgrade", CURRENT_HEAD)
    for code in ("9001", "9002", "9003", "9004"):
        scratch_db.execute(
            "INSERT INTO stocks(code, name) VALUES (%s, %s)",
            (code, f"テスト銘柄{code}"))
    # 9001: マスタ行＋「あり」、9002: マスタ行のみ、
    # 9003: 「なし」のみ、9004: 「あり」のみ（マスタ行なし）。
    scratch_db.execute(
        "INSERT INTO dividend_benefits(code, created_on)"
        " VALUES ('9001', '2026-01-20'), ('9002', '2026-02-01')")
    scratch_db.execute(
        "INSERT INTO benefits(code, benefit_status)"
        " VALUES ('9001', 'あり'), ('9003', 'なし'), ('9004', 'あり')")
    scratch_db.commit()

    run_alembic(url, "upgrade", "head")

    rows = {
        r[0]: r[1] for r in scratch_db.execute(
            "SELECT code, created_on FROM benefits").fetchall()
    }
    assert str(rows["9001"]) == "2026-01-20"
    assert str(rows["9002"]) == "2026-02-01"
    assert rows["9003"] is None, (
        f"マスタ行が無かった「なし」銘柄に移行日が入っています: {rows['9003']!r}"
    )
    assert rows["9004"] is None, (
        f"マスタ行が無かった「あり」銘柄に移行日が入っています: {rows['9004']!r}"
    )
    default = scratch_db.execute(
        "SELECT column_default FROM information_schema.columns"
        " WHERE table_name = 'benefits' AND column_name = 'created_on'"
    ).fetchone()[0]
    assert default is None, (
        f"benefits.created_on に既定値が残っています: {default!r}"
    )


def test_created_on_stays_empty_until_benefit_becomes_ari(client, db):
    # アプリ側の接続はJSTで created_on にJST日付が入るため、
    # テスト側（UTC接続の CURRENT_DATE だとJST 0〜9時に前日になる）
    # でもJST日付で比べる。
    today = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    # 既存の「なし」行: 登録日は空のままで、「あり」化した日が入る。
    _seed_benefit(db, "1001", "なし")
    assert _benefit_row(db, "1001")["created_on"] is None
    r = client.put(
        "/api/v1/dividend-benefits/1001", json={"benefit_status": "あり"})
    assert r.status_code == 200, r.text
    assert _benefit_row(db, "1001")["created_on"] == today
    # 行が無い銘柄を「なし」で作っても登録日は入らない。
    _seed_stock(db, "1002")
    db.commit()
    r = client.put(
        "/api/v1/dividend-benefits/1002", json={"benefit_status": "なし"})
    assert r.status_code == 200, r.text
    assert _benefit_row(db, "1002")["created_on"] is None
    # 行が無い銘柄を直接「あり」にしたらその日が入る。
    _seed_stock(db, "1003")
    db.commit()
    r = client.put(
        "/api/v1/dividend-benefits/1003", json={"benefit_status": "あり"})
    assert r.status_code == 200, r.text
    assert _benefit_row(db, "1003")["created_on"] == today


def test_benefit_add_logs_benefit_added_not_master(
        client, db, monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", make_fake_client())
    r = client.post("/api/v1/dividend-benefits", json={"code": "7777"})
    assert r.status_code == 201, r.text
    bodies = [
        row["body"] for row in db.execute(
            "SELECT body FROM app_logs"
            " WHERE body IN ('benefit.added', 'master.added')"
        ).fetchall()
    ]
    assert bodies == ["benefit.added"], (
        f"優待追加のログが benefit.added になっていません: {bodies!r}"
    )
    # 「あり」でない追加では登録日は入らない。
    assert _benefit_row(db, "7777")["created_on"] is None
