"""AIモデル接続ごとのタイムアウト設定（timeout_seconds）。

仕様:
1. モデル接続（ai_connections テーブル）にタイムアウト（秒）を保持する
   列 ``timeout_seconds`` が Alembic マイグレーションで追加される。
   既定値 600 で、既存の接続にも 600 が入る。
2. 接続の作成（POST /api/v1/ai-connections）・更新
   （PUT /api/v1/ai-connections/{id}）で ``timeout_seconds`` を
   受け付ける。省略時は既定値 600。値は 10〜3600 の整数で、範囲外
   （9以下、3601以上、小数、非数値）は 422 で理由（detail）付きで
   拒否され、保存されない。
3. 接続の一覧・取得の応答（connection_out）に ``timeout_seconds`` が
   含まれる。APIキーの値が応答に含まれないことは従来どおり。
4. AI相談の実行（web/app/core/ai_consultation.py の
   _call_chat_completions）で使う httpx のタイムアウトは、接続
   レコードの timeout_seconds の値になる。接続に値が無い場合
   （NULL等）のフォールバックは既定 600。モデル一覧取得の
   タイムアウト（10秒）は変わらない。

実時刻・実ネットワークに依存しないこと（httpx はフェイク／モックで
差し替える既存のやり方に従う）。

Red の確認（想定）: 現行コードには timeout_seconds 列も入力項目も
応答項目も無く、_call_chat_completions は固定値 120 秒を使うため、
マイグレーション系は列不在、API 系は timeout_seconds 不在／422 に
ならないこと、実行系は捕捉したタイムアウト値の不一致で失敗する
想定。モデル一覧取得の 10 秒は現行どおりのため、その回帰防止
テストだけは実装前から合格する想定。
"""

import json
import os
import re
import subprocess
import sys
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
WEB_DIR = REPO_ROOT / "web"
MIGRATIONS_DIR = WEB_DIR / "migrations"

CONN_URL = "/api/v1/ai-connections"
MODELS_URL = "/api/v1/ai-connections/models"

ENDPOINT = "https://ai.example.test/v1"
SECRET_KEY = "test-only-fake-key-1111"

DEFAULT_TIMEOUT = 600
MIN_TIMEOUT = 10
MAX_TIMEOUT = 3600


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
    body = response.json()
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for key in ("items", "connections", "results", "data"):
            if isinstance(body.get(key), list):
                return body[key]
    raise AssertionError(f"一覧応答からリストが読み取れません: {body!r}")


def _timeout_of(item):
    """応答 dict から timeout_seconds を読む（不在なら None）。"""
    if isinstance(item, dict):
        return item.get("timeout_seconds")
    return None


def _create_connection(client, **overrides):
    payload = {
        "name": "テスト接続",
        "endpoint": ENDPOINT,
        "api_key": SECRET_KEY,
        "model": "model-a",
    }
    payload.update(overrides)
    return client.post(CONN_URL, json=payload)


def _stored_timeout(db, name="テスト接続"):
    try:
        row = db.execute(
            "SELECT timeout_seconds FROM ai_connections WHERE name = %s",
            (name,),
        ).fetchone()
    except Exception:
        db.rollback()
        raise AssertionError("ai_connections.timeout_seconds 列がありません")
    assert row is not None, "接続が DB に保存されていません"
    return row["timeout_seconds"]


def _assert_timeout_rejected(response):
    assert response.status_code == 422, response.text
    detail = _detail_text(response)
    assert detail and detail != "None", "拒否理由（detail）がありません"
    assert re.search(r"timeout|タイムアウト", detail, re.I), (
        f"拒否理由が timeout_seconds に関することを示していません: {detail}"
    )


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
    scratch = f"{base}_ai_timeout_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(_conninfo(scratch))
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def _run_alembic(dbname, target):
    """指定リビジョンまで alembic upgrade する（conftest の head 版の
    対象指定版）。"""
    env = dict(os.environ, DATABASE_URL=scratch_db_url(dbname))
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(WEB_DIR / "alembic.ini"),
         "upgrade", target],
        cwd=WEB_DIR, env=env, capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, (
        f"alembic upgrade {target} が失敗しました:\n"
        f"{result.stdout}\n{result.stderr}"
    )
    return result


def _scratch_columns(conn, table):
    return {
        row[0]
        for row in conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        ).fetchall()
    }


def test_new_migration_file_exists_beyond_0008():
    files = sorted((MIGRATIONS_DIR / "versions").glob("*.py"))
    stems = [f.stem for f in files if not f.stem.startswith("__")]
    assert any(s[:4] > "0008" for s in stems if s[:4].isdigit()), (
        "0008 以降の新規マイグレーションが web/migrations/versions に"
        f"ありません: {stems}"
    )


def test_migration_adds_timeout_seconds_column_with_default_600(scratch_db):
    run_alembic_upgrade(scratch_db_url(scratch_db.info.dbname))
    cols = _scratch_columns(scratch_db, "ai_connections")
    assert "timeout_seconds" in cols, (
        f"ai_connections.timeout_seconds がありません: {sorted(cols)}"
    )
    row = scratch_db.execute(
        "SELECT data_type, column_default FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = 'ai_connections'"
        " AND column_name = 'timeout_seconds'"
    ).fetchone()
    assert row is not None
    assert row[0] == "integer", f"timeout_seconds の型が integer ではありません: {row[0]}"
    assert row[1] is not None and "600" in str(row[1]), (
        f"timeout_seconds の既定値が 600 ではありません: {row[1]!r}"
    )
    # 列を指定せずに挿入した行にも既定値 600 が入ること。
    scratch_db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model)"
        " VALUES ('既定値接続', %s, NULL, 'model-a')",
        (ENDPOINT,),
    )
    scratch_db.commit()
    stored = scratch_db.execute(
        "SELECT timeout_seconds FROM ai_connections WHERE name = '既定値接続'"
    ).fetchone()[0]
    assert stored == DEFAULT_TIMEOUT


def test_migration_backfills_existing_connections_with_600(scratch_db):
    # timeout 列が無い 0008 の状態で既存の接続を1件作り、head へ
    # 上げたときにその行にも 600 が入ること（既存接続のバックフィル）。
    _run_alembic(scratch_db.info.dbname, "0008_ai_consultations")
    cols_before = _scratch_columns(scratch_db, "ai_connections")
    assert "timeout_seconds" not in cols_before
    scratch_db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model)"
        " VALUES ('既存接続', %s, NULL, 'model-a')",
        (ENDPOINT,),
    )
    scratch_db.commit()

    run_alembic_upgrade(scratch_db_url(scratch_db.info.dbname))

    cols = _scratch_columns(scratch_db, "ai_connections")
    assert "timeout_seconds" in cols, (
        f"ai_connections.timeout_seconds がありません: {sorted(cols)}"
    )
    stored = scratch_db.execute(
        "SELECT timeout_seconds FROM ai_connections WHERE name = '既存接続'"
    ).fetchone()[0]
    assert stored == DEFAULT_TIMEOUT, (
        f"既存の接続に既定値 600 が入りませんでした: {stored!r}"
    )


# ------------------------------------------------------- create (POST)


def test_create_without_timeout_defaults_to_600(ai_client, db):
    r = _create_connection(ai_client)
    assert r.status_code == 201, r.text
    assert _timeout_of(r.json()) == DEFAULT_TIMEOUT, r.json()
    assert _stored_timeout(db) == DEFAULT_TIMEOUT


@pytest.mark.parametrize("value", [MIN_TIMEOUT, 123, DEFAULT_TIMEOUT, MAX_TIMEOUT])
def test_create_with_valid_timeout_is_stored_and_returned(ai_client, db, value):
    r = _create_connection(ai_client, timeout_seconds=value)
    assert r.status_code == 201, r.text
    assert _timeout_of(r.json()) == value, r.json()
    assert _stored_timeout(db) == value


@pytest.mark.parametrize(
    "value",
    [9, 0, -1, 3601, 9999, 10.5, 600.5, "abc", "10sec"],
)
def test_create_with_invalid_timeout_is_422_and_not_saved(ai_client, db, value):
    r = _create_connection(ai_client, timeout_seconds=value)
    _assert_timeout_rejected(r)
    assert _items(ai_client.get(CONN_URL)) == []
    count = db.execute("SELECT count(*) AS n FROM ai_connections").fetchone()["n"]
    assert count == 0


# ------------------------------------------------------- update (PUT)


def test_update_with_valid_timeout_changes_value(ai_client, db):
    created = _create_connection(ai_client, timeout_seconds=120).json()
    assert _timeout_of(created) == 120, created
    r = ai_client.put(
        f"{CONN_URL}/{created['id']}",
        json={
            "name": "テスト接続",
            "endpoint": ENDPOINT,
            "api_key": SECRET_KEY,
            "model": "model-a",
            "timeout_seconds": 45,
        },
    )
    assert r.status_code == 200, r.text
    assert _timeout_of(r.json()) == 45, r.json()
    assert _stored_timeout(db) == 45
    current = ai_client.get(f"{CONN_URL}/{created['id']}").json()
    assert _timeout_of(current) == 45


@pytest.mark.parametrize("value", [MIN_TIMEOUT, MAX_TIMEOUT])
def test_update_with_boundary_timeout_is_accepted(ai_client, db, value):
    created = _create_connection(ai_client).json()
    r = ai_client.put(
        f"{CONN_URL}/{created['id']}",
        json={
            "name": "テスト接続",
            "endpoint": ENDPOINT,
            "model": "model-a",
            "timeout_seconds": value,
        },
    )
    assert r.status_code == 200, r.text
    assert _timeout_of(r.json()) == value
    assert _stored_timeout(db) == value


def test_update_without_timeout_defaults_to_600(ai_client, db):
    created = _create_connection(ai_client, timeout_seconds=120).json()
    assert _timeout_of(created) == 120, created
    r = ai_client.put(
        f"{CONN_URL}/{created['id']}",
        json={
            "name": "テスト接続",
            "endpoint": ENDPOINT,
            "model": "model-a",
        },
    )
    assert r.status_code == 200, r.text
    assert _timeout_of(r.json()) == DEFAULT_TIMEOUT, r.json()
    assert _stored_timeout(db) == DEFAULT_TIMEOUT


@pytest.mark.parametrize("value", [9, 0, 3601, 10.5, "abc"])
def test_update_with_invalid_timeout_is_422_and_unchanged(ai_client, db, value):
    created = _create_connection(ai_client, timeout_seconds=120).json()
    assert _timeout_of(created) == 120, created
    r = ai_client.put(
        f"{CONN_URL}/{created['id']}",
        json={
            "name": "テスト接続",
            "endpoint": ENDPOINT,
            "model": "model-a",
            "timeout_seconds": value,
        },
    )
    _assert_timeout_rejected(r)
    current = ai_client.get(f"{CONN_URL}/{created['id']}").json()
    assert _timeout_of(current) == 120, current
    assert _stored_timeout(db) == 120


# ------------------------------------------------- list / get responses


def test_timeout_seconds_included_in_list_and_get_responses(ai_client, db):
    created = _create_connection(ai_client, timeout_seconds=300).json()
    assert _timeout_of(created) == 300, created

    items = _items(ai_client.get(CONN_URL))
    assert len(items) == 1
    assert _timeout_of(items[0]) == 300, items[0]

    fetched = ai_client.get(f"{CONN_URL}/{created['id']}").json()
    assert _timeout_of(fetched) == 300, fetched


def test_api_key_value_never_appears_with_timeout_in_responses(ai_client, db):
    created = _create_connection(ai_client, timeout_seconds=300)
    assert created.status_code == 201, created.text
    assert SECRET_KEY not in created.text
    conn_id = created.json()["id"]
    for response in (
        ai_client.get(CONN_URL),
        ai_client.get(f"{CONN_URL}/{conn_id}"),
    ):
        assert SECRET_KEY not in response.text
        assert "timeout_seconds" in response.text


# ------------------------------------------- _call_chat_completions 実行系


class _ChatResp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}
        self._payload = payload or {
            "choices": [{"message": {"role": "assistant",
                                      "content": "ok-answer"}}],
        }

    # ストリーミング化（#470）: JSON を返す接続先の形。
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b""

    def close(self):
        pass

    def json(self):
        return self._payload


def _timeout_number(raw):
    """httpx へ渡された timeout 引数を数値（秒）に正規化する。"""
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    if isinstance(raw, httpx.Timeout):
        # httpx.Timeout(45) は全要素が 45 になる。代表として read を見る。
        for value in (raw.read, raw.connect, raw.write, raw.pool):
            if value is not None:
                return float(value)
        return None
    if isinstance(raw, dict):
        for key in ("read", "timeout", "connect", "write", "pool"):
            if raw.get(key) is not None:
                return float(raw[key])
    return None


def _install_capturing_chat_client(monkeypatch):
    """httpx.Client を、渡された timeout を記録するフェイクに差し替える。"""
    captured = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            if "timeout" in kwargs:
                captured["client_timeout"] = kwargs["timeout"]
            elif args:
                captured["client_timeout"] = args[0]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, json=None, headers=None, **kwargs):
            captured["url"] = url
            if "timeout" in kwargs:
                captured["post_timeout"] = kwargs["timeout"]
            return _ChatResp()

        def stream(self, method, url, json=None, headers=None, **k):
            # ストリーミング化（#470）: JSON 応答の接続先として返す
            return self.post(url, json=json, headers=headers)

        def close(self):
            pass

    monkeypatch.setattr(httpx, "Client", FakeClient)
    return captured


def _effective_timeout(captured):
    raw = captured.get("post_timeout", captured.get("client_timeout"))
    return _timeout_number(raw)


def _call_with_connection(monkeypatch, connection):
    from app.core import ai_consultation as ac

    captured = _install_capturing_chat_client(monkeypatch)
    answer = ac._call_chat_completions(connection, [])
    assert answer == "ok-answer"
    return captured


_BASE_CONN = {"endpoint": ENDPOINT, "api_key": None, "model": "m1"}


@pytest.mark.parametrize("value", [MIN_TIMEOUT, 45, 123, MAX_TIMEOUT])
def test_call_uses_connection_timeout_seconds(monkeypatch, value):
    conn = dict(_BASE_CONN, timeout_seconds=value)
    captured = _call_with_connection(monkeypatch, conn)
    assert _effective_timeout(captured) == float(value), captured


def test_call_without_timeout_value_falls_back_to_600(monkeypatch):
    # キー自体が無い接続レコード（dict に列が無い場合）。
    captured = _call_with_connection(monkeypatch, dict(_BASE_CONN))
    assert _effective_timeout(captured) == float(DEFAULT_TIMEOUT), captured


def test_call_with_none_timeout_falls_back_to_600(monkeypatch):
    conn = dict(_BASE_CONN, timeout_seconds=None)
    captured = _call_with_connection(monkeypatch, conn)
    assert _effective_timeout(captured) == float(DEFAULT_TIMEOUT), captured


# --------------------------------------- モデル一覧取得のタイムアウト不変


def test_models_fetch_timeout_stays_10_seconds(ai_client, db, monkeypatch):
    """モデル一覧取得（POST /api/v1/ai-connections/models）の httpx
    タイムアウトは、接続ごとの設定とは無関係に従来どおり 10 秒。"""
    captured = {}
    payload = {"data": [{"id": "model-a"}, {"id": "model-b"}]}

    class _ModelsResp:
        status_code = 200
        text = json.dumps(payload)

        def json(self):
            return payload

        def raise_for_status(self):
            return None

    real_client = httpx.Client

    class FakeSyncClient:
        def __init__(self, *args, **kwargs):
            self._real = None
            if args or "transport" in kwargs:
                # TestClient 等が transport 指定で作る場合は実物へ委譲。
                self._real = real_client(*args, **kwargs)
            elif "timeout" in kwargs:
                captured["timeout"] = kwargs["timeout"]
            elif args:
                captured["timeout"] = args[0]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, **kwargs):
            if self._real is not None:
                return self._real.get(url, **kwargs)
            if "timeout" in kwargs:
                captured["timeout"] = kwargs["timeout"]
            return _ModelsResp()

        def post(self, url, **kwargs):
            if self._real is not None:
                return self._real.post(url, **kwargs)
            return _ModelsResp()

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            if "timeout" in kwargs:
                captured["timeout"] = kwargs["timeout"]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, **kwargs):
            return _ModelsResp()

        async def post(self, url, **kwargs):
            return _ModelsResp()

    monkeypatch.setattr(httpx, "Client", FakeSyncClient)
    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    r = ai_client.post(
        MODELS_URL, json={"endpoint": ENDPOINT, "api_key": SECRET_KEY}
    )
    assert r.status_code == 200, r.text
    assert _timeout_number(captured.get("timeout")) == 10.0, captured
