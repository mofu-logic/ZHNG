"""Issue #424: AIモデル接続ごとにベース指示の編集と往復上限の設定を
可能にする。

仕様（Issue #424）:
1. ベース指示は接続ごとに編集可能。編集対象はベース指示のみで、
   ツール案内（TOOL_CARD_GUIDANCE）は固定でその後ろに付く
   （ツール有効時）。空欄（未設定・null・空文字・空白のみ）なら
   既定文（BASE_INSTRUCTION）を使う。再編集時は既定文を初期値
   としてテキストエリア（4〜5行程度）に入れる。
2. 往復上限（通常フェーズのツール往復上限）は接続ごとの設定。
   既定10、入力範囲1〜50、空欄なら既定10。最終フェーズ
   （calculate のみ）の上限は不変（現行10）。
3. 相談レコードに、実際に使った指示文と往復上限の控えを DB 保存
   する。空欄接続では実際に使った既定文・上限10が控えになる。
   ユーザー表示はしない（相談ページに出さない）。接続の設定を
   後から変えても過去の相談の控えは変わらず、失敗した相談にも
   控えが残る。
4. 設定変更は既存の接続更新ログ（ai_connection.updated）に
   変更前後の値を含める（指示文は長さ等の要約でもよい）。
5. 空欄接続では現行挙動と同一（既定文・上限10）。

本テストで固定する契約（項目名）:
- 接続 API の項目名は ``base_instruction`` / ``max_tool_rounds``
  とする（既存の生成パラメータ #416 と同じく、API・DB列・画面の
  入力欄 name で同名を使う）。接続応答にも同名で含める。
- 空欄時の接続応答の形は実装判断とし、指示文は null／空文字／
  既定文、往復上限は null／10 のいずれも許す（実効値は相談の
  振る舞いと控えで固定する）。
- 更新（PUT）で項目自体を省略した場合は既存値を保持し、明示的な
  null（指示文は空文字も）で空欄に戻す（#416 の生成パラメータと
  同じ流儀）。
- 相談レコードの控えの保存形（列名・JSON 等）は実装判断とし、
  既存列ではない新しい列に、使った指示文と往復上限が残っている
  ことを確認する。
- 更新ログの属性名は実装判断とし、指示文・往復上限に言及する
  属性があり、変更前後の値（指示文は本文または文字数）が
  含まれることを確認する。

対象外: ツール案内の編集、ツール選択、スキル改訂、フェーズ設計
変更、docs/screens/settings.md・ai-consultation.md の現行化。

実時刻・実ネットワークに依存しない（httpx はフェイクに差し替え、
ツール往復はローカルで完結する calculate だけで駆動する）。

Red の確認（想定）: 現行コードには両項目の列・入力・応答・画面欄
が無く、相談は常に既定文・上限10で動き、控えも更新ログの変更
前後も無いため、新規観点のテストは値の不在・422 にならないこと
等で失敗する想定。空欄接続で現行どおり動く回帰防止テスト
（既定文の完全一致・上限10、空白のみの指示文も現行は無視され
既定文になる）は実装前から合格する想定。
"""

import json
import re
import time

import httpx
import pytest

from app.core.ai_consultation import BASE_INSTRUCTION, TOOL_CARD_GUIDANCE
from conftest import seed_settings, seed_stock_holding

CONN_URL = "/api/v1/ai-connections"
CONSULT_URL = "/api/v1/ai-consultations"
SKILL_URL = "/api/v1/ai-skills"

ENDPOINT = "https://ai.example.test/v1"
SECRET_KEY = "test-only-base-instruction-key-424"
MODEL = "fake-model-1"
CODE = "9999"

# 文脈・既定文・他の数値と偶然一致しない distinctive な値を使う。
CUSTOM = "カスタム指示マーカー424：結論を最初に一文で述べること。"
CUSTOM_NEW = (
    "差し替え後の指示マーカー424：根拠を箇条書きで示し、"
    "最後にリスクを一文で添えること。")
ROUNDS = 23
ROUNDS_NEW = 34

SKILL_MD = (
    "---\n"
    "name: base-instruction-skill\n"
    "description: テスト用スキル\n"
    "---\n"
    "\n"
    "# 分析手順\n\n手順に従って分析してください。\n"
)

# Issue #424 以前の ai_consultations の列。控えはこれ以外の新しい
# 列に保存されるはず（既存の表示用列への相乗りは表示されてしまう
# ため不可）。
BASELINE_CONSULTATION_COLUMNS = {
    "id", "created_at", "code", "skill_id", "skill_name",
    "skill_markdown", "connection_id", "connection_name", "model",
    "context", "request", "answer", "elapsed_seconds", "status",
    "error", "tool_calls_count",
    "temperature", "top_p", "top_k", "repeat_penalty",
}


# ---------------------------------------------------------------- fake API

class _FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}
        self._payload = payload
        self.text = json.dumps(payload) if payload is not None else ""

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


def _answer_payload(text="回答本文"):
    return {"choices": [{"message": {
        "role": "assistant", "content": text}}]}


def _calculate_payload(call_id):
    return {"choices": [{"message": {
        "role": "assistant", "content": None,
        "tool_calls": [{
            "id": call_id, "type": "function",
            "function": {
                "name": "calculate",
                "arguments": json.dumps({"expression": "6*7"}),
            },
        }],
    }}]}


class FakeAI:
    """OpenAI互換 API のフェイク。リクエスト JSON を記録する。

    mode:
    - "ok": 常に文章回答
    - "http500": 常に 500
    - "always_calculate": tools が渡る限り calculate を返し続け、
      ツールなし生成でだけ文章回答（上限到達の駆動用）
    - "calculate_until_final": 全ツールが渡る通常フェーズでは
      calculate を返し、calculate のみの最終フェーズで文章回答
      （通常フェーズの往復回数の計測用）
    """

    def __init__(self):
        self.mode = "ok"
        self.requests = []

    def handle(self, payload):
        self.requests.append(payload)
        n = len(self.requests)
        if self.mode == "http500":
            return _FakeResponse(500, {
                "error": {"message": "fake upstream exploded 500"}})
        tools = (payload or {}).get("tools") or []
        names = {(t.get("function") or {}).get("name") for t in tools}
        if self.mode == "always_calculate" and tools:
            return _FakeResponse(200, _calculate_payload(f"call_{n}"))
        if self.mode == "calculate_until_final" and len(names) > 1:
            return _FakeResponse(200, _calculate_payload(f"call_{n}"))
        return _FakeResponse(200, _answer_payload())

    def install(self, monkeypatch):
        fake = self

        class FakeClient:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def post(self, url, json=None, headers=None, **k):
                return fake.handle(json)

            def stream(self, method, url, json=None, headers=None, **k):
                # ストリーミング化（#470）: JSON 応答の接続先として返す
                return self.post(url, json=json, headers=headers)

            def close(self):
                pass

            def get(self, url, headers=None, **k):
                return _FakeResponse(200, {"data": [{"id": MODEL}]})

        monkeypatch.setattr(httpx, "Client", FakeClient)
        return fake


@pytest.fixture()
def fake_ai(monkeypatch):
    return FakeAI().install(monkeypatch)


# ---------------------------------------------------------------- helpers

def _create_connection(client, **overrides):
    payload = {
        "name": "テスト接続",
        "endpoint": ENDPOINT,
        "api_key": SECRET_KEY,
        "model": MODEL,
    }
    payload.update(overrides)
    return client.post(CONN_URL, json=payload)


def _create_ok(client, **overrides):
    r = _create_connection(client, **overrides)
    assert r.status_code in (200, 201), r.text
    return r.json()


def _update_connection(client, conn_id, **overrides):
    payload = {
        "name": "テスト接続",
        "endpoint": ENDPOINT,
        "api_key": "",
        "model": MODEL,
    }
    payload.update(overrides)
    return client.put(f"{CONN_URL}/{conn_id}", json=payload)


def _assert_empty_instruction(item):
    assert "base_instruction" in item, (
        f"応答に base_instruction がありません: {item!r}")
    assert item["base_instruction"] in (None, "", BASE_INSTRUCTION), (
        f"空欄の base_instruction は null／空文字／既定文のはず: "
        f"{item['base_instruction']!r}")


def _assert_empty_rounds(item):
    assert "max_tool_rounds" in item, (
        f"応答に max_tool_rounds がありません: {item!r}")
    assert item["max_tool_rounds"] in (None, 10), (
        f"空欄の max_tool_rounds は null／10 のはず: "
        f"{item['max_tool_rounds']!r}")


def _numbers_in(value, out=None):
    """dict/list/数値/数値文字列/JSON文字列から数値を再帰的に集める。

    長い本文の中の数字の断片は拾わない。文字列は全体が数値か
    JSON の場合だけ解釈する（#416 の流儀）。
    """
    if out is None:
        out = []
    if isinstance(value, bool):
        return out
    if isinstance(value, (int, float)):
        out.append(float(value))
    elif isinstance(value, dict):
        for v in value.values():
            _numbers_in(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _numbers_in(v, out)
    elif isinstance(value, str):
        text = value.strip()
        if text[:1] in ("{", "["):
            try:
                _numbers_in(json.loads(text), out)
                return out
            except ValueError:
                pass
        try:
            out.append(float(text))
        except ValueError:
            pass
    elif value is not None:
        try:
            out.append(float(value))
        except (TypeError, ValueError):
            pass
    return out


def _has_number(numbers, want):
    return any(abs(n - want) < 1e-9 for n in numbers)


def _seed_consultation(client, db, **conn_overrides):
    seed_stock_holding(db)
    seed_settings(db)
    conn = _create_ok(client, **conn_overrides)
    r = client.post(SKILL_URL, json={"markdown": SKILL_MD})
    assert r.status_code in (200, 201), r.text
    return conn, r.json()


def _start_and_wait(client, conn, skill):
    r = client.post(CONSULT_URL, json={
        "code": CODE, "skill_id": skill["id"],
        "connection_id": conn["id"], "request": "要望テキスト",
    })
    assert r.status_code in (200, 201), r.text
    cid = r.json()["id"]
    last = None
    for _ in range(200):
        got = client.get(f"{CONSULT_URL}/{cid}")
        assert got.status_code == 200, got.text
        last = got.json()
        if last.get("status") in ("succeeded", "failed"):
            return cid, last
        time.sleep(0.05)
    raise AssertionError(f"相談が終端状態になりません: {last!r}")


def _system_of(payload):
    messages = (payload or {}).get("messages") or []
    assert messages and messages[0].get("role") == "system", payload
    return messages[0].get("content") or ""


def _tool_names(payload):
    return [(t.get("function") or {}).get("name")
            for t in (payload or {}).get("tools") or []]


def _snapshot_values(db, cid):
    """相談レコードの控え用（新規）列の値だけを返す。"""
    row = db.execute(
        "SELECT * FROM ai_consultations WHERE id = %s", (cid,),
    ).fetchone()
    assert row is not None, "相談レコードが DB にありません"
    return {k: v for k, v in dict(row).items()
            if k not in BASELINE_CONSULTATION_COLUMNS}


def _assert_snapshot(db, cid, instruction, rounds):
    values = _snapshot_values(db, cid)
    assert values, (
        "相談レコードに控え用の新しい列がありません"
        "（使った指示文と往復上限の DB 保存が未実装）")
    blob = json.dumps(values, ensure_ascii=False, default=str)
    # Issue #425 で既定文に改行が入ったため、JSON化した文字列への
    # 部分一致（改行はエスケープされる）ではなく値そのもので見る。
    assert any(instruction in str(v) for v in values.values()), (
        f"相談レコードの控えに使った指示文がありません: {blob}")
    numbers = _numbers_in(values)
    assert _has_number(numbers, rounds), (
        f"相談レコードの控えに使った往復上限 {rounds} が"
        f"ありません: {values!r}")


# ------------------------------------------------- 接続CRUDとDB列

def test_connection_columns_exist_and_nullable(db):
    rows = db.execute(
        "SELECT column_name, is_nullable FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = 'ai_connections'"
    ).fetchall()
    cols = {r["column_name"]: r["is_nullable"] for r in rows}
    for name in ("base_instruction", "max_tool_rounds"):
        assert name in cols, (
            f"ai_connections.{name} 列がありません: {sorted(cols)}")
        assert cols[name] == "YES", f"{name} 列は NULL 可（空欄）のはず"


def test_create_without_settings_is_empty(client, db):
    created = _create_ok(client)
    _assert_empty_instruction(created)
    _assert_empty_rounds(created)
    got = client.get(f"{CONN_URL}/{created['id']}")
    assert got.status_code == 200, got.text
    _assert_empty_instruction(got.json())
    _assert_empty_rounds(got.json())


def test_create_with_settings_round_trips(client, db):
    created = _create_ok(
        client, base_instruction=CUSTOM, max_tool_rounds=ROUNDS)
    assert created.get("base_instruction") == CUSTOM, created
    assert created.get("max_tool_rounds") == ROUNDS, created
    got = client.get(f"{CONN_URL}/{created['id']}")
    assert got.status_code == 200, got.text
    assert got.json().get("base_instruction") == CUSTOM, got.json()
    assert got.json().get("max_tool_rounds") == ROUNDS, got.json()
    listed = client.get(CONN_URL)
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 1
    assert listed.json()[0].get("base_instruction") == CUSTOM
    assert listed.json()[0].get("max_tool_rounds") == ROUNDS
    assert SECRET_KEY not in listed.text


def test_update_sets_and_clears_settings(client, db):
    created = _create_ok(
        client, base_instruction=CUSTOM, max_tool_rounds=ROUNDS)
    r = _update_connection(
        client, created["id"],
        base_instruction=CUSTOM_NEW, max_tool_rounds=ROUNDS_NEW)
    assert r.status_code == 200, r.text
    assert r.json().get("base_instruction") == CUSTOM_NEW, r.json()
    assert r.json().get("max_tool_rounds") == ROUNDS_NEW, r.json()
    # 明示的な null で空欄（既定）に戻る。
    r = _update_connection(
        client, created["id"],
        base_instruction=None, max_tool_rounds=None)
    assert r.status_code == 200, r.text
    _assert_empty_instruction(r.json())
    _assert_empty_rounds(r.json())
    # 指示文は空文字でも空欄に戻る。
    r = _update_connection(
        client, created["id"], base_instruction=CUSTOM)
    assert r.json().get("base_instruction") == CUSTOM, r.json()
    r = _update_connection(client, created["id"], base_instruction="")
    assert r.status_code == 200, r.text
    _assert_empty_instruction(r.json())


def test_update_omitting_settings_keeps_existing(client, db):
    created = _create_ok(
        client, base_instruction=CUSTOM, max_tool_rounds=ROUNDS)
    r = _update_connection(client, created["id"], name="改名した接続")
    assert r.status_code == 200, r.text
    assert r.json().get("base_instruction") == CUSTOM, (
        f"省略した base_instruction が消えています: {r.json()}")
    assert r.json().get("max_tool_rounds") == ROUNDS, (
        f"省略した max_tool_rounds が消えています: {r.json()}")


# ------------------------------------------------- 入力範囲の検証

@pytest.mark.parametrize("value", [1, 50])
def test_rounds_boundaries_are_accepted(client, db, value):
    created = _create_ok(client, max_tool_rounds=value)
    assert created.get("max_tool_rounds") == value, created


@pytest.mark.parametrize("value", [0, 51, -1, 1.5, "abc", 9999999999])
def test_create_rejects_out_of_range_rounds(client, db, value):
    r = _create_connection(client, max_tool_rounds=value)
    assert r.status_code == 422, (
        f"max_tool_rounds={value!r} は 422 で拒否されるはず: "
        f"{r.status_code} {r.text}")
    assert "max_tool_rounds" in r.text, (
        f"拒否理由に max_tool_rounds が示されていません: {r.text}")
    assert client.get(CONN_URL).json() == [], (
        "拒否された接続が保存されています")


@pytest.mark.parametrize("value", [0, 51])
def test_update_rejects_out_of_range_rounds_and_keeps_old(
        client, db, value):
    created = _create_ok(
        client, base_instruction=CUSTOM, max_tool_rounds=ROUNDS)
    r = _update_connection(client, created["id"], max_tool_rounds=value)
    assert r.status_code == 422, (
        f"max_tool_rounds={value!r} は 422 で拒否されるはず: "
        f"{r.status_code} {r.text}")
    got = client.get(f"{CONN_URL}/{created['id']}").json()
    assert got.get("max_tool_rounds") == ROUNDS, got
    assert got.get("base_instruction") == CUSTOM, got


@pytest.mark.parametrize("value", [{"x": 1}, ["指示"], 123])
def test_create_rejects_non_string_instruction(client, db, value):
    r = _create_connection(client, base_instruction=value)
    assert r.status_code == 422, (
        f"base_instruction={value!r} は 422 で拒否されるはず: "
        f"{r.status_code} {r.text}")
    assert client.get(CONN_URL).json() == [], (
        "拒否された接続が保存されています")


# ------------------------------------------------- ベース指示の反映

def test_custom_instruction_used_without_tools(client, db, fake_ai):
    conn, skill = _seed_consultation(client, db, base_instruction=CUSTOM)
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    assert len(fake_ai.requests) == 1
    system = _system_of(fake_ai.requests[0])
    assert system.strip() == CUSTOM, (
        f"ツール無効時の system は編集したベース指示そのもののはず: "
        f"{system!r}")
    assert BASE_INSTRUCTION not in system
    assert "read_result" not in system, (
        "ツール無効時にツール案内が付いています")


def test_custom_instruction_then_fixed_tool_guidance(
        client, db, fake_ai):
    conn, skill = _seed_consultation(
        client, db, base_instruction=CUSTOM, tools_enabled=True)
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    system = _system_of(fake_ai.requests[0])
    assert system.startswith(CUSTOM), (
        f"system は編集したベース指示で始まるはず: {system!r}")
    assert system.endswith(TOOL_CARD_GUIDANCE), (
        "ツール案内は固定文のままベース指示の後ろに付くはずです: "
        f"{system!r}")
    assert BASE_INSTRUCTION not in system, (
        "編集した接続で既定文が残っています")


def test_empty_instruction_uses_default_without_tools(
        client, db, fake_ai):
    """空欄接続は現行と同一（回帰防止、実装前から合格する想定）。"""
    conn, skill = _seed_consultation(client, db)
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    assert _system_of(fake_ai.requests[0]) == BASE_INSTRUCTION


def test_empty_instruction_uses_default_with_tools(client, db, fake_ai):
    """空欄接続は現行と同一（回帰防止、実装前から合格する想定）。"""
    conn, skill = _seed_consultation(client, db, tools_enabled=True)
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    assert _system_of(fake_ai.requests[0]) == (
        BASE_INSTRUCTION + TOOL_CARD_GUIDANCE)


def test_whitespace_instruction_is_treated_as_empty(
        client, db, fake_ai):
    conn, skill = _seed_consultation(
        client, db, base_instruction="  \n\t ")
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    assert _system_of(fake_ai.requests[0]) == BASE_INSTRUCTION, (
        "空白のみのベース指示は空欄として既定文を使うはずです")


def test_instruction_is_per_connection(client, db, fake_ai):
    seed_stock_holding(db)
    seed_settings(db)
    conn_a = _create_ok(client, name="接続A", base_instruction=CUSTOM)
    conn_b = _create_ok(
        client, name="接続B", base_instruction=CUSTOM_NEW)
    r = client.post(SKILL_URL, json={"markdown": SKILL_MD})
    assert r.status_code in (200, 201), r.text
    skill = r.json()
    _start_and_wait(client, conn_a, skill)
    _start_and_wait(client, conn_b, skill)
    assert _system_of(fake_ai.requests[0]).strip() == CUSTOM
    assert _system_of(fake_ai.requests[1]).strip() == CUSTOM_NEW


def test_updated_instruction_applies_to_next_consultation(
        client, db, fake_ai):
    conn, skill = _seed_consultation(client, db, base_instruction=CUSTOM)
    _start_and_wait(client, conn, skill)
    r = _update_connection(
        client, conn["id"], base_instruction=CUSTOM_NEW)
    assert r.status_code == 200, r.text
    _start_and_wait(client, conn, skill)
    r = _update_connection(client, conn["id"], base_instruction=None)
    assert r.status_code == 200, r.text
    _start_and_wait(client, conn, skill)
    systems = [_system_of(p) for p in fake_ai.requests]
    assert systems[0].strip() == CUSTOM, systems
    assert systems[1].strip() == CUSTOM_NEW, systems
    assert systems[2] == BASE_INSTRUCTION, (
        f"空欄に戻した後は既定文のはず: {systems[2]!r}")


# ------------------------------------------------- 往復上限の反映

def test_custom_rounds_limit_and_final_phase_unchanged(
        client, db, fake_ai):
    """上限3でも最終フェーズ（calculate のみ）は現行どおり10回。"""
    fake_ai.mode = "always_calculate"
    conn, skill = _seed_consultation(
        client, db, tools_enabled=True, max_tool_rounds=3)
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    phases = [_tool_names(p) for p in fake_ai.requests]
    normal = [p for p in phases if len(p) > 1]
    final = [p for p in phases if p == ["calculate"]]
    determined = [p for p in phases if not p]
    assert len(normal) == 3, (
        f"通常フェーズは設定した上限3回で止まるはず: {phases}")
    assert len(final) == 10, (
        f"最終フェーズの上限は不変で10回のはず: {phases}")
    assert len(determined) == 1, phases
    assert done.get("tool_calls_count") == 13, done


def test_rounds_limit_above_default_is_used(client, db, fake_ai):
    fake_ai.mode = "calculate_until_final"
    conn, skill = _seed_consultation(
        client, db, tools_enabled=True, max_tool_rounds=12)
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    phases = [_tool_names(p) for p in fake_ai.requests]
    normal = [p for p in phases if len(p) > 1]
    assert len(normal) == 12, (
        f"通常フェーズは設定した上限12回まで続くはず: {phases}")
    assert done.get("tool_calls_count") == 12, done


def test_rounds_limit_one_is_used(client, db, fake_ai):
    fake_ai.mode = "calculate_until_final"
    conn, skill = _seed_consultation(
        client, db, tools_enabled=True, max_tool_rounds=1)
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    phases = [_tool_names(p) for p in fake_ai.requests]
    normal = [p for p in phases if len(p) > 1]
    assert len(normal) == 1, (
        f"通常フェーズは設定した上限1回で止まるはず: {phases}")
    assert done.get("tool_calls_count") == 1, done


def test_empty_rounds_uses_default_ten(client, db, fake_ai):
    """空欄接続は現行と同一（回帰防止、実装前から合格する想定）。"""
    fake_ai.mode = "calculate_until_final"
    conn, skill = _seed_consultation(client, db, tools_enabled=True)
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    phases = [_tool_names(p) for p in fake_ai.requests]
    normal = [p for p in phases if len(p) > 1]
    assert len(normal) == 10, phases
    assert done.get("tool_calls_count") == 10, done


# ------------------------------------------------- 相談レコードへの控え

def test_consultation_record_keeps_used_settings_and_hides_them(
        client, db, fake_ai):
    conn, skill = _seed_consultation(
        client, db, base_instruction=CUSTOM, max_tool_rounds=ROUNDS)
    cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    _assert_snapshot(db, cid, CUSTOM, ROUNDS)
    # ユーザー表示はしない: 相談ページに指示文が出ないこと。
    page = client.get(f"/consultations/{cid}")
    assert page.status_code == 200, page.status_code
    assert CUSTOM not in page.text, (
        "控えの指示文が相談ページに表示されています")


def test_empty_connection_snapshot_keeps_effective_defaults(
        client, db, fake_ai):
    conn, skill = _seed_consultation(client, db)
    cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    _assert_snapshot(db, cid, BASE_INSTRUCTION, 10)


def test_consultation_snapshot_survives_connection_change(
        client, db, fake_ai):
    conn, skill = _seed_consultation(
        client, db, base_instruction=CUSTOM, max_tool_rounds=ROUNDS)
    cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    r = _update_connection(
        client, conn["id"],
        base_instruction=CUSTOM_NEW, max_tool_rounds=ROUNDS_NEW)
    assert r.status_code == 200, r.text
    _assert_snapshot(db, cid, CUSTOM, ROUNDS)
    values = _snapshot_values(db, cid)
    blob = json.dumps(values, ensure_ascii=False, default=str)
    assert CUSTOM_NEW not in blob, "控えが変更後の指示文に書き換わっています"
    assert not _has_number(_numbers_in(values), ROUNDS_NEW), (
        "控えが変更後の往復上限に書き換わっています")


def test_failed_consultation_record_keeps_used_settings(
        client, db, fake_ai):
    fake_ai.mode = "http500"
    conn, skill = _seed_consultation(
        client, db, base_instruction=CUSTOM, max_tool_rounds=ROUNDS)
    cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "failed", done
    _assert_snapshot(db, cid, CUSTOM, ROUNDS)


# ------------------------------------------------- 接続更新ログ

def _update_log_attrs(db):
    rows = db.execute(
        "SELECT * FROM app_logs WHERE body = 'ai_connection.updated'"
    ).fetchall()
    assert len(rows) == 1, f"更新ログが1件ではありません: {rows}"
    attrs = rows[0]["attributes"]
    assert isinstance(attrs, dict), attrs
    return attrs


def _assert_instruction_marker(attrs, text):
    blob = json.dumps(attrs, ensure_ascii=False, default=str)
    assert text in blob or _has_number(_numbers_in(attrs), len(text)), (
        f"更新ログに指示文（本文または文字数 {len(text)}）が"
        f"ありません: {attrs}")


def test_update_log_includes_before_and_after(client, db):
    created = _create_ok(
        client, base_instruction=CUSTOM, max_tool_rounds=ROUNDS)
    db.execute("DELETE FROM app_logs")
    db.commit()
    r = _update_connection(
        client, created["id"],
        base_instruction=CUSTOM_NEW, max_tool_rounds=ROUNDS_NEW)
    assert r.status_code == 200, r.text
    attrs = _update_log_attrs(db)
    keys = " ".join(attrs.keys())
    assert "instruction" in keys, (
        f"更新ログにベース指示の変更前後がありません: {attrs}")
    assert "round" in keys, (
        f"更新ログに往復上限の変更前後がありません: {attrs}")
    _assert_instruction_marker(attrs, CUSTOM)
    _assert_instruction_marker(attrs, CUSTOM_NEW)
    numbers = _numbers_in(attrs)
    assert _has_number(numbers, ROUNDS), (
        f"更新ログに変更前の往復上限 {ROUNDS} がありません: {attrs}")
    assert _has_number(numbers, ROUNDS_NEW), (
        f"更新ログに変更後の往復上限 {ROUNDS_NEW} がありません: {attrs}")
    assert SECRET_KEY not in json.dumps(
        attrs, ensure_ascii=False, default=str)


def test_update_log_includes_clearing_to_empty(client, db):
    created = _create_ok(
        client, base_instruction=CUSTOM, max_tool_rounds=ROUNDS)
    db.execute("DELETE FROM app_logs")
    db.commit()
    r = _update_connection(
        client, created["id"],
        base_instruction=None, max_tool_rounds=None)
    assert r.status_code == 200, r.text
    attrs = _update_log_attrs(db)
    keys = " ".join(attrs.keys())
    assert "instruction" in keys and "round" in keys, (
        f"更新ログに空欄へ戻した変更前後がありません: {attrs}")
    _assert_instruction_marker(attrs, CUSTOM)
    assert _has_number(_numbers_in(attrs), ROUNDS), (
        f"更新ログに変更前の往復上限 {ROUNDS} がありません: {attrs}")


# ------------------------------------------------- 設定画面

def test_settings_page_has_instruction_textarea_with_default(
        client, db):
    seed_settings(db)
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200, r.status_code
    m = re.search(
        r'<textarea[^>]*name="base_instruction"[^>]*>', r.text)
    assert m, "設定画面に base_instruction のテキストエリアがありません"
    rows = re.search(r'rows="(\d+)"', m.group(0))
    assert rows and int(rows.group(1)) in (4, 5), (
        f"テキストエリアは4〜5行のはず: {m.group(0)}")
    # Issue #425 で利用者向け呼称は「プロンプト」に変更。
    assert "プロンプト" in r.text, "プロンプトのラベルがありません"
    # 再編集時の初期値として既定文が画面に入っていること
    # （先頭と末尾の両方が出ていれば全文が入っているとみなす）。
    assert "あなたは株式の分析を支援するアシスタントです。" in r.text, (
        "既定文（先頭）が設定画面に入っていません")
    assert "中途半端な推測で断定しないこと。" in r.text, (
        "既定文（末尾）が設定画面に入っていません")
    assert "空欄" in r.text, "空欄なら既定文である旨の説明がありません"
    assert any(p in r.text for p in (
        "ツール案内", "ツールの案内", "Web参照の案内",
        "ツールについての案内")), (
        "ツール案内は固定で後ろに付く旨の説明がありません")


def test_settings_page_has_rounds_input_with_range(client, db):
    seed_settings(db)
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200, r.status_code
    m = re.search(r'<input[^>]*name="max_tool_rounds"[^>]*>', r.text)
    assert m, "設定画面に max_tool_rounds の入力欄がありません"
    tag = m.group(0)
    assert 'type="number"' in tag, tag
    assert 'min="1"' in tag, f"往復上限の入力欄に min=1 がありません: {tag}"
    assert 'max="50"' in tag, (
        f"往復上限の入力欄に max=50 がありません: {tag}")
    assert "往復上限" in r.text, "往復上限のラベルがありません"
    assert "空欄" in r.text and "10" in r.text, (
        "空欄なら既定10である旨の説明がありません")


def test_settings_page_shows_existing_instruction(client, db):
    seed_settings(db)
    _create_ok(
        client, base_instruction=CUSTOM, max_tool_rounds=ROUNDS)
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200, r.status_code
    assert CUSTOM in r.text, (
        "設定画面に既存接続のベース指示が出ていません"
        "（編集時に読み戻せません）")
