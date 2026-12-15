"""Issue #472: AI相談のフェーズ分離（収集・計算・執筆）を外す。

仕様の正典は Issue #472 のコメント「フェーズ分離機能を抜く
（2026-12-15、会話で決定）」。フェーズ分離ONは執筆で
タイムアウトを繰り返し、OFFは完走したため、機能自体を外す。
本テストで固定する契約:

1. 接続ごとのトグルが無い。作成・更新・取得APIの応答に
   ``phase_separation_enabled`` が含まれず、設定画面の接続
   ダイアログにもトグル（ラベル・入力欄・説明文）が出ない。
   旧クライアントが値を送っても実行は変わらない。
2. 相談の実行は常に従来の単一フロー（通常→最終→再送）。
   「Webの情報を参照する」OFFでも段階は分かれず、ツールなしの
   生成1回で終わる。段階遷移イベント ``ai_consultation.phase``
   は記録されない。
3. 相談ページの「相談の詳細」に計画・収集結果・計算の一覧の
   折りたたみが無く、スキル本文・文脈の折りたたみは残る。
   実行中の状態文言は常に「回答作成中」で、段階表示
   （収集中／計算中／執筆中）は出ない。
4. 列の扱い: 本番では接続・相談ともフェーズ分離の値を持つ行が
   無いことを確認済みのため、接続側の
   ``phase_separation_enabled`` と相談側の
   ``phase_separation_enabled``／``current_phase``／
   ``plan_text``／``collection_text``／``calculation_text`` は
   マイグレーションで削除する。既存行そのもの（接続・相談の
   他の列）は残り、downgrade では列だけが空で戻る。
5. フェーズ分離のためだけの実行コード（段階制御モジュール・
   段階ごとの指示の組み立て・段階表示の対応表・進捗の保存）が
   残っていない。
6. 正典文書（DESIGN.md の用語、設定画面・相談画面の画面仕様）に
   フェーズ分離の記述が残っていない。ADR 012・014 は決定内容を
   書き換えず Superseded とし、廃止の経緯は新しいADRで記録する。
   ADR 013 の決定2（フェーズごとの役割）も同じく置き換えの
   対象として新しいADRで触れる。

残すもの（取り違え防止）: 文脈の数値・指標を使う指示、
calculate（通常・最終フェーズ）、生成トレース（一時デバッグ）。

Red / Green の区別（実装前の現行コードに対する結果）:
- Red: 上記1・2・3の段階表示・4・5・6。
- Green（回帰防止）: 相談ページに成果物の折りたたみが無いこと
  （控えが無い相談では現行でも出ない）と、残すものの確認。
"""

import importlib.util
import inspect
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from conftest import (
    DB_AVAILABLE,
    TEST_DB_URL,
    WEB_DIR,
    run_alembic_upgrade,
    scratch_db_url,
    seed_settings,
    seed_stock_holding,
)

CONN_URL = "/api/v1/ai-connections"
SKILL_URL = "/api/v1/ai-skills"
CONSULT_URL = "/api/v1/ai-consultations"
ENDPOINT = "https://ai.example.test/v1"
MODEL = "fake-model-1"
CODE = "9999"
ANSWER_TEXT = "## 結論\n\n回答マーカー 保有継続が妥当です。\n"
SKILL_MD = (
    "---\nname: single-skill\ndescription: テスト用スキル\n---\n\n"
    "# 分析手順\n\nスキル本文マーカーに従って分析してください。\n"
)
REPO_ROOT = Path(__file__).resolve().parent.parent

CONNECTION_PHASE_COLUMNS = {"phase_separation_enabled"}
CONSULTATION_PHASE_COLUMNS = {
    "phase_separation_enabled", "current_phase", "plan_text",
    "collection_text", "calculation_text",
}


# ------------------------------------------------------------ fake AI


class _FakeResponse:
    def __init__(self, payload):
        self.status_code = 200
        self.headers = {"content-type": "application/json"}
        self._payload = payload
        self.text = json.dumps(payload)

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


@pytest.fixture()
def scripted_ai(monkeypatch):
    """常に最終回答を返すフェイクAPI。リクエストを記録する。"""
    requests = []

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, json=None, headers=None, **k):
            requests.append(json)
            return _FakeResponse(
                {"choices": [{"message": {
                    "role": "assistant", "content": ANSWER_TEXT}}]})

        def stream(self, method, url, json=None, headers=None, **k):
            return self.post(url, json=json, headers=headers)

        def close(self):
            pass

        def get(self, url, headers=None, **k):
            return _FakeResponse({"data": [{"id": MODEL}]})

    monkeypatch.setattr(httpx, "Client", FakeClient)
    return requests


def _create_connection(client, **overrides):
    payload = {"name": "テスト接続", "endpoint": ENDPOINT,
               "model": MODEL}
    payload.update(overrides)
    r = client.post(CONN_URL, json=payload)
    assert r.status_code in (200, 201), r.text
    return r.json()


def _wait_terminal(client, cid, tries=100):
    for _ in range(tries):
        r = client.get(f"{CONSULT_URL}/{cid}")
        assert r.status_code == 200, r.text
        if r.json()["status"] in ("succeeded", "failed"):
            return r.json()
        time.sleep(0.05)
    raise AssertionError("相談が終端状態になりません")


def _run_consultation(client, conn):
    r = client.post(SKILL_URL, json={"markdown": SKILL_MD})
    assert r.status_code in (200, 201), r.text
    skill = r.json()
    r = client.post(CONSULT_URL, json={
        "code": CODE, "skill_id": skill["id"],
        "connection_id": conn["id"], "request": ""})
    assert r.status_code in (200, 201), r.text
    return _wait_terminal(client, r.json()["id"])


# ------------------------------------------------------------ toggle


def test_connection_api_has_no_phase_separation_field(client, db):
    conn = _create_connection(
        client, tools_enabled=True, phase_separation_enabled=True)
    assert "phase_separation_enabled" not in conn
    got = client.get(f"{CONN_URL}/{conn['id']}")
    assert got.status_code == 200, got.text
    assert "phase_separation_enabled" not in got.json()
    listed = client.get(CONN_URL)
    assert listed.status_code == 200, listed.text
    assert all("phase_separation_enabled" not in row
               for row in listed.json())
    r = client.put(f"{CONN_URL}/{conn['id']}", json={
        "name": "テスト接続", "endpoint": ENDPOINT, "model": MODEL,
        "phase_separation_enabled": True})
    assert r.status_code == 200, r.text
    assert "phase_separation_enabled" not in r.json()


def test_settings_dialog_has_no_phase_separation_toggle(client, db):
    seed_settings(db)
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200, r.text
    assert 'name="phase_separation_enabled"' not in r.text
    assert "data-ai-conn-phase-separation" not in r.text
    assert "収集・計算の段階を分ける" not in r.text
    assert "収集・計算・執筆の段階に分けて実行" not in r.text


# ------------------------------------------------------------ execution


def test_consultation_runs_single_flow_even_if_legacy_toggle_sent(
        client, db, scripted_ai):
    seed_stock_holding(db, code=CODE)
    seed_settings(db)
    conn = _create_connection(
        client, tools_enabled=True, phase_separation_enabled=True)
    done = _run_consultation(client, conn)
    assert done["status"] == "succeeded", done
    assert "回答マーカー" in done["answer"]
    # 収集・計算・執筆に分かれず、生成は1回だけ
    assert len(scripted_ai) == 1, len(scripted_ai)
    for key in CONSULTATION_PHASE_COLUMNS:
        assert key not in done, key
    rows = db.execute("SELECT * FROM app_logs").fetchall()
    dump = json.dumps(
        [{"body": r["body"], "attributes": r["attributes"]}
         for r in rows], ensure_ascii=False, default=str)
    assert "ai_consultation.phase" not in dump
    assert "phase_separation_enabled" not in dump


def test_consultation_without_web_tools_is_single_generation(
        client, db, scripted_ai):
    seed_stock_holding(db, code=CODE)
    seed_settings(db)
    conn = _create_connection(
        client, tools_enabled=False, phase_separation_enabled=True)
    done = _run_consultation(client, conn)
    assert done["status"] == "succeeded", done
    assert len(scripted_ai) == 1, len(scripted_ai)
    assert not scripted_ai[0].get("tools")


# ------------------------------------------------------------ display


def test_consultation_page_has_no_phase_artifact_folds(client, db):
    seed_stock_holding(db, code=CODE)
    row = db.execute(
        "INSERT INTO ai_consultations"
        "(code, skill_name, skill_markdown, connection_name, model,"
        " context, request, answer, elapsed_seconds, status)"
        " VALUES (%s, 'single-skill', %s, '接続', %s, '文脈', '', %s,"
        " 1.5, 'succeeded') RETURNING id",
        (CODE, SKILL_MD, MODEL, ANSWER_TEXT),
    ).fetchone()
    db.commit()
    page = client.get(f"/consultations/{row['id']}")
    assert page.status_code == 200, page.text
    assert "<summary>計画</summary>" not in page.text
    assert "<summary>収集結果</summary>" not in page.text
    assert "<summary>計算の一覧</summary>" not in page.text
    assert "<summary>スキル本文</summary>" in page.text
    assert "<summary>文脈</summary>" in page.text


def test_running_label_is_always_answering():
    from app.core.ai_consultation_display import _display_row

    row = {
        "created_at": datetime.now(timezone.utc),
        "status": "running",
        "elapsed_seconds": None,
        "tool_calls_count": 0,
        # 旧レコード相当の値が残っていても段階表示にしない
        "phase_separation_enabled": True,
        "current_phase": "calculating",
    }
    assert _display_row(row)["status_label"] == "回答作成中"


def test_out_dicts_have_no_phase_fields():
    from app.core.ai_consultation_display import consultation_out
    from app.core.ai_settings import connection_out

    conn = connection_out({
        "id": 1, "name": "接続", "endpoint": ENDPOINT, "model": MODEL,
        "api_key": None, "timeout_seconds": 600,
        "tools_enabled": True, "phase_separation_enabled": True,
        "max_tool_rounds": None,
    })
    assert "phase_separation_enabled" not in conn

    consultation = consultation_out({
        "id": 1, "created_at": None, "code": CODE, "skill_id": 1,
        "skill_name": "single-skill", "skill_markdown": SKILL_MD,
        "connection_id": 1, "connection_name": "接続", "model": MODEL,
        "context": "文脈", "request": "", "answer": ANSWER_TEXT,
        "elapsed_seconds": 1.5, "status": "succeeded",
        "tool_calls_count": 0, "error": None,
        "phase_separation_enabled": True,
        "current_phase": "writing", "plan_text": "計画",
        "collection_text": "収集", "calculation_text": "計算",
    })
    for key in CONSULTATION_PHASE_COLUMNS:
        assert key not in consultation, key


# ------------------------------------------------------------ schema


def _columns(conn, table):
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    ).fetchall()
    return {r["column_name"] for r in rows}


def test_phase_columns_are_dropped_from_schema(client, db):
    assert not (CONNECTION_PHASE_COLUMNS
                & _columns(db, "ai_connections"))
    assert not (CONSULTATION_PHASE_COLUMNS
                & _columns(db, "ai_consultations"))


def _conninfo(dbname):
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = dbname
    return make_conninfo(**parts)


@pytest.fixture()
def scratch_db():
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_rmphase_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(_conninfo(scratch), row_factory=dict_row)
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def _run_alembic(dbname, *args):
    env = dict(os.environ, DATABASE_URL=scratch_db_url(dbname))
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c",
         str(WEB_DIR / "alembic.ini"), *args],
        cwd=WEB_DIR, env=env, capture_output=True, text=True,
        timeout=180,
    )
    assert result.returncode == 0, (
        f"alembic {' '.join(args)} が失敗しました:\n"
        f"{result.stdout}\n{result.stderr}"
    )
    return result


def test_migration_drops_phase_columns_and_keeps_rows(scratch_db):
    _run_alembic(scratch_db.info.dbname, "upgrade",
                 "0017_ai_collection_text")
    scratch_db.execute(
        "INSERT INTO ai_connections"
        "(name, endpoint, model, phase_separation_enabled)"
        " VALUES ('既存接続', %s, %s, true)", (ENDPOINT, MODEL))
    scratch_db.execute(
        "INSERT INTO ai_consultations"
        "(code, skill_name, skill_markdown, connection_name, model,"
        " context, request, answer, status,"
        " phase_separation_enabled, current_phase, plan_text,"
        " collection_text, calculation_text)"
        " VALUES (%s, 'single-skill', %s, '既存接続', %s, '文脈', '',"
        " %s, 'succeeded', true, 'writing', '計画', '収集', '計算')",
        (CODE, SKILL_MD, MODEL, ANSWER_TEXT))
    scratch_db.commit()

    run_alembic_upgrade(scratch_db_url(scratch_db.info.dbname))

    assert not (CONNECTION_PHASE_COLUMNS
                & _columns(scratch_db, "ai_connections"))
    assert not (CONSULTATION_PHASE_COLUMNS
                & _columns(scratch_db, "ai_consultations"))
    conn = scratch_db.execute(
        "SELECT name, model FROM ai_connections").fetchone()
    assert conn["name"] == "既存接続" and conn["model"] == MODEL
    consultation = scratch_db.execute(
        "SELECT answer, status FROM ai_consultations").fetchone()
    assert consultation["answer"] == ANSWER_TEXT
    assert consultation["status"] == "succeeded"

    # downgrade では列だけが空で戻る（値は復元しない）。
    # 直前の SELECT のトランザクションが共有ロックを保持した
    # ままだと ALTER TABLE が待たされるため、先に確定する。
    scratch_db.commit()
    _run_alembic(scratch_db.info.dbname, "downgrade",
                 "0017_ai_collection_text")
    assert CONNECTION_PHASE_COLUMNS <= _columns(
        scratch_db, "ai_connections")
    assert CONSULTATION_PHASE_COLUMNS <= _columns(
        scratch_db, "ai_consultations")


# ------------------------------------------------------------ code/docs


def test_phased_execution_code_is_removed():
    assert importlib.util.find_spec(
        "app.core.ai_consultation_phased") is None

    import app.core.ai_consultation as consultation
    import app.core.ai_consultation_display as display
    import app.core.ai_prompt as prompt

    assert not hasattr(prompt, "build_phase_messages")
    assert not hasattr(prompt, "COMMON_SYSTEM")
    assert not hasattr(display, "PHASE_LABELS")
    assert not hasattr(consultation, "_run_phased_impl")
    assert not hasattr(consultation, "_progress_writer")
    params = inspect.signature(
        consultation._run_with_tools).parameters
    assert not ({"phased", "on_phase", "on_collected",
                 "on_calculations", "inputs"} & set(params))


def test_canonical_docs_have_no_phase_separation():
    design = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")
    assert "収集・計算の段階を分ける" not in design
    assert "phase_separation_enabled" not in design

    settings = (REPO_ROOT / "docs" / "screens" / "settings.md").read_text(
        encoding="utf-8")
    assert "収集・計算の段階を分ける" not in settings
    assert "phase_separation_enabled" not in settings

    consultation = (
        REPO_ROOT / "docs" / "screens" / "ai-consultation.md"
    ).read_text(encoding="utf-8")
    for stale in ("フェーズ分離", "収集・計算の段階を分ける",
                  "phase_separation_enabled", "ai_consultation.phase",
                  "相談の詳細（計画）", "相談の詳細（収集結果）",
                  "相談の詳細（計算の一覧）",
                  "収集中", "計算中", "執筆中"):
        assert stale not in consultation, stale


def test_adr_records_phase_separation_abolition():
    adr_dir = REPO_ROOT / "docs" / "adr"
    readme = (adr_dir / "README.md").read_text(encoding="utf-8")
    for number, filename in (
            ("012", "012-ai-phased-consultation.md"),
            ("014", "014-ai-phased-consultation-without-planning.md")):
        text = (adr_dir / filename).read_text(encoding="utf-8")
        assert "status: Superseded" in text, filename
        row = next(line for line in readme.splitlines()
                   if line.startswith(f"| {number} |"))
        assert "Superseded" in row, row

    successors = [
        path for path in sorted(adr_dir.glob("[0-9][0-9][0-9]-*.md"))
        if path.name[:3] > "014"
    ]
    assert successors, "廃止を記録する新しいADRがありません"
    combined = "\n".join(
        path.read_text(encoding="utf-8") for path in successors)
    assert "段階分離" in combined or "フェーズ分離" in combined
    assert "廃止" in combined or "置き換え" in combined
    for number in ("012", "013", "014"):
        assert number in combined, number
    assert any(
        f"| {path.name[:3]} |" in readme for path in successors)


# ------------------------------------------------------------ kept


def test_kept_features_still_present():
    from app.core.ai_prompt import TOOL_CARD_GUIDANCE, build_messages
    from app.core.ai_tool_definitions import (
        CALCULATE_TOOL_DEFINITIONS,
        TOOL_DEFINITIONS,
    )

    messages = build_messages(SKILL_MD, "文脈マーカー", "要望マーカー")
    assert "文脈にある数値はそれを使い" in messages[0]["content"]
    assert "calculate" in TOOL_CARD_GUIDANCE
    tool_names = {(t.get("function") or {}).get("name")
                  for t in TOOL_DEFINITIONS}
    assert "calculate" in tool_names
    calculate_names = {(t.get("function") or {}).get("name")
                       for t in CALCULATE_TOOL_DEFINITIONS}
    assert calculate_names == {"calculate"}
    # 生成トレース（一時デバッグ）は残す
    assert importlib.util.find_spec(
        "app.core.ai_trace_debug") is not None
