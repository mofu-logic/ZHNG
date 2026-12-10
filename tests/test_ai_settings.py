"""Issue #75 第1段: AI相談の土台（AIモデル接続・AIスキルの設定まわり）。

仕様の正典は Issue #75 のコメント（2026-12-09 の AI相談の仕様決定／
モック段階の追加決定）と、モックの settings.html の AI 節。本ファイルは
実装に先立って、その振る舞いを失敗するテストで固定する。

本テストが固定する契約（分割仕様で未固定だった命名はここで決める）:

1. データ基盤: Alembic マイグレーション（web/migrations）で2テーブルを
   追加する。テーブル名は ``ai_connections`` と ``ai_skills``。
   - ai_connections: 接続名（name）・エンドポイント（endpoint 系の列）・
     APIキー（api_key、NULL 可）・使用モデル（model）を保持する。
   - ai_skills: フロントマターを含む Markdown 本文を保持する列を持つ。
     一覧表示用の名前・説明はフロントマターから引く。
   - 初期データは投入しない（適用直後は両テーブルとも空）。
2. API は既存の /api/v1 の方式に合わせる。
   - GET/POST /api/v1/ai-connections、GET/PUT/DELETE
     /api/v1/ai-connections/{id}
   - POST /api/v1/ai-connections/models: モデル一覧取得。
     入力は {"endpoint": ..., "api_key": ...（省略可）}、成功時は
     モデル名の一覧（{"models": [...]} 等、モデル名が読み取れる形）を返す。
   - GET/POST /api/v1/ai-skills、GET/PUT/DELETE /api/v1/ai-skills/{id}
     登録・編集の入力は Markdown を1つのフィールドで受ける
     （{"markdown": ...} 系。応答側の本文フィールド名は命名ゆれを許容）。
   - 接続の作成・更新の入力は {"name", "endpoint", "api_key", "model"}。
3. 登録ゲート（接続）: 使用モデルが確定していない（model が欠落・空・
   null）接続の作成・更新は、サーバが理由（detail）つきで拒否する。
   モデル一覧取得だけでは接続は作られない（一覧に行として現れない）。
4. APIキー: 編集時にキー欄が空欄（または欠落）なら既存キーを保持し、
   入力したら差し替える。いかなる API 応答にもキー値を含めない
   （「設定済み」かどうかの表現のみ）。キーなし接続も作成できる。
5. スキル: フロントマターに name が無い等の不備は、理由を表示できる
   形でサーバが拒否する。名前・説明はフロントマターから抽出して
   一覧に出る。本文は保存した内容がそのまま取得できる。
6. アプリログ（emit_event の既存方式）: 接続の登録・変更・削除、
   スキルの登録・変更・削除、モデル一覧取得の成功と失敗（＋理由）を、
   既存のドメイン.アクション形式のイベント名で記録する。
   APIキーの値はイベント名・属性・本文のどこにも含めない。
7. 設定画面（GET /settings）に「AIモデル接続」「AIスキル」の2節があり、
   モックで確定した追加ボタン（「モデル接続の追加」「スキルの追加」）
   と登録済みの接続・スキルが表示される。

モデル一覧取得の対象 HTTP は httpx をフェイクに差し替えてモックし、
実ネットワーク・実時刻には依存しない。

Red の確認（想定）: 現行コードには2テーブルも各エンドポイントも
設定画面の AI 節も無いため、マイグレーション系はテーブル不在、
API 系は 404、画面系は節・ボタンのアサーションで失敗する想定。
セットアップ由来のエラー（DB 接続等）では失敗しないこと。
"""

import json
import re
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from conftest import (
    DB_AVAILABLE,
    TEST_DB_URL,
    run_alembic_upgrade,
    scratch_db_url,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = REPO_ROOT / "web" / "migrations"

CONN_URL = "/api/v1/ai-connections"
MODELS_URL = "/api/v1/ai-connections/models"
SKILL_URL = "/api/v1/ai-skills"

ENDPOINT = "https://ai.example.test/v1"
SECRET_KEY = "test-only-fake-key-1111"
REPLACEMENT_KEY = "test-only-replacement-key-2222"

SKILL_MD = (
    "---\n"
    "name: screening\n"
    "description: バフェット流に企業価値を評価し割安な投資候補を分析する\n"
    "---\n"
    "\n"
    "# スクリーニング\n"
    "\n"
    "本文はそのまま保存される。\n"
)
SKILL_MD_UPDATED = (
    "---\n"
    "name: screening-renamed\n"
    "description: 更新後の説明文\n"
    "---\n"
    "\n"
    "# 更新後の見出し\n"
    "\n"
    "差し替えた本文。\n"
)


# ---------------------------------------------------------------- helpers


def _clean_ai_tables(db):
    for table in ("ai_connections", "ai_skills"):
        try:
            db.execute(f"DELETE FROM {table}")
            db.commit()
        except Exception:
            db.rollback()


@pytest.fixture()
def ai_client(client, db):
    _clean_ai_tables(db)
    yield client
    _clean_ai_tables(db)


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
        for key in ("items", "connections", "skills", "results", "data"):
            if isinstance(body.get(key), list):
                return body[key]
    raise AssertionError(f"一覧応答からリストが読み取れません: {body!r}")


def _field(item, *names):
    for name in names:
        if isinstance(item, dict) and item.get(name) is not None:
            return item[name]
    return None


def _conn_endpoint(item):
    return _field(item, "endpoint", "endpoint_url", "url", "base_url")


def _conn_model(item):
    return _field(item, "model", "model_name", "selected_model")


def _api_key_set(item):
    """キー設定済みかどうかを応答から読む（表現の命名ゆれを許容）。"""
    for key in ("api_key_set", "has_api_key", "api_key_configured",
                "key_set", "has_key"):
        if isinstance(item.get(key), bool):
            return item[key]
    for key in ("api_key", "api_key_display", "api_key_masked", "key"):
        value = item.get(key)
        if isinstance(value, str) and value:
            # マスク表現であること自体は呼び出し側で検証する。ここでは
            # 「設定済み」を表す文言かどうかだけを見る。
            if any(w in value for w in ("設定済み", "あり", "••••", "****")):
                return True
            if any(w in value for w in ("なし", "未設定")):
                return False
    return None


def _skill_body(item):
    return _field(
        item, "markdown", "content", "body", "skill_md", "text", "md"
    )


def _models_from_response(response):
    body = response.json()
    raw = body
    if isinstance(body, dict):
        for key in ("models", "model_names", "items", "data"):
            if isinstance(body.get(key), list):
                raw = body[key]
                break
    assert isinstance(raw, list), f"モデル一覧が読み取れません: {body!r}"
    names = []
    for entry in raw:
        if isinstance(entry, str):
            names.append(entry)
        elif isinstance(entry, dict):
            name = _field(entry, "id", "name", "model")
            assert name, f"モデル要素から名前が読み取れません: {entry!r}"
            names.append(name)
    return names


def _create_connection(client, **overrides):
    payload = {
        "name": "テスト接続",
        "endpoint": ENDPOINT,
        "api_key": SECRET_KEY,
        "model": "model-a",
    }
    payload.update(overrides)
    return client.post(CONN_URL, json=payload)


def _create_skill(client, markdown=SKILL_MD):
    return client.post(SKILL_URL, json={"markdown": markdown})


def _stored_api_key(db, name="テスト接続"):
    try:
        row = db.execute(
            "SELECT api_key FROM ai_connections WHERE name = %s", (name,)
        ).fetchone()
    except Exception:
        db.rollback()
        raise AssertionError("ai_connections.api_key 列がありません")
    assert row is not None, "接続が DB に保存されていません"
    return row["api_key"]


def _log_rows(db):
    return db.execute("SELECT * FROM app_logs").fetchall()


def _find_event(db, *required_fragments):
    """body に全フラグメント（正規表現）を含むログ行を探す。"""
    for row in _log_rows(db):
        body = row["body"] or ""
        if all(re.search(p, body) for p in required_fragments):
            return row
    return None


# ------------------------------------------------------- fake /models HTTP


class _FakeModelsResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or (
            json.dumps(payload) if payload is not None else ""
        )

    def json(self):
        if self._payload is None:
            raise ValueError("no json payload")
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"status {self.status_code}",
                request=httpx.Request("GET", ENDPOINT + "/models"),
                response=self,
            )


class _RequestedUrls(list):
    """叩かれた URL のリスト（従来の使い方）＋ヘッダ付き記録 ``calls``。

    ``calls`` は ``{"url": str, "headers": dict}`` のリストで、
    Authorization ヘッダなど、サーバ側が送ったヘッダを検証できる。
    """

    def __init__(self):
        super().__init__()
        self.calls = []


def install_fake_models(monkeypatch, mode="ok"):
    """httpx の AsyncClient / Client を /models 用フェイクに差し替える。

    mode: "ok"（モデル2件）/ "http401"（理由つき失敗）/ "connect_error"
    戻り値は、サーバ側が実際に叩いた URL の記録リスト。
    戻り値の ``.calls`` には URL とリクエストヘッダの記録も入る。
    """
    requested = _RequestedUrls()
    payload = {"data": [{"id": "model-a"}, {"id": "model-b"}]}

    def respond(url, headers=None):
        requested.append(str(url))
        requested.calls.append(
            {"url": str(url), "headers": dict(headers or {})}
        )
        if mode == "connect_error":
            raise httpx.ConnectError(
                "connection refused by fake",
                request=httpx.Request("GET", str(url)),
            )
        if mode == "http401":
            return _FakeModelsResponse(
                401,
                payload={"error": {"message": "Invalid API key provided"}},
            )
        return _FakeModelsResponse(200, payload=payload)

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, **kwargs):
            return respond(url, headers=kwargs.get("headers"))

        async def post(self, url, **kwargs):
            return respond(url, headers=kwargs.get("headers"))

    real_client = httpx.Client

    class FakeSyncClient:
        def __init__(self, *args, **kwargs):
            # TestClient 等が transport 指定で作る場合は実物へ委譲する。
            self._real = None
            if args or "transport" in kwargs:
                self._real = real_client(*args, **kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, **kwargs):
            if self._real is not None:
                return self._real.get(url, **kwargs)
            return respond(url, headers=kwargs.get("headers"))

        def post(self, url, **kwargs):
            if self._real is not None:
                return self._real.post(url, **kwargs)
            return respond(url, headers=kwargs.get("headers"))

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(httpx, "Client", FakeSyncClient)
    return requested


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
    scratch = f"{base}_ai_scratch"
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
    return {
        row[0]
        for row in conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        ).fetchall()
    }


def test_migration_creates_ai_tables_with_expected_columns(scratch_db):
    run_alembic_upgrade(scratch_db_url(scratch_db.info.dbname))
    tables = _scratch_tables(scratch_db)
    assert "ai_connections" in tables, "ai_connections テーブルがありません"
    assert "ai_skills" in tables, "ai_skills テーブルがありません"

    conn_cols = _scratch_columns(scratch_db, "ai_connections")
    for column in ("id", "name", "api_key", "model"):
        assert column in conn_cols, f"ai_connections.{column} がありません"
    assert conn_cols & {"endpoint", "endpoint_url", "url", "base_url"}, (
        f"ai_connections にエンドポイント列がありません: {sorted(conn_cols)}"
    )

    skill_cols = _scratch_columns(scratch_db, "ai_skills")
    assert "id" in skill_cols, "ai_skills.id がありません"
    assert skill_cols & {
        "markdown", "content", "body", "skill_md", "text", "md",
    }, f"ai_skills に Markdown 本文列がありません: {sorted(skill_cols)}"


def test_migration_seeds_no_initial_ai_data(scratch_db):
    run_alembic_upgrade(scratch_db_url(scratch_db.info.dbname))
    for table in ("ai_connections", "ai_skills"):
        count = scratch_db.execute(
            f"SELECT count(*) FROM {table}"
        ).fetchone()[0]
        assert count == 0, f"{table} に初期データが投入されています"


def test_new_migration_file_exists_beyond_0006():
    files = sorted((MIGRATIONS_DIR / "versions").glob("*.py"))
    stems = [f.stem for f in files if not f.stem.startswith("__")]
    assert any(not s.startswith("000") or s[:4] > "0006" for s in stems), (
        "0006 以降の新規マイグレーションが web/migrations/versions に"
        f"ありません: {stems}"
    )


# ------------------------------------------------------- connections CRUD


def test_connections_list_is_initially_empty(ai_client, db):
    r = ai_client.get(CONN_URL)
    assert r.status_code == 200
    assert _items(r) == []


def test_connection_create_returns_201_and_is_listed(ai_client, db):
    r = _create_connection(ai_client)
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["name"] == "テスト接続"
    assert _conn_endpoint(created) == ENDPOINT
    assert _conn_model(created) == "model-a"

    items = _items(ai_client.get(CONN_URL))
    assert len(items) == 1
    assert items[0]["name"] == "テスト接続"
    assert _conn_endpoint(items[0]) == ENDPOINT
    assert _conn_model(items[0]) == "model-a"


def test_connection_get_by_id(ai_client, db):
    created = _create_connection(ai_client).json()
    r = ai_client.get(f"{CONN_URL}/{created['id']}")
    assert r.status_code == 200
    assert r.json()["name"] == "テスト接続"
    assert _conn_model(r.json()) == "model-a"


def test_connection_get_missing_is_404(ai_client, db):
    assert _create_connection(ai_client).status_code == 201
    r = ai_client.get(f"{CONN_URL}/999999")
    assert r.status_code == 404


def test_connection_update_changes_fields(ai_client, db):
    created = _create_connection(ai_client).json()
    r = ai_client.put(
        f"{CONN_URL}/{created['id']}",
        json={
            "name": "改名接続",
            "endpoint": "https://other.example.test/v1",
            "api_key": SECRET_KEY,
            "model": "model-b",
        },
    )
    assert r.status_code == 200, r.text
    updated = r.json()
    assert updated["name"] == "改名接続"
    assert _conn_endpoint(updated) == "https://other.example.test/v1"
    assert _conn_model(updated) == "model-b"


def test_connection_update_missing_is_404(ai_client, db):
    assert _create_connection(ai_client).status_code == 201
    r = ai_client.put(
        f"{CONN_URL}/999999",
        json={"name": "x", "endpoint": ENDPOINT, "model": "model-a"},
    )
    assert r.status_code == 404


def test_connection_delete_removes_it(ai_client, db):
    created = _create_connection(ai_client).json()
    r = ai_client.delete(f"{CONN_URL}/{created['id']}")
    assert r.status_code == 204, r.text
    assert _items(ai_client.get(CONN_URL)) == []
    assert ai_client.get(f"{CONN_URL}/{created['id']}").status_code == 404


def test_connection_delete_missing_is_404(ai_client, db):
    assert _create_connection(ai_client).status_code == 201
    r = ai_client.delete(f"{CONN_URL}/999999")
    assert r.status_code == 404


# ------------------------------------------------------------ API key care


def test_api_key_value_never_appears_in_responses(ai_client, db):
    created = _create_connection(ai_client)
    assert SECRET_KEY not in created.text
    conn_id = created.json()["id"]
    assert _api_key_set(created.json()) is True, (
        f"キー設定済みの表現が応答から読み取れません: {created.json()!r}"
    )
    for response in (
        ai_client.get(CONN_URL),
        ai_client.get(f"{CONN_URL}/{conn_id}"),
    ):
        assert SECRET_KEY not in response.text
        items = (
            _items(response)
            if isinstance(response.json(), (list, dict))
            and response.request.url.path == CONN_URL
            else [response.json()]
        )
        for item in items:
            assert _api_key_set(item) is True


def test_connection_without_api_key_can_be_created(ai_client, db):
    r = _create_connection(ai_client, api_key=None)
    assert r.status_code == 201, r.text
    assert _api_key_set(r.json()) is False, (
        f"キーなしの表現が応答から読み取れません: {r.json()!r}"
    )
    assert _stored_api_key(db) is None


def test_api_key_is_stored_on_create(ai_client, db):
    _create_connection(ai_client)
    assert _stored_api_key(db) == SECRET_KEY


def test_update_with_empty_api_key_keeps_existing_key(ai_client, db):
    created = _create_connection(ai_client).json()
    r = ai_client.put(
        f"{CONN_URL}/{created['id']}",
        json={
            "name": "テスト接続",
            "endpoint": ENDPOINT,
            "api_key": "",
            "model": "model-b",
        },
    )
    assert r.status_code == 200, r.text
    assert _api_key_set(r.json()) is True
    assert _stored_api_key(db) == SECRET_KEY


def test_update_without_api_key_field_keeps_existing_key(ai_client, db):
    created = _create_connection(ai_client).json()
    r = ai_client.put(
        f"{CONN_URL}/{created['id']}",
        json={"name": "テスト接続", "endpoint": ENDPOINT,
              "model": "model-b"},
    )
    assert r.status_code == 200, r.text
    assert _stored_api_key(db) == SECRET_KEY


def test_update_with_new_api_key_replaces_it(ai_client, db):
    created = _create_connection(ai_client).json()
    r = ai_client.put(
        f"{CONN_URL}/{created['id']}",
        json={
            "name": "テスト接続",
            "endpoint": ENDPOINT,
            "api_key": REPLACEMENT_KEY,
            "model": "model-a",
        },
    )
    assert r.status_code == 200, r.text
    assert REPLACEMENT_KEY not in r.text
    assert _stored_api_key(db) == REPLACEMENT_KEY


# ------------------------------------------------------------- model gate


@pytest.mark.parametrize(
    "payload_extra",
    [
        {},                              # model 欠落
        {"model": ""},                   # model 空文字
        {"model": None},                 # model null
        {"model": "   "},                # model 空白のみ
    ],
)
def test_create_without_confirmed_model_is_rejected_with_reason(
    ai_client, db, payload_extra
):
    payload = {"name": "未確定接続", "endpoint": ENDPOINT,
               "api_key": SECRET_KEY}
    payload.update(payload_extra)
    r = ai_client.post(CONN_URL, json=payload)
    assert r.status_code in (400, 422), r.text
    detail = _detail_text(r)
    assert detail and detail != "None", "拒否理由（detail）がありません"
    assert re.search(r"モデル|model", detail, re.I), (
        f"拒否理由がモデル未確定であることを示していません: {detail}"
    )
    # 拒否された接続は保存されていないこと。
    assert _items(ai_client.get(CONN_URL)) == []


def test_update_without_confirmed_model_is_rejected_and_unchanged(
    ai_client, db
):
    created = _create_connection(ai_client).json()
    r = ai_client.put(
        f"{CONN_URL}/{created['id']}",
        json={"name": "テスト接続", "endpoint": ENDPOINT, "model": ""},
    )
    assert r.status_code in (400, 422), r.text
    detail = _detail_text(r)
    assert re.search(r"モデル|model", detail, re.I), detail
    current = ai_client.get(f"{CONN_URL}/{created['id']}").json()
    assert _conn_model(current) == "model-a"


def test_fetching_models_alone_does_not_create_connection(
    ai_client, db, monkeypatch
):
    install_fake_models(monkeypatch, mode="ok")
    r = ai_client.post(
        MODELS_URL, json={"endpoint": ENDPOINT, "api_key": SECRET_KEY}
    )
    assert r.status_code == 200, r.text
    assert _items(ai_client.get(CONN_URL)) == []


# ------------------------------------------------------------ models fetch


def test_models_fetch_success_returns_model_names(ai_client, db, monkeypatch):
    requested = install_fake_models(monkeypatch, mode="ok")
    r = ai_client.post(
        MODELS_URL, json={"endpoint": ENDPOINT, "api_key": SECRET_KEY}
    )
    assert r.status_code == 200, r.text
    assert _models_from_response(r) == ["model-a", "model-b"]
    # サーバ側が対象エンドポイントの /models を叩いたこと。
    assert requested, "サーバ側から対象エンドポイントへの HTTP がありません"
    assert any(
        url.startswith(ENDPOINT) and url.rstrip("/").endswith("/models")
        for url in requested
    ), requested
    # 入力途中のキーが応答に含まれないこと。
    assert SECRET_KEY not in r.text


def test_models_fetch_without_key_succeeds(ai_client, db, monkeypatch):
    install_fake_models(monkeypatch, mode="ok")
    r = ai_client.post(MODELS_URL, json={"endpoint": ENDPOINT})
    assert r.status_code == 200, r.text
    assert _models_from_response(r) == ["model-a", "model-b"]


def test_models_fetch_http_error_returns_reason(ai_client, db, monkeypatch):
    install_fake_models(monkeypatch, mode="http401")
    r = ai_client.post(
        MODELS_URL, json={"endpoint": ENDPOINT, "api_key": SECRET_KEY}
    )
    assert r.status_code != 200, r.text
    detail = _detail_text(r)
    assert detail and detail != "None", "失敗理由が返っていません"
    assert re.search(r"401|Invalid API key|認証|キー", detail), detail
    assert SECRET_KEY not in r.text


def test_models_fetch_connect_error_returns_reason(ai_client, db, monkeypatch):
    install_fake_models(monkeypatch, mode="connect_error")
    r = ai_client.post(
        MODELS_URL, json={"endpoint": ENDPOINT, "api_key": SECRET_KEY}
    )
    assert r.status_code != 200, r.text
    detail = _detail_text(r)
    assert detail and detail != "None", "失敗理由が返っていません"
    assert re.search(r"接続|到達|connect|refused|通信|タイムアウト", detail, re.I), detail
    assert SECRET_KEY not in r.text


# ----------------------------------------------------------------- skills


def test_skills_list_is_initially_empty(ai_client, db):
    r = ai_client.get(SKILL_URL)
    assert r.status_code == 200
    assert _items(r) == []


def test_skill_create_extracts_name_and_description(ai_client, db):
    r = _create_skill(ai_client)
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["name"] == "screening"
    description = _field(created, "description", "desc", "summary")
    assert description and "バフェット流" in description

    items = _items(ai_client.get(SKILL_URL))
    assert len(items) == 1
    assert items[0]["name"] == "screening"
    item_desc = _field(items[0], "description", "desc", "summary")
    assert item_desc and "バフェット流" in item_desc


def test_skill_get_returns_body_verbatim(ai_client, db):
    created = _create_skill(ai_client).json()
    r = ai_client.get(f"{SKILL_URL}/{created['id']}")
    assert r.status_code == 200
    assert _skill_body(r.json()) == SKILL_MD


def test_skill_get_missing_is_404(ai_client, db):
    assert _create_skill(ai_client).status_code == 201
    assert ai_client.get(f"{SKILL_URL}/999999").status_code == 404


def test_skill_update_replaces_body_and_frontmatter(ai_client, db):
    created = _create_skill(ai_client).json()
    r = ai_client.put(
        f"{SKILL_URL}/{created['id']}", json={"markdown": SKILL_MD_UPDATED}
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "screening-renamed"
    current = ai_client.get(f"{SKILL_URL}/{created['id']}").json()
    assert _skill_body(current) == SKILL_MD_UPDATED
    description = _field(current, "description", "desc", "summary")
    assert description and "更新後の説明文" in description


def test_skill_update_missing_is_404(ai_client, db):
    assert _create_skill(ai_client).status_code == 201
    r = ai_client.put(f"{SKILL_URL}/999999", json={"markdown": SKILL_MD})
    assert r.status_code == 404


def test_skill_delete_removes_it(ai_client, db):
    created = _create_skill(ai_client).json()
    r = ai_client.delete(f"{SKILL_URL}/{created['id']}")
    assert r.status_code == 204, r.text
    assert _items(ai_client.get(SKILL_URL)) == []
    assert ai_client.get(f"{SKILL_URL}/{created['id']}").status_code == 404


def test_skill_delete_missing_is_404(ai_client, db):
    assert _create_skill(ai_client).status_code == 201
    assert ai_client.delete(f"{SKILL_URL}/999999").status_code == 404


@pytest.mark.parametrize(
    "markdown",
    [
        # フロントマターはあるが name が無い
        "---\ndescription: 名前なしスキル\n---\n\n# 本文\n",
        # フロントマター自体が無い
        "# フロントマターなし\n\n本文だけ。\n",
        # name が空
        "---\nname: \ndescription: 空名\n---\n\n# 本文\n",
        # 空入力
        "",
    ],
)
def test_skill_without_name_is_rejected_with_reason(
    ai_client, db, markdown
):
    r = _create_skill(ai_client, markdown=markdown)
    assert r.status_code in (400, 422), r.text
    detail = _detail_text(r)
    assert detail and detail != "None", "拒否理由（detail）がありません"
    assert re.search(
        r"name|名前|フロントマター|frontmatter|front matter", detail, re.I
    ), f"拒否理由が不備の内容を示していません: {detail}"
    assert _items(ai_client.get(SKILL_URL)) == []


def test_skill_update_without_name_is_rejected_and_unchanged(ai_client, db):
    created = _create_skill(ai_client).json()
    r = ai_client.put(
        f"{SKILL_URL}/{created['id']}",
        json={"markdown": "# フロントマターなし\n"},
    )
    assert r.status_code in (400, 422), r.text
    current = ai_client.get(f"{SKILL_URL}/{created['id']}").json()
    assert _skill_body(current) == SKILL_MD


# ------------------------------------------------------------------ logs


def test_connection_operations_are_logged(ai_client, db):
    created = _create_connection(ai_client).json()
    row = _find_event(db, r"ai", r"(added|created|registered)")
    assert row is not None, (
        f"接続登録のログがありません: {[r['body'] for r in _log_rows(db)]}"
    )
    attrs = json.dumps(row["attributes"], ensure_ascii=False)
    assert "テスト接続" in attrs or str(created["id"]) in attrs, attrs

    ai_client.put(
        f"{CONN_URL}/{created['id']}",
        json={"name": "改名接続", "endpoint": ENDPOINT,
              "api_key": SECRET_KEY, "model": "model-b"},
    )
    assert _find_event(db, r"ai", r"(updated|changed|edited)") is not None

    ai_client.delete(f"{CONN_URL}/{created['id']}")
    assert _find_event(db, r"ai", r"(deleted|removed)") is not None


def test_skill_operations_are_logged(ai_client, db):
    created = _create_skill(ai_client).json()
    row = _find_event(db, r"skill|スキル", r"(added|created|registered)")
    assert row is not None, (
        f"スキル登録のログがありません: {[r['body'] for r in _log_rows(db)]}"
    )
    attrs = json.dumps(row["attributes"], ensure_ascii=False)
    assert "screening" in attrs or str(created["id"]) in attrs, attrs

    ai_client.put(
        f"{SKILL_URL}/{created['id']}", json={"markdown": SKILL_MD_UPDATED}
    )
    assert _find_event(
        db, r"skill|スキル", r"(updated|changed|edited)"
    ) is not None

    ai_client.delete(f"{SKILL_URL}/{created['id']}")
    assert _find_event(db, r"skill|スキル", r"(deleted|removed)") is not None


def test_models_fetch_success_and_failure_are_logged(
    ai_client, db, monkeypatch
):
    install_fake_models(monkeypatch, mode="ok")
    ai_client.post(
        MODELS_URL, json={"endpoint": ENDPOINT, "api_key": SECRET_KEY}
    )
    row = _find_event(db, r"(model|ai)", r"(fetched|retrieved|listed|fetch)")
    assert row is not None, (
        f"モデル一覧取得（成功）のログがありません: "
        f"{[r['body'] for r in _log_rows(db)]}"
    )

    install_fake_models(monkeypatch, mode="http401")
    ai_client.post(
        MODELS_URL, json={"endpoint": ENDPOINT, "api_key": SECRET_KEY}
    )
    failure_rows = [
        r for r in _log_rows(db)
        if re.search(r"(model|ai)", r["body"] or "")
        and re.search(r"(fail|error|failed)", r["body"] or "")
    ]
    if not failure_rows:
        # イベント名で失敗と分からない場合は、失敗理由を含む属性や
        # ERROR/WARNING の重大度で失敗記録とみなせる行を探す。
        failure_rows = [
            r for r in _log_rows(db)
            if re.search(r"(model|ai)", r["body"] or "")
            and (
                r["severity"] in ("ERROR", "WARNING")
                or re.search(
                    r"401|Invalid API key|error|reason|失敗",
                    json.dumps(r["attributes"], ensure_ascii=False),
                )
            )
        ]
    assert failure_rows, (
        f"モデル一覧取得（失敗）のログがありません: "
        f"{[r['body'] for r in _log_rows(db)]}"
    )
    # 失敗の記録には理由が含まれること。
    blob = " ".join(
        (r["body"] or "")
        + json.dumps(r["attributes"], ensure_ascii=False)
        for r in failure_rows
    )
    assert re.search(r"401|Invalid API key|認証|キー|error|reason|理由",
                     blob), blob


def test_api_key_value_never_appears_in_logs(ai_client, db, monkeypatch,
                                            capsys):
    created = _create_connection(ai_client).json()
    ai_client.put(
        f"{CONN_URL}/{created['id']}",
        json={"name": "テスト接続", "endpoint": ENDPOINT,
              "api_key": REPLACEMENT_KEY, "model": "model-b"},
    )
    install_fake_models(monkeypatch, mode="ok")
    ai_client.post(
        MODELS_URL, json={"endpoint": ENDPOINT, "api_key": SECRET_KEY}
    )
    install_fake_models(monkeypatch, mode="http401")
    ai_client.post(
        MODELS_URL, json={"endpoint": ENDPOINT, "api_key": REPLACEMENT_KEY}
    )
    ai_client.delete(f"{CONN_URL}/{created['id']}")

    for row in _log_rows(db):
        blob = (row["body"] or "") + json.dumps(
            row["attributes"], ensure_ascii=False
        )
        assert SECRET_KEY not in blob, blob
        assert REPLACEMENT_KEY not in blob, blob
    stdout = capsys.readouterr().out
    assert SECRET_KEY not in stdout
    assert REPLACEMENT_KEY not in stdout


# ------------------------------------------------------------ settings page


def test_settings_page_has_ai_sections(ai_client, db):
    r = ai_client.get("/settings?tab=ai")
    assert r.status_code == 200
    page = r.text
    assert re.search(r"<h[234][^>]*>[^<]*AIモデル接続", page), (
        "「AIモデル接続」節が設定画面にありません"
    )
    assert re.search(r"<h[234][^>]*>[^<]*AIスキル", page), (
        "「AIスキル」節が設定画面にありません"
    )
    assert "モデル接続の追加" in page
    assert "スキルの追加" in page


def test_settings_page_lists_registered_connections_and_skills(
    ai_client, db
):
    _create_connection(ai_client)
    _create_skill(ai_client)
    page = ai_client.get("/settings?tab=ai").text
    assert "テスト接続" in page
    assert ENDPOINT in page
    assert "model-a" in page
    # 一覧でもキー値は出ず、「設定済み」の表現のみであること。
    assert SECRET_KEY not in page
    assert "設定済み" in page
    assert "screening" in page
    assert "バフェット流" in page


# --------------------------------------- models fetch: stored key fallback
#
# 編集時のモデル一覧取得の修正仕様（合意済み）:
# - モデル一覧取得のリクエストに接続ID（connection_id）を含められる。
# - キーが空欄かつ接続IDがある場合は、サーバ側でその接続の保存済み
#   キーを使って /models を叩く。
# - キーが入力されている場合は入力値を優先する。
# - 接続IDがない場合（新規作成時）は従来どおり。
# - 接続IDが指す接続が存在しない場合は、キーなしとして従来どおり
#   振る舞う（保存済みキー参照でエラーにならない）。
# - 保存済みキーの値は応答のどこにも出ない。

OTHER_STORED_KEY = "test-only-other-stored-key-3333"


def _last_call_headers(requested):
    assert requested.calls, "サーバ側から対象エンドポイントへの HTTP がありません"
    return requested.calls[-1]["headers"]


def _authorization(requested):
    return _last_call_headers(requested).get("Authorization")


@pytest.mark.parametrize("api_key_field", ["omitted", "empty"])
def test_models_fetch_with_connection_id_uses_stored_key_when_key_blank(
    ai_client, db, monkeypatch, api_key_field
):
    created = _create_connection(ai_client)
    assert created.status_code == 201, created.text
    conn_id = created.json()["id"]
    assert _stored_api_key(db) == SECRET_KEY

    requested = install_fake_models(monkeypatch, mode="ok")
    payload = {"endpoint": ENDPOINT, "connection_id": conn_id}
    if api_key_field == "empty":
        payload["api_key"] = ""
    r = ai_client.post(MODELS_URL, json=payload)

    assert r.status_code == 200, r.text
    assert _models_from_response(r) == ["model-a", "model-b"]
    # サーバが対象エンドポイントの /models を叩いたこと。
    assert requested.calls[-1]["url"].rstrip("/").endswith("/models")
    # 空欄時は保存済みキーが Authorization に使われること。
    assert _authorization(requested) == f"Bearer {SECRET_KEY}", (
        f"保存済みキーが Authorization に使われていません: "
        f"{requested.calls!r}"
    )
    # 保存済みキーの値が応答本文に含まれないこと。
    assert SECRET_KEY not in r.text


def test_models_fetch_with_connection_id_uses_that_connections_key(
    ai_client, db, monkeypatch
):
    first = _create_connection(ai_client)
    assert first.status_code == 201, first.text
    second = _create_connection(
        ai_client, name="別接続", api_key=OTHER_STORED_KEY
    )
    assert second.status_code == 201, second.text

    requested = install_fake_models(monkeypatch, mode="ok")
    r = ai_client.post(
        MODELS_URL,
        json={"endpoint": ENDPOINT,
              "connection_id": second.json()["id"]},
    )
    assert r.status_code == 200, r.text
    # 指定した接続のキーだけが使われ、別の接続のキーは使われないこと。
    assert _authorization(requested) == f"Bearer {OTHER_STORED_KEY}", (
        f"接続IDで指定した接続の保存済みキーが使われていません: "
        f"{requested.calls!r}"
    )
    assert OTHER_STORED_KEY not in r.text
    assert SECRET_KEY not in r.text


def test_models_fetch_with_connection_id_prefers_input_key(
    ai_client, db, monkeypatch
):
    created = _create_connection(ai_client)
    assert created.status_code == 201, created.text

    requested = install_fake_models(monkeypatch, mode="ok")
    r = ai_client.post(
        MODELS_URL,
        json={
            "endpoint": ENDPOINT,
            "connection_id": created.json()["id"],
            "api_key": REPLACEMENT_KEY,
        },
    )
    assert r.status_code == 200, r.text
    assert _models_from_response(r) == ["model-a", "model-b"]
    # 入力キーが優先され、保存済みキーは使われないこと。
    assert _authorization(requested) == f"Bearer {REPLACEMENT_KEY}", (
        f"入力キーが優先されていません: {requested.calls!r}"
    )
    assert REPLACEMENT_KEY not in r.text
    assert SECRET_KEY not in r.text


def test_models_fetch_without_connection_id_sends_no_auth_when_key_blank(
    ai_client, db, monkeypatch
):
    # 接続は存在しても、接続IDがなければ保存済みキーは引かれないこと。
    created = _create_connection(ai_client)
    assert created.status_code == 201, created.text

    requested = install_fake_models(monkeypatch, mode="ok")
    r = ai_client.post(MODELS_URL, json={"endpoint": ENDPOINT})
    assert r.status_code == 200, r.text
    assert _models_from_response(r) == ["model-a", "model-b"]
    assert _authorization(requested) is None, (
        f"接続IDなしで Authorization が送られています: {requested.calls!r}"
    )


def test_models_fetch_without_connection_id_uses_input_key_only(
    ai_client, db, monkeypatch
):
    requested = install_fake_models(monkeypatch, mode="ok")
    r = ai_client.post(
        MODELS_URL, json={"endpoint": ENDPOINT, "api_key": SECRET_KEY}
    )
    assert r.status_code == 200, r.text
    assert _authorization(requested) == f"Bearer {SECRET_KEY}"


def test_models_fetch_with_unknown_connection_id_behaves_as_no_key(
    ai_client, db, monkeypatch
):
    requested = install_fake_models(monkeypatch, mode="ok")
    r = ai_client.post(
        MODELS_URL,
        json={"endpoint": ENDPOINT, "connection_id": 999999},
    )
    # 存在しない接続IDでもエラーにならず、キーなしとして振る舞うこと。
    assert r.status_code == 200, r.text
    assert _models_from_response(r) == ["model-a", "model-b"]
    assert _authorization(requested) is None, (
        f"存在しない接続IDで Authorization が送られています: "
        f"{requested.calls!r}"
    )


def test_models_fetch_stored_key_never_appears_in_response(
    ai_client, db, monkeypatch
):
    created = _create_connection(ai_client)
    assert created.status_code == 201, created.text

    install_fake_models(monkeypatch, mode="ok")
    r = ai_client.post(
        MODELS_URL,
        json={"endpoint": ENDPOINT,
              "connection_id": created.json()["id"]},
    )
    assert r.status_code == 200, r.text
    assert SECRET_KEY not in r.text
    for name, value in r.headers.items():
        assert SECRET_KEY not in str(value), (
            f"応答ヘッダ {name} に保存済みキーが含まれています"
        )
