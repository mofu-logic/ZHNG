"""Issue #416: AIモデル接続ごとのサンプリングパラメータ任意設定。

仕様（Issue #416）:
1. AIモデル接続に temperature / top_p / top_k / repeat_penalty の
   4項目を任意設定として追加する（接続ごとの設定）。未設定は空欄
   （API・DB では null）で、設定した値だけが相談リクエスト
   （chat/completions の JSON）に含まれる。空欄の項目は含めず、
   全項目空欄なら現行どおり model と messages だけを送る
   （Web参照ツール有効時は従来どおり tools も付く）。
   temperature=0 のような「0」も設定値として送る（空欄と区別する）。
2. 入力範囲の検証を入れる。一般的な範囲を外れた値・型の合わない
   値は 422 で拒否され、保存されない。境界値の具体は実装判断とし、
   本テストでは一般的な範囲から明らかに外れた値だけを拒否対象に
   する（temperature: -1 / 10、top_p: -0.5 / 1.5、
   top_k: -5 / 小数 1.5 / 上限1000超（1001・DBのinteger範囲を
   超える 9999999999）、repeat_penalty: -1 / 10）。
   top_k の上限は1000とし、境界値1000は受け付ける。設定画面の
   top_k 入力欄にも同じ上限（max）が付く。
   通常の値（0.5 / 0.9 / 40 / 1.1）と temperature=0 は受け付ける。
3. 相談レコードに、実際に使った設定値の控えを残す。接続の設定を
   後から変えても、過去の相談の控えは変わらない。API がエラーを
   返して失敗した相談でも、送った設定値の控えが残る。
   控えの保存形（列を分ける／JSON 等）は実装判断とし、本テストは
   相談レコード（DB行）と相談取得API応答のどちらかに値が残って
   いることを確認する。
4. 設定変更は既存の接続更新ログ（ai_connection.updated）に
   変更前後の値を含める。
5. 設定画面のモデル接続ダイアログに4項目の入力欄と説明文が出る。
   説明文では top_k / repeat_penalty がローカルLLM（llama.cpp系）
   向けで、クラウド接続では空欄が無難である旨を示す。既存接続の
   設定値は編集時に読み戻せるよう画面に出る。

範囲外: frequency_penalty / presence_penalty 等の追加項目、
ベース指示の編集可能化、スキル改訂、画面仕様ドキュメントの現行化。

実時刻・実ネットワークに依存しない（httpx はフェイクに差し替える
既存のやり方に従う）。

Red の確認（想定）: 現行コードには4項目の列・入力・応答・画面欄が
無く、リクエストにも含まれず、相談レコードへの控えも更新ログの
変更前後も無いため、各テストは値の不在・422 にならないこと等で
失敗する想定。全項目空欄で現行どおり送る回帰防止テストだけは
実装前から合格する想定。
"""

import json
import re
import time

import httpx
import pytest

from conftest import seed_settings, seed_stock_holding

CONN_URL = "/api/v1/ai-connections"
CONSULT_URL = "/api/v1/ai-consultations"
SKILL_URL = "/api/v1/ai-skills"

ENDPOINT = "https://ai.example.test/v1"
SECRET_KEY = "test-only-sampling-key-416"
MODEL = "fake-model-1"
CODE = "9999"

PARAMS = ("temperature", "top_p", "top_k", "repeat_penalty")
# 文脈や他の数値と偶然一致しない distinctive な値を使う。
DISTINCT = {
    "temperature": 0.37,
    "top_p": 0.83,
    "top_k": 37,
    "repeat_penalty": 1.17,
}
DISTINCT_NEW = {
    "temperature": 0.62,
    "top_p": 0.71,
    "top_k": 53,
    "repeat_penalty": 1.29,
}

SKILL_MD = (
    "---\n"
    "name: sampling-skill\n"
    "description: テスト用スキル\n"
    "---\n"
    "\n"
    "# 分析手順\n\n手順に従って分析してください。\n"
)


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


class FakeAI:
    """OpenAI互換 API のフェイク。リクエスト JSON を記録する。"""

    def __init__(self):
        self.mode = "ok"
        self.requests = []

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
                fake.requests.append({"url": url, "json": json})
                if fake.mode == "http500":
                    return _FakeResponse(500, {
                        "error": {"message": "fake upstream exploded 500"}})
                return _FakeResponse(200, {
                    "choices": [{"message": {
                        "role": "assistant", "content": "回答本文"}}],
                })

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


def _assert_params(item, expected):
    """応答 dict の4項目が expected（None 可）と一致すること。"""
    for name in PARAMS:
        assert name in item, f"応答に {name} がありません: {item!r}"
        want = expected.get(name)
        got = item[name]
        if want is None:
            assert got is None, f"{name} は未設定（null）のはず: {got!r}"
        else:
            assert got is not None and float(got) == pytest.approx(want), (
                f"{name} が {want} ではありません: {got!r}")


def _numbers_in(value, out=None):
    """dict/list/数値/数値文字列/JSON文字列から数値を再帰的に集める。

    長い本文（文脈等）の中の数字の断片は拾わない。文字列は全体が
    数値か JSON の場合だけ解釈する。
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
        # Decimal 等の数値型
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
    skill = r.json()
    return conn, skill


def _start_and_wait(client, conn, skill):
    r = client.post(CONSULT_URL, json={
        "code": CODE, "skill_id": skill["id"],
        "connection_id": conn["id"], "request": "要望テキスト",
    })
    assert r.status_code in (200, 201), r.text
    cid = r.json()["id"]
    last = None
    for _ in range(100):
        got = client.get(f"{CONSULT_URL}/{cid}")
        assert got.status_code == 200, got.text
        last = got.json()
        if last.get("status") in ("succeeded", "failed"):
            return cid, last
        time.sleep(0.05)
    raise AssertionError(f"相談が終端状態になりません: {last!r}")


def _consultation_numbers(client, db, cid):
    """相談レコード（DB行）と取得API応答に現れる数値の集合。"""
    row = db.execute(
        "SELECT * FROM ai_consultations WHERE id = %s", (cid,),
    ).fetchone()
    assert row is not None, "相談レコードが DB にありません"
    numbers = _numbers_in(dict(row))
    r = client.get(f"{CONSULT_URL}/{cid}")
    assert r.status_code == 200, r.text
    numbers += _numbers_in(r.json())
    return numbers


# ------------------------------------------------- 接続CRUDとDB列

def test_connection_columns_exist_and_nullable(db):
    rows = db.execute(
        "SELECT column_name, is_nullable FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = 'ai_connections'"
    ).fetchall()
    cols = {r["column_name"]: r["is_nullable"] for r in rows}
    for name in PARAMS:
        assert name in cols, (
            f"ai_connections.{name} 列がありません: {sorted(cols)}")
        assert cols[name] == "YES", f"{name} 列は NULL 可（空欄）のはず"


def test_create_without_params_returns_nulls(client, db):
    created = _create_ok(client)
    _assert_params(created, {})
    got = client.get(f"{CONN_URL}/{created['id']}")
    assert got.status_code == 200, got.text
    _assert_params(got.json(), {})


def test_create_with_all_params_round_trips(client, db):
    created = _create_ok(client, **DISTINCT)
    _assert_params(created, DISTINCT)
    got = client.get(f"{CONN_URL}/{created['id']}")
    assert got.status_code == 200, got.text
    _assert_params(got.json(), DISTINCT)
    listed = client.get(CONN_URL)
    assert listed.status_code == 200, listed.text
    items = listed.json()
    assert len(items) == 1
    _assert_params(items[0], DISTINCT)
    assert SECRET_KEY not in listed.text


def test_create_with_subset_keeps_others_null(client, db):
    created = _create_ok(client, temperature=0.5, top_k=40)
    _assert_params(created, {"temperature": 0.5, "top_k": 40})


def test_update_sets_and_clears_params(client, db):
    created = _create_ok(client, **DISTINCT)
    r = _update_connection(client, created["id"], **DISTINCT_NEW)
    assert r.status_code == 200, r.text
    _assert_params(r.json(), DISTINCT_NEW)
    # 空欄に戻す（明示的な null）で未設定に戻る。
    r = _update_connection(
        client, created["id"],
        temperature=None, top_p=None, top_k=None, repeat_penalty=None)
    assert r.status_code == 200, r.text
    _assert_params(r.json(), {})
    got = client.get(f"{CONN_URL}/{created['id']}")
    _assert_params(got.json(), {})


def test_temperature_zero_is_accepted_as_value(client, db):
    created = _create_ok(client, temperature=0)
    _assert_params(created, {"temperature": 0})


# ------------------------------------------------- 入力範囲の検証

@pytest.mark.parametrize("field,value", [
    ("temperature", -1),
    ("temperature", 10),
    ("temperature", "abc"),
    ("top_p", -0.5),
    ("top_p", 1.5),
    ("top_k", -5),
    ("top_k", 1.5),
    ("top_k", "abc"),
    ("top_k", 1001),
    ("top_k", 9999999999),
    ("repeat_penalty", -1),
    ("repeat_penalty", 10),
])
def test_create_rejects_out_of_range(client, db, field, value):
    r = _create_connection(client, **{field: value})
    assert r.status_code == 422, (
        f"{field}={value!r} は 422 で拒否されるはず: "
        f"{r.status_code} {r.text}")
    assert field in r.text, f"拒否理由に {field} が示されていません: {r.text}"
    listed = client.get(CONN_URL)
    assert listed.json() == [], "拒否された接続が保存されています"


@pytest.mark.parametrize("field,value", [
    ("temperature", -1),
    ("top_p", 1.5),
    ("top_k", -5),
    ("top_k", 9999999999),
    ("repeat_penalty", 10),
])
def test_update_rejects_out_of_range_and_keeps_old(client, db, field, value):
    created = _create_ok(client, **DISTINCT)
    r = _update_connection(client, created["id"], **{field: value})
    assert r.status_code == 422, (
        f"{field}={value!r} は 422 で拒否されるはず: "
        f"{r.status_code} {r.text}")
    got = client.get(f"{CONN_URL}/{created['id']}")
    _assert_params(got.json(), DISTINCT)


def test_top_k_upper_boundary_is_accepted(client, db):
    created = _create_ok(client, top_k=1000)
    _assert_params(created, {"top_k": 1000})


def test_typical_values_are_accepted(client, db):
    created = _create_ok(
        client, temperature=0.5, top_p=0.9, top_k=40,
        repeat_penalty=1.1)
    _assert_params(created, {
        "temperature": 0.5, "top_p": 0.9, "top_k": 40,
        "repeat_penalty": 1.1})


# ------------------------------------------------- リクエストへの反映

def test_request_includes_only_set_params(client, db, fake_ai):
    conn, skill = _seed_consultation(
        client, db, temperature=DISTINCT["temperature"],
        top_k=DISTINCT["top_k"])
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    assert len(fake_ai.requests) == 1
    payload = fake_ai.requests[0]["json"]
    assert payload["temperature"] == pytest.approx(DISTINCT["temperature"])
    assert payload["top_k"] == DISTINCT["top_k"]
    assert "top_p" not in payload, f"未設定の top_p が送られています: {payload}"
    assert "repeat_penalty" not in payload, (
        f"未設定の repeat_penalty が送られています: {payload}")


def test_request_includes_all_set_params(client, db, fake_ai):
    conn, skill = _seed_consultation(client, db, **DISTINCT)
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    payload = fake_ai.requests[0]["json"]
    for name in PARAMS:
        assert name in payload, f"{name} がリクエストにありません: {payload}"
        assert float(payload[name]) == pytest.approx(DISTINCT[name])


def test_request_without_params_is_current_shape(client, db, fake_ai):
    """全項目空欄では model・messages とストリーミング指定だけ。

    生成パラメータは送らず、stream 系は #470 で常時送る形。
    """
    conn, skill = _seed_consultation(client, db)
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    payload = fake_ai.requests[0]["json"]
    assert set(payload) == {
        "model", "messages", "stream", "stream_options"}, payload
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}


def test_request_includes_temperature_zero(client, db, fake_ai):
    conn, skill = _seed_consultation(client, db, temperature=0)
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    payload = fake_ai.requests[0]["json"]
    assert "temperature" in payload, (
        f"temperature=0 が空欄扱いで落ちています: {payload}")
    assert float(payload["temperature"]) == 0


def test_request_with_tools_enabled_also_includes_params(
        client, db, fake_ai):
    conn, skill = _seed_consultation(
        client, db, tools_enabled=True, **DISTINCT)
    _cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    payload = fake_ai.requests[0]["json"]
    assert payload.get("tools"), f"tools が送られていません: {payload}"
    for name in PARAMS:
        assert float(payload[name]) == pytest.approx(DISTINCT[name]), payload


# ------------------------------------------------- 相談レコードへの控え

def test_consultation_record_keeps_used_params(client, db, fake_ai):
    conn, skill = _seed_consultation(client, db, **DISTINCT)
    cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    numbers = _consultation_numbers(client, db, cid)
    for name in PARAMS:
        assert _has_number(numbers, DISTINCT[name]), (
            f"相談レコードに使った {name}={DISTINCT[name]} の控えが"
            f"ありません: {numbers}")


def test_consultation_snapshot_survives_connection_change(
        client, db, fake_ai):
    conn, skill = _seed_consultation(client, db, **DISTINCT)
    cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "succeeded", done
    r = _update_connection(client, conn["id"], **DISTINCT_NEW)
    assert r.status_code == 200, r.text
    numbers = _consultation_numbers(client, db, cid)
    for name in PARAMS:
        assert _has_number(numbers, DISTINCT[name]), (
            f"接続変更後に相談の控え {name}={DISTINCT[name]} が"
            "失われています")
        assert not _has_number(numbers, DISTINCT_NEW[name]), (
            f"相談の控えが変更後の {name}={DISTINCT_NEW[name]} に"
            "書き換わっています")


def test_failed_consultation_record_keeps_used_params(
        client, db, fake_ai):
    fake_ai.mode = "http500"
    conn, skill = _seed_consultation(client, db, **DISTINCT)
    cid, done = _start_and_wait(client, conn, skill)
    assert done["status"] == "failed", done
    numbers = _consultation_numbers(client, db, cid)
    for name in PARAMS:
        assert _has_number(numbers, DISTINCT[name]), (
            f"失敗した相談レコードに送った {name}={DISTINCT[name]} の"
            "控えがありません")


# ------------------------------------------------- 接続更新ログ

def test_update_log_includes_before_and_after(client, db):
    created = _create_ok(client, **DISTINCT)
    db.execute("DELETE FROM app_logs")
    db.commit()
    r = _update_connection(client, created["id"], **DISTINCT_NEW)
    assert r.status_code == 200, r.text
    rows = db.execute(
        "SELECT * FROM app_logs WHERE body = 'ai_connection.updated'"
    ).fetchall()
    assert len(rows) == 1, f"更新ログが1件ではありません: {rows}"
    numbers = _numbers_in(rows[0]["attributes"])
    for name in PARAMS:
        assert _has_number(numbers, DISTINCT[name]), (
            f"更新ログに変更前の {name}={DISTINCT[name]} がありません: "
            f"{rows[0]['attributes']}")
        assert _has_number(numbers, DISTINCT_NEW[name]), (
            f"更新ログに変更後の {name}={DISTINCT_NEW[name]} が"
            f"ありません: {rows[0]['attributes']}")
    assert SECRET_KEY not in json.dumps(
        rows[0]["attributes"], ensure_ascii=False, default=str)


# ------------------------------------------------- 設定画面

def test_settings_page_has_param_inputs_and_guidance(client, db):
    seed_settings(db)
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200, r.status_code
    for name in PARAMS:
        assert re.search(
            rf'<input[^>]*name="{name}"', r.text), (
            f"設定画面に {name} の入力欄がありません")
    # top_k / repeat_penalty はローカルLLM向けで、クラウド接続では
    # 空欄が無難である旨の説明文。
    assert "top_k" in r.text and "repeat_penalty" in r.text
    assert "ローカル" in r.text, "ローカルLLM向けである旨の説明がありません"
    assert "クラウド" in r.text, "クラウド接続への言及がありません"
    assert "空欄" in r.text, "空欄が無難である旨の説明がありません"


def test_settings_page_top_k_input_has_max(client, db):
    seed_settings(db)
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200, r.status_code
    m = re.search(r'<input[^>]*name="top_k"[^>]*>', r.text)
    assert m, "設定画面に top_k の入力欄がありません"
    assert 'max="1000"' in m.group(0), (
        f"top_k 入力欄に上限 max=1000 がありません: {m.group(0)}")


def test_settings_page_shows_existing_param_values(client, db):
    seed_settings(db)
    _create_ok(client, **DISTINCT)
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200, r.status_code
    for name in PARAMS:
        assert str(DISTINCT[name]) in r.text, (
            f"設定画面に既存接続の {name}={DISTINCT[name]} が"
            "出ていません（編集時に読み戻せません）")
