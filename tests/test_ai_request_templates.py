"""Issue #376: AI相談の要望テンプレート（定型質問）の登録と挿入UI。

仕様の正典は Issue #376「AI相談：要望テンプレート（定型質問）の登録と
挿入UI」。本ファイルは実装に先立って、その振る舞いを失敗するテストで
固定する。既存の AIスキル実装（tests/test_ai_settings.py、
web/app/routes/ai_settings.py、web/migrations/versions/
0007_ai_settings.py）のパターンに倣う。

本テストが固定する契約（命名の正は以下で固定する）:

1. データ: Alembic 新規リビジョン（現行 head は
   ``0009_ai_connection_timeout``。新規はその次で、リビジョンIDは
   32文字以内）で新テーブル ``ai_request_templates`` を追加する。
   列は少なくとも id（主キー）、name（名前、NOT NULL）、
   body（本文、NOT NULL）。初期データは投入しない。スキルとは独立。
2. API（/api/v1 の既存方式）:
   - GET /api/v1/ai-request-templates: 一覧。各要素から
     id・name・body が読み取れる。
   - POST /api/v1/ai-request-templates: 入力 {"name", "body"} で
     作成し 201。応答から id・name・body が読み取れる。
   - GET /api/v1/ai-request-templates/{id}: 1件取得。存在しない
     id は 404（理由 detail 付き）。
   - PUT /api/v1/ai-request-templates/{id}: 入力 {"name", "body"}
     で更新。存在しない id は 404。
   - DELETE /api/v1/ai-request-templates/{id}: 削除し 204。
     存在しない id は 404。
   - 入力検証: name が欠落・空・空白のみ、または body が欠落・
     空・空白のみの作成・更新は、理由（detail）付きで 422 拒否し、
     データは変わらない。
3. ログ: 登録・変更・削除を emit_event の既存方式で、イベント名
   ``ai_request_template.created``／``ai_request_template.updated``／
   ``ai_request_template.deleted`` で記録する。属性には対象の
   識別子と名前を含み、本文（body）は含めない。
4. 設定画面（GET /settings）: 「要望テンプレート」の節があり、
   追加ボタン「要望テンプレートの追加」と、登録済みテンプレートの
   名前・本文が表示される。0件のときは
   「要望テンプレートはまだ登録がありません。」の注記が出る。
5. 銘柄詳細画面（GET /stocks/{code}、AI相談が使える状態＝接続と
   スキル登録済みのとき）:
   - テンプレートが1件以上あるとき、「定型質問」のセレクト
     （先頭の選択肢は「選択してください」、続いて登録済み
     テンプレート名）と「挿入」ボタンを持つ行が、モデル選択の
     下・要望欄の上に表示される。挿入に必要なテンプレート本文が
     画面（HTML/JS）から取得できる形で含まれる。
   - テンプレートが0件のとき、この行は表示されない。
   - 要望欄のラベルは「追加の要望（任意）」で、テキストエリアは
     rows=5。
   - 挿入の振る舞い自体（末尾追記）はクライアント側 JS のため、
     ここでは行の表示・非表示と本文データの埋め込み、rows=5 を
     固定する。

実ネットワーク・実時刻には依存しない。

Red の確認（想定）: 現行コードには ai_request_templates テーブルも
各エンドポイントも設定画面の「要望テンプレート」節も銘柄詳細の
定型質問行も無いため、マイグレーション系はテーブル不在／新規
リビジョン不在、API 系は 404、画面系は節・行・ラベルの
アサーションで失敗する想定。セットアップ由来のエラー
（DB 接続等）では失敗しないこと。
"""

import json
import re
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from conftest import (
    DB_AVAILABLE,
    TEST_DB_URL,
    run_alembic_upgrade,
    scratch_db_url,
    seed_settings,
    seed_stock_holding,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = REPO_ROOT / "web" / "migrations"

TPL_URL = "/api/v1/ai-request-templates"
CONN_URL = "/api/v1/ai-connections"
SKILL_URL = "/api/v1/ai-skills"

CURRENT_HEAD = "0009_ai_connection_timeout"

NAME = "決算短信の確認"
BODY = "直近の決算短信を踏まえて、業績の変化を要約してください。"
NAME2 = "優待継続性の確認"
BODY2 = "株主優待の継続性と改悪リスクを評価してください。"
UPDATED_NAME = "改名したテンプレート"
UPDATED_BODY = "差し替えた本文マーカー配当方針を確認してください。"

ENDPOINT = "https://ai.example.test/v1"
SKILL_MD = (
    "---\n"
    "name: template-test-skill\n"
    "description: テンプレートテスト用スキル\n"
    "---\n"
    "\n"
    "# 分析手順\n"
    "\n"
    "本文はそのまま保存される。\n"
)
CODE = "9999"


# ---------------------------------------------------------------- helpers


def _clean_tables(db):
    for table in ("ai_request_templates", "ai_connections", "ai_skills"):
        try:
            db.execute(f"DELETE FROM {table}")
            db.commit()
        except Exception:
            db.rollback()


@pytest.fixture()
def tpl_client(client, db):
    _clean_tables(db)
    yield client
    _clean_tables(db)


def _detail_text(response):
    try:
        body = response.json()
    except ValueError:
        return response.text
    detail = body.get("detail", body) if isinstance(body, dict) else body
    return str(detail)


def _items(response):
    """一覧応答をリストとして取り出す（素のリスト／入れ子を許容）。"""
    body = response.json()
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for key in ("items", "templates", "results", "data"):
            if isinstance(body.get(key), list):
                return body[key]
    raise AssertionError(f"一覧応答からリストが読み取れません: {body!r}")


def _create_template(client, name=NAME, body=BODY):
    return client.post(TPL_URL, json={"name": name, "body": body})


def _create_connection(client):
    r = client.post(CONN_URL, json={
        "name": "テスト接続", "endpoint": ENDPOINT,
        "api_key": "test-only-fake-key-9999", "model": "model-a"})
    assert r.status_code == 201, r.text
    return r.json()


def _create_skill(client):
    r = client.post(SKILL_URL, json={"markdown": SKILL_MD})
    assert r.status_code == 201, r.text
    return r.json()


def _log_rows(db):
    return db.execute("SELECT * FROM app_logs").fetchall()


def _find_event(db, event_name):
    """body がイベント名そのもののログ行を探す（emit_event の方式）。"""
    for row in _log_rows(db):
        if (row["body"] or "") == event_name:
            return row
    return None


def _seed_detail_page(tpl_client, db):
    """AI相談が使える状態（接続・スキル登録済み）の銘柄を用意する。"""
    seed_stock_holding(db)
    seed_settings(db)
    _create_connection(tpl_client)
    _create_skill(tpl_client)


# ------------------------------------------------------------- migration


def _conninfo(dbname):
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = dbname
    return make_conninfo(**parts)


@pytest.fixture()
def scratch_db():
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_tpl_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(_conninfo(scratch))
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def _scratch_tables(conn):
    return {
        row[0]
        for row in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'"
        ).fetchall()
    }


def _scratch_columns(conn, table):
    """列名 -> is_nullable（'YES'/'NO'）の対応を返す。"""
    return {
        row[0]: row[1]
        for row in conn.execute(
            "SELECT column_name, is_nullable FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        ).fetchall()
    }


def _revision_fields(path):
    text = path.read_text(encoding="utf-8")
    revision = re.search(r'^revision\s*=\s*"([^"]+)"', text, re.M)
    down = re.search(r'^down_revision\s*=\s*"([^"]+)"', text, re.M)
    return (
        revision.group(1) if revision else None,
        down.group(1) if down else None,
    )


def test_new_migration_revision_follows_current_head():
    found = []
    for path in sorted((MIGRATIONS_DIR / "versions").glob("*.py")):
        if path.stem.startswith("__"):
            continue
        revision, down_revision = _revision_fields(path)
        if down_revision == CURRENT_HEAD:
            found.append((path, revision))
    assert found, (
        f"現行 head {CURRENT_HEAD} の次の新規マイグレーションが"
        " web/migrations/versions にありません"
    )
    for path, revision in found:
        assert revision, f"{path.name} に revision がありません"
        assert len(revision) <= 32, (
            f"リビジョンIDは32文字以内でなければなりません: {revision!r}"
        )
        assert revision != CURRENT_HEAD


def test_migration_creates_request_templates_table(scratch_db):
    run_alembic_upgrade(scratch_db_url(scratch_db.info.dbname))
    tables = _scratch_tables(scratch_db)
    assert "ai_request_templates" in tables, (
        "ai_request_templates テーブルがありません"
    )
    cols = _scratch_columns(scratch_db, "ai_request_templates")
    for column in ("id", "name", "body"):
        assert column in cols, f"ai_request_templates.{column} がありません"
    assert cols["name"] == "NO", "ai_request_templates.name は NOT NULL 必須"
    assert cols["body"] == "NO", "ai_request_templates.body は NOT NULL 必須"


def test_migration_seeds_no_initial_templates(scratch_db):
    run_alembic_upgrade(scratch_db_url(scratch_db.info.dbname))
    assert "ai_request_templates" in _scratch_tables(scratch_db), (
        "ai_request_templates テーブルがありません"
    )
    count = scratch_db.execute(
        "SELECT count(*) FROM ai_request_templates"
    ).fetchone()[0]
    assert count == 0, "ai_request_templates に初期データが投入されています"


# ------------------------------------------------------------------- CRUD


def test_templates_list_is_initially_empty(tpl_client, db):
    r = tpl_client.get(TPL_URL)
    assert r.status_code == 200, r.text
    assert _items(r) == []


def test_template_create_returns_201_and_is_listed(tpl_client, db):
    r = _create_template(tpl_client)
    assert r.status_code == 201, r.text
    created = r.json()
    assert created.get("id") is not None, f"作成応答に id がありません: {created!r}"
    assert created.get("name") == NAME
    assert created.get("body") == BODY

    items = _items(tpl_client.get(TPL_URL))
    assert len(items) == 1
    assert items[0].get("id") == created["id"]
    assert items[0].get("name") == NAME
    assert items[0].get("body") == BODY


def test_template_get_by_id(tpl_client, db):
    created = _create_template(tpl_client).json()
    r = tpl_client.get(f"{TPL_URL}/{created['id']}")
    assert r.status_code == 200, r.text
    item = r.json()
    assert item.get("id") == created["id"]
    assert item.get("name") == NAME
    assert item.get("body") == BODY


def test_template_get_missing_is_404_with_detail(tpl_client, db):
    r = tpl_client.get(f"{TPL_URL}/999999")
    assert r.status_code == 404, r.text
    assert _detail_text(r), "404 応答に理由（detail）がありません"


def test_template_update_changes_name_and_body(tpl_client, db):
    created = _create_template(tpl_client).json()
    r = tpl_client.put(
        f"{TPL_URL}/{created['id']}",
        json={"name": UPDATED_NAME, "body": UPDATED_BODY},
    )
    assert r.status_code == 200, r.text
    updated = r.json()
    assert updated.get("id") == created["id"]
    assert updated.get("name") == UPDATED_NAME
    assert updated.get("body") == UPDATED_BODY

    current = tpl_client.get(f"{TPL_URL}/{created['id']}").json()
    assert current.get("name") == UPDATED_NAME
    assert current.get("body") == UPDATED_BODY


def test_template_update_missing_is_404_with_detail(tpl_client, db):
    r = tpl_client.put(
        f"{TPL_URL}/999999", json={"name": NAME, "body": BODY}
    )
    assert r.status_code == 404, r.text
    assert _detail_text(r), "404 応答に理由（detail）がありません"


def test_template_delete_removes_it(tpl_client, db):
    created = _create_template(tpl_client).json()
    r = tpl_client.delete(f"{TPL_URL}/{created['id']}")
    assert r.status_code == 204, r.text
    assert tpl_client.get(f"{TPL_URL}/{created['id']}").status_code == 404
    assert _items(tpl_client.get(TPL_URL)) == []


def test_template_delete_missing_is_404_with_detail(tpl_client, db):
    r = tpl_client.delete(f"{TPL_URL}/999999")
    assert r.status_code == 404, r.text
    assert _detail_text(r), "404 応答に理由（detail）がありません"


# -------------------------------------------------------------- validation

_INVALID_PAYLOADS = [
    pytest.param({"body": BODY}, id="name-missing"),
    pytest.param({"name": "", "body": BODY}, id="name-empty"),
    pytest.param({"name": "   ", "body": BODY}, id="name-blank"),
    pytest.param({"name": NAME}, id="body-missing"),
    pytest.param({"name": NAME, "body": ""}, id="body-empty"),
    pytest.param({"name": NAME, "body": "  \n\t "}, id="body-blank"),
]


@pytest.mark.parametrize("payload", _INVALID_PAYLOADS)
def test_template_create_with_invalid_input_is_422_and_unchanged(
    tpl_client, db, payload
):
    r = tpl_client.post(TPL_URL, json=payload)
    assert r.status_code == 422, r.text
    assert _detail_text(r), "422 応答に理由（detail）がありません"
    assert _items(tpl_client.get(TPL_URL)) == [], (
        "不正な入力でテンプレートが作成されています"
    )


@pytest.mark.parametrize("payload", _INVALID_PAYLOADS)
def test_template_update_with_invalid_input_is_422_and_unchanged(
    tpl_client, db, payload
):
    created = _create_template(tpl_client).json()
    r = tpl_client.put(f"{TPL_URL}/{created['id']}", json=payload)
    assert r.status_code == 422, r.text
    assert _detail_text(r), "422 応答に理由（detail）がありません"
    current = tpl_client.get(f"{TPL_URL}/{created['id']}").json()
    assert current.get("name") == NAME
    assert current.get("body") == BODY


# ------------------------------------------------------------------- logs


def test_template_operations_are_logged_without_body(tpl_client, db):
    created_r = _create_template(tpl_client)
    assert created_r.status_code == 201, created_r.text
    created = created_r.json()

    row = _find_event(db, "ai_request_template.created")
    assert row is not None, (
        f"登録イベント ai_request_template.created が記録されていません: "
        f"{[r['body'] for r in _log_rows(db)]}"
    )
    attrs = json.dumps(row["attributes"], ensure_ascii=False)
    assert NAME in attrs, f"登録イベントの属性に名前が含まれません: {attrs}"
    assert str(created["id"]) in attrs, (
        f"登録イベントの属性に対象の識別子が含まれません: {attrs}"
    )
    assert BODY not in attrs and BODY not in (row["body"] or ""), (
        "登録イベントに本文（body）が含まれています"
    )

    r = tpl_client.put(
        f"{TPL_URL}/{created['id']}",
        json={"name": UPDATED_NAME, "body": UPDATED_BODY},
    )
    assert r.status_code == 200, r.text
    row = _find_event(db, "ai_request_template.updated")
    assert row is not None, (
        "変更イベント ai_request_template.updated が記録されていません"
    )
    attrs = json.dumps(row["attributes"], ensure_ascii=False)
    assert UPDATED_NAME in attrs, (
        f"変更イベントの属性に名前が含まれません: {attrs}"
    )
    assert str(created["id"]) in attrs, (
        f"変更イベントの属性に対象の識別子が含まれません: {attrs}"
    )
    assert UPDATED_BODY not in attrs and UPDATED_BODY not in (row["body"] or ""), (
        "変更イベントに本文（body）が含まれています"
    )

    r = tpl_client.delete(f"{TPL_URL}/{created['id']}")
    assert r.status_code == 204, r.text
    row = _find_event(db, "ai_request_template.deleted")
    assert row is not None, (
        "削除イベント ai_request_template.deleted が記録されていません"
    )
    attrs = json.dumps(row["attributes"], ensure_ascii=False)
    assert UPDATED_NAME in attrs, (
        f"削除イベントの属性に名前が含まれません: {attrs}"
    )
    assert str(created["id"]) in attrs, (
        f"削除イベントの属性に対象の識別子が含まれません: {attrs}"
    )
    assert UPDATED_BODY not in attrs and UPDATED_BODY not in (row["body"] or ""), (
        "削除イベントに本文（body）が含まれています"
    )


def test_template_body_never_appears_in_any_log(tpl_client, db):
    created = _create_template(tpl_client).json()
    tpl_client.put(
        f"{TPL_URL}/{created['id']}",
        json={"name": UPDATED_NAME, "body": UPDATED_BODY},
    )
    tpl_client.delete(f"{TPL_URL}/{created['id']}")
    for row in _log_rows(db):
        blob = (row["body"] or "") + json.dumps(
            row["attributes"], ensure_ascii=False
        )
        assert BODY not in blob, blob
        assert UPDATED_BODY not in blob, blob


# ------------------------------------------------------------ settings page


def test_settings_page_has_template_section_and_empty_note(tpl_client, db):
    r = tpl_client.get("/settings?tab=ai")
    assert r.status_code == 200, r.status_code
    page = r.text
    assert re.search(r"<h[234][^>]*>[^<]*要望テンプレート", page), (
        "「要望テンプレート」節が設定画面にありません"
    )
    assert "要望テンプレートの追加" in page
    assert "要望テンプレートはまだ登録がありません。" in page


def test_settings_page_lists_registered_templates(tpl_client, db):
    _create_template(tpl_client)
    _create_template(tpl_client, name=NAME2, body=BODY2)
    page = tpl_client.get("/settings?tab=ai").text
    assert NAME in page
    assert BODY in page
    assert NAME2 in page
    assert BODY2 in page
    assert "要望テンプレートはまだ登録がありません。" not in page


# ------------------------------------------------------------- detail page


def test_detail_page_shows_template_row_when_templates_exist(
    tpl_client, db
):
    _seed_detail_page(tpl_client, db)
    _create_template(tpl_client)
    _create_template(tpl_client, name=NAME2, body=BODY2)
    r = tpl_client.get(f"/stocks/{CODE}")
    assert r.status_code == 200, r.status_code
    page = r.text
    section = page[page.index("AI相談"):]

    assert "定型質問" in section, "「定型質問」の行が表示されていません"
    # 行の位置: モデル選択の下・要望欄の上。
    idx_model = section.index("モデル（接続）")
    idx_template = section.index("定型質問")
    idx_request = section.index('name="request"')
    assert idx_model < idx_template < idx_request, (
        "定型質問の行はモデル選択の下・要望欄の上に表示されなければ"
        "なりません"
    )

    # 定型質問のセレクト: 先頭は「選択してください」、続いて
    # 登録済みテンプレート名。
    row_segment = section[idx_template:idx_request]
    m = re.search(r"<select[^>]*>(.*?)</select>", row_segment, re.S)
    assert m, "定型質問のセレクトがありません"
    options = [
        re.sub(r"<[^>]+>", "", opt).strip()
        for opt in re.findall(r"<option[^>]*>(.*?)</option>", m.group(1), re.S)
    ]
    assert options, "定型質問のセレクトに選択肢がありません"
    assert options[0] == "選択してください", (
        f"先頭の選択肢は「選択してください」でなければなりません: {options!r}"
    )
    assert NAME in options[1:], f"テンプレート名が選択肢にありません: {options!r}"
    assert NAME2 in options[1:], (
        f"テンプレート名が選択肢にありません: {options!r}"
    )

    # 「挿入」ボタンが同じ行にあること。
    assert "<button" in row_segment and "挿入" in row_segment, (
        "定型質問の行に「挿入」ボタンがありません"
    )

    # 挿入に必要なテンプレート本文が画面（HTML/JS）から取得できる
    # 形で含まれること。
    assert BODY in page, "テンプレート本文が画面に含まれていません"
    assert BODY2 in page, "テンプレート本文が画面に含まれていません"


def test_detail_page_hides_template_row_when_no_templates(tpl_client, db):
    _seed_detail_page(tpl_client, db)
    r = tpl_client.get(f"/stocks/{CODE}")
    assert r.status_code == 200, r.status_code
    section = r.text[r.text.index("AI相談"):]
    assert "定型質問" not in section, (
        "テンプレートが0件のとき定型質問の行は表示されません"
    )
    assert "挿入" not in section, (
        "テンプレートが0件のとき「挿入」ボタンは表示されません"
    )


def test_detail_page_request_field_label_and_rows(tpl_client, db):
    _seed_detail_page(tpl_client, db)
    _create_template(tpl_client)
    r = tpl_client.get(f"/stocks/{CODE}")
    assert r.status_code == 200, r.status_code
    page = r.text
    assert "追加の要望（任意）" in page, (
        "要望欄のラベルは「追加の要望（任意）」でなければなりません"
    )
    m = re.search(r'<textarea[^>]*name="request"[^>]*>', page)
    assert m, "要望欄のテキストエリアがありません"
    assert 'rows="5"' in m.group(0), (
        f"要望欄のテキストエリアは rows=5 でなければなりません: {m.group(0)}"
    )
