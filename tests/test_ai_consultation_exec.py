"""Issue #75 第2段: AI相談の実行まわり（銘柄詳細の節・開始フロー・
プロンプト組み立て・保存・失敗系・相談ページ・アプリログ）。

仕様の正典は Issue #75 のコメント3件（2026-12-09 の AI相談の仕様決定
#issuecomment-7530446975／モック段階の追加決定 #issuecomment-7531339567／
開始フローの変更 #issuecomment-7531575204）と、画面仕様
docs/screens/stock-detail.md の「AI相談」節、docs/screens/
ai-consultation.md。本ファイルは実装に先立って、その振る舞いを
失敗するテストで固定する。第1段（test_ai_settings.py）で固定した
土台（ai_connections／ai_skills とその API）の上に載る。

本テストが固定する契約（第2段で未固定だった命名はここで決める。
ただし応答フィールド名の命名ゆれは第1段の流儀で許容する）:

1. 相談 API（既存の /api/v1 の方式に合わせる）:
   - POST /api/v1/ai-consultations
     入力は {"code", "skill_id", "connection_id", "request"}
     （request は要望、任意。キー名 wish／user_request も許容する
     実装とは、こちらが両方送ることで両立させる）。
     成功時は相談レコードを表す応答を 200/201 で返し、その状態は
     「回答作成中」（running 系）である。実行はサーバ側非同期で、
     開始応答の時点で外部 API の完了を待たない。
     代替経路 POST /api/v1/stocks/{code}/ai-consultations も許容する。
   - GET /api/v1/ai-consultations?code={code}: その銘柄の相談一覧を
     新しい順に返す。全銘柄横断ではなく銘柄で絞れること。
   - GET /api/v1/ai-consultations/{id}: 1件の詳細。保存項目は
     日時・銘柄・スキル本文の控え・接続名とモデル名・文脈の控え・
     要望・回答全文・所要時間・成否（状態と、失敗時の理由）。
   - DELETE /api/v1/ai-consultations/{id}: 手動削除。削除後は
     一覧・詳細・履歴のどこにも出ない。自動削除はしない。
2. 外部 API は OpenAI 互換の chat completions を想定する:
   POST {endpoint}/chat/completions にモデルとメッセージを送り、
   応答の回答本文（choices[0].message.content 等、本文が読み取れる
   形）を回答として保存する。認証は接続の APIキー（Bearer）。
   テストでは httpx をフェイクに差し替え、実ネットワーク・
   実時刻には依存しない。
3. プロンプト組み立て（送るメッセージ全体を通しての順序）:
   ベース指示（「回答は Markdown で記述すること」等のアプリ固定の
   契約）→ スキル本文 → 文脈 → 要望 の順。
   文脈は固定組み立てで、基本情報（銘柄名・コード・市場）・
   現在値と前日比・保有状況（キー別の口座／証券会社／株数／
   平均取得単価／評価額／損益。保有なしの場合はその旨の明示）・
   配当優待の事実（配当・利回り・優待）・既存の判断（保有の判断・
   購入候補の判断）・直近の売買履歴 を含む。過去の相談（過去の
   要望・回答）は文脈に含めない。
4. 失敗系: API がエラーを返した場合も、接続タイムアウトの場合も、
   相談レコードは「失敗」として確定し、理由（サーバが返した理由
   等、利用者が読める文）が残る。「回答作成中」のまま残らない。
   接続・スキルの行は自動で消えない。再実行は新しい相談とする。
   存在しない銘柄・スキル・接続での開始は理由つきで拒否され、
   相談レコードは作られない。
5. 銘柄詳細画面（GET /stocks/{code}）の「AI相談」節:
   スキル選択・モデル（接続）選択・要望入力・「AIに相談」ボタン・
   相談履歴一覧（日時・スキル・モデル・状態・回答を見る導線。
   完了した相談のみ有効）が出る。接続またはスキルが未登録なら、
   その旨と設定画面（/settings）への案内が出る。APIキーの値は
   画面のどこにも出ない。
6. 相談ページ（GET /consultations/{id}）:
   回答を Markdown 描画し（見出し・強調・表等が HTML になる）、
   スクリプト等の危険な HTML は描画しない（サニタイズ）。
   メタ情報（銘柄・日時・スキル・接続とモデル・要望・状態・
   所要時間）と、スキル本文・文脈の詳細表示、削除操作が出る。
   存在しない相談は 404。
7. アプリログ（emit_event の既存方式）: 開始・完了は INFO、
   失敗は ERROR で、既存のドメイン.アクション形式のイベント名で
   記録される。ログ（body・attributes のどこ）にも回答本文・
   文脈・APIキーを含めない。

Red の確認（想定）: 現行コードには相談 API も相談ページも詳細画面の
AI相談の節も無いため、API 系は 404、画面系は節・要素のアサーション、
ログ系はイベント不在で失敗する想定。セットアップ由来のエラー
（DB 接続等）では失敗しないこと。
"""

import json
import re
import time

import httpx
import pytest

from conftest import seed_settings, seed_stock_holding

CONSULT_URL = "/api/v1/ai-consultations"
CONN_URL = "/api/v1/ai-connections"
SKILL_URL = "/api/v1/ai-skills"

ENDPOINT = "https://ai.example.test/v1"
SECRET_KEY = "test-only-consult-key-3333"
MODEL = "fake-model-1"
CONN_NAME = "テスト接続"
CODE = "9999"
OTHER_CODE = "8888"

SKILL_NAME = "consult-skill"
SKILL_BODY_MARKER = "スキル本文マーカー分析手順"
SKILL_MD = (
    "---\n"
    f"name: {SKILL_NAME}\n"
    "description: テスト用スキル\n"
    "---\n"
    "\n"
    f"# 分析手順\n\n{SKILL_BODY_MARKER}に従って分析してください。\n"
)

REQUEST_TEXT = "要望マーカー優待の継続性を重視してください"
DEFAULT_ANSWER = (
    "## 結論\n\n**保有継続**が妥当です。\n\n"
    "| 項目 | 値 |\n|---|---|\n| 現在値 | 1,000円 |\n"
)
PAST_MARKER = "過去相談だけのマーカー文字列"

RUNNING = {"running", "pending", "in_progress", "processing",
           "回答作成中", "実行中", "作成中", "回答作成中です"}
SUCCEEDED = {"succeeded", "success", "completed", "done", "complete",
             "ok", "完了", "成功"}
FAILED = {"failed", "failure", "error", "失敗", "エラー"}


# ---------------------------------------------------------------- fake API

class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}
        self._payload = payload
        self.text = text or (json.dumps(payload) if payload is not None else "")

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
        if self._payload is not None:
            return self._payload
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=httpx.Request("POST", "https://ai.example.test"),
                response=None,
            )


class FakeAI:
    """OpenAI互換 API のフェイク。リクエストを記録し、mode で応答を変える。"""

    def __init__(self):
        self.mode = "ok"
        self.answer = DEFAULT_ANSWER
        self.requests = []  # {url, headers, json}

    def _handle(self, url, headers, payload):
        self.requests.append(
            {"url": url, "headers": dict(headers or {}), "json": payload})
        if self.mode == "timeout":
            raise httpx.ReadTimeout(
                "timed out",
                request=httpx.Request("POST", url),
            )
        if self.mode == "http500":
            return _FakeResponse(500, {
                "error": {"message": "fake upstream exploded 500"}})
        if self.mode == "http401":
            return _FakeResponse(401, {
                "error": {"message": "invalid api key 401"}})
        return _FakeResponse(200, {
            "choices": [{"message": {"role": "assistant",
                                     "content": self.answer}}],
        })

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
                return fake._handle(url, headers, json)

            def stream(self, method, url, json=None, headers=None, **k):
                # ストリーミング化（#470）: JSON 応答の接続先として返す
                return self.post(url, json=json, headers=headers)

            def close(self):
                pass

            def get(self, url, headers=None, **k):
                return _FakeResponse(200, {"data": [{"id": MODEL}]})

        class FakeAsyncClient:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def post(self, url, json=None, headers=None, **k):
                return fake._handle(url, headers, json)

            async def get(self, url, headers=None, **k):
                return _FakeResponse(200, {"data": [{"id": MODEL}]})

        monkeypatch.setattr(httpx, "Client", FakeClient)
        monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
        return fake


@pytest.fixture()
def fake_ai(monkeypatch):
    return FakeAI().install(monkeypatch)


# ---------------------------------------------------------------- helpers

_CONSULT_TABLES = ("ai_consultations", "consultations", "ai_consultation")


def _clean_consultations(db):
    for table in _CONSULT_TABLES:
        try:
            db.execute(f"DELETE FROM {table}")
            db.commit()
        except Exception:
            db.rollback()


@pytest.fixture()
def consult_client(client, db):
    _clean_consultations(db)
    yield client
    _clean_consultations(db)


def _field(item, *names):
    if not isinstance(item, dict):
        return None
    for name in names:
        if item.get(name) is not None:
            return item[name]
    return None


def _status(item):
    raw = _field(item, "status", "state", "result_status", "phase")
    return str(raw).strip() if raw is not None else ""


def _is_running(item):
    return _status(item) in RUNNING


def _is_succeeded(item):
    return _status(item) in SUCCEEDED


def _is_failed(item):
    return _status(item) in FAILED


def _answer_text(item):
    value = _field(item, "answer", "answer_text", "response", "result",
                   "content", "output", "reply")
    if isinstance(value, dict):
        return _answer_text(value) or ""
    return str(value) if value is not None else ""


def _context_text(item):
    value = _field(item, "context", "context_text", "prompt_context",
                   "context_snapshot")
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value) if value is not None else ""


def _skill_snapshot(item):
    value = _field(item, "skill_markdown", "skill_text", "skill_body",
                   "skill_snapshot", "skill_content")
    if value is None and isinstance(item.get("skill"), dict):
        return _skill_snapshot(item["skill"])
    return str(value) if value is not None else ""


def _error_text(item):
    value = _field(item, "error", "error_message", "reason",
                   "failure_reason", "detail", "message")
    return str(value) if value is not None else ""


def _items(response):
    body = response.json()
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for key in ("items", "consultations", "results", "data"):
            if isinstance(body.get(key), list):
                return body[key]
        if _field(body, "id", "consultation_id") is not None:
            return [body]
    raise AssertionError(f"一覧応答からリストが読み取れません: {body!r}")


def _create_connection(client):
    r = client.post(CONN_URL, json={
        "name": CONN_NAME, "endpoint": ENDPOINT,
        "api_key": SECRET_KEY, "model": MODEL})
    assert r.status_code in (200, 201), r.text
    return r.json()


def _create_skill(client):
    r = client.post(SKILL_URL, json={"markdown": SKILL_MD})
    assert r.status_code in (200, 201), r.text
    return r.json()


def _seed_rich_stock(db):
    """文脈の材料が揃った銘柄: 保有・現在値/前日比・配当優待・
    保有の判断・購入候補の判断・直近の売買履歴。"""
    seed_stock_holding(db)  # 9999 テスト銘柄, 特定 800x100, 現在値1000, 配当40, 優待5000
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES (%s, '2026-11-25', 1000, 900)",
        (CODE,))
    db.execute(
        "INSERT INTO stock_judgments(code, judgment_on, judgment_note,"
        " policy, funding_target) VALUES (%s, '2026-11-20',"
        " '保有判断メモマーカー', '配当・優待', false)",
        (CODE,))
    db.execute(
        "INSERT INTO candidates(code, policy, memo, target_price,"
        " priority) VALUES (%s, '配当', '候補判断メモマーカー', 900, 'A')",
        (CODE,))
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares, status,"
        " account_type, order_start_date, executed_date, executed_shares)"
        " VALUES (%s, 'テスト銘柄', 800, 100, '約定済', '特定',"
        " '2026-11-01', '2026-11-02', 100)",
        (CODE,))
    db.execute(
        "INSERT INTO sales(code, name, buy_price, sell_price, sell_shares,"
        " executed_shares, order_start_date, executed_date, profit,"
        " status, memo, account_type) VALUES (%s, 'テスト銘柄', 800,"
        " 950, 10, 10, '2026-11-10', '2026-11-11', 1500, '約定済',"
        " '売りメモ', '特定')",
        (CODE,))
    db.commit()


def _start(client, code=CODE, skill_id=None, connection_id=None,
           request=REQUEST_TEXT):
    payload = {
        "code": code, "skill_id": skill_id, "connection_id": connection_id,
        "model_connection_id": connection_id,
        "request": request, "wish": request, "user_request": request,
    }
    r = client.post(CONSULT_URL, json=payload)
    if r.status_code == 404:
        r = client.post(f"/api/v1/stocks/{code}/ai-consultations",
                        json=payload)
    return r


def _get_consultation(client, cid):
    r = client.get(f"{CONSULT_URL}/{cid}")
    if r.status_code == 404:
        alt = client.get(f"/api/v1/stocks/{CODE}/ai-consultations/{cid}")
        if alt.status_code != 404:
            return alt
    return r


def _list_consultations(client, code=CODE):
    r = client.get(CONSULT_URL, params={"code": code})
    if r.status_code == 404:
        r = client.get(f"/api/v1/stocks/{code}/ai-consultations")
    assert r.status_code == 200, r.text
    return _items(r)


def _wait_terminal(client, cid, tries=100):
    """非同期実行の完了を API 経由で待つ（フェイクは即応答する）。"""
    last = None
    for _ in range(tries):
        r = _get_consultation(client, cid)
        assert r.status_code == 200, r.text
        last = r.json()
        if _is_succeeded(last) or _is_failed(last):
            return last
        time.sleep(0.05)
    raise AssertionError(f"相談が終端状態になりません: {last!r}")


def _start_and_wait(client, db, fake_ai=None, **kwargs):
    conn = _create_connection(client)
    skill = _create_skill(client)
    r = _start(client, skill_id=skill["id"],
               connection_id=conn["id"], **kwargs)
    assert r.status_code in (200, 201), r.text
    created = r.json()
    cid = _field(created, "id", "consultation_id")
    assert cid is not None, f"作成応答に相談IDがありません: {created!r}"
    return cid, _wait_terminal(client, cid), created


def _prompt_text(fake_ai):
    assert fake_ai.requests, "外部APIが呼ばれていません"
    parts = []
    for req in fake_ai.requests:
        payload = req["json"] or {}
        messages = payload.get("messages") or []
        for msg in messages:
            content = msg.get("content") if isinstance(msg, dict) else msg
            if isinstance(content, list):
                content = " ".join(
                    str(c.get("text", c)) if isinstance(c, dict) else str(c)
                    for c in content)
            parts.append(str(content))
        if payload.get("prompt"):
            parts.append(str(payload["prompt"]))
    return "\n".join(parts)


def _log_rows(db, needle=None):
    rows = db.execute("SELECT * FROM app_logs").fetchall()
    out = []
    for row in rows:
        body = str(row["body"] or "")
        if needle is None or needle in body:
            out.append(row)
    return out


def _consult_log_rows(db):
    return [r for r in _log_rows(db)
            if "consult" in str(r["body"]) or str(r["body"]).startswith("ai_")]


# ------------------------------------------------------------ 詳細画面の節

def test_detail_section_shows_form_when_registered(consult_client, db):
    _seed_rich_stock(db)
    seed_settings(db)
    _create_connection(consult_client)
    _create_skill(consult_client)
    r = consult_client.get(f"/stocks/{CODE}")
    assert r.status_code == 200, r.status_code
    assert "AI相談" in r.text
    section = r.text[r.text.index("AI相談"):]
    assert SKILL_NAME in section  # スキル選択に出る
    assert CONN_NAME in section or MODEL in section  # モデル（接続）選択に出る
    assert "<select" in section
    assert "<textarea" in section or 'type="text"' in section  # 要望入力
    assert "AIに相談" in section  # 相談ボタン
    assert "相談履歴" in section or "履歴" in section
    assert SECRET_KEY not in r.text  # APIキーは画面に出ない


def test_detail_section_guides_to_settings_when_nothing_registered(
        consult_client, db):
    _seed_rich_stock(db)
    seed_settings(db)
    r = consult_client.get(f"/stocks/{CODE}")
    assert r.status_code == 200, r.status_code
    assert "AI相談" in r.text
    section = r.text[r.text.index("AI相談"):]
    assert "設定" in section
    assert "/settings?tab=ai" in section  # 設定画面への案内（導線）


def test_detail_section_guides_when_skill_missing(consult_client, db):
    _seed_rich_stock(db)
    seed_settings(db)
    _create_connection(consult_client)  # 接続だけあり、スキルなし
    r = consult_client.get(f"/stocks/{CODE}")
    assert "AI相談" in r.text
    section = r.text[r.text.index("AI相談"):]
    assert "スキル" in section
    assert "/settings?tab=ai" in section


def test_detail_section_guides_when_connection_missing(consult_client, db):
    _seed_rich_stock(db)
    seed_settings(db)
    _create_skill(consult_client)  # スキルだけあり、接続なし
    r = consult_client.get(f"/stocks/{CODE}")
    assert "AI相談" in r.text
    section = r.text[r.text.index("AI相談"):]
    assert ("接続" in section or "モデル" in section)
    assert "/settings?tab=ai" in section


# ------------------------------------------------------------ 開始フローと保存

def test_start_creates_running_record(consult_client, db, fake_ai):
    _seed_rich_stock(db)
    conn = _create_connection(consult_client)
    skill = _create_skill(consult_client)
    r = _start(consult_client, skill_id=skill["id"],
               connection_id=conn["id"])
    assert r.status_code in (200, 201), r.text
    created = r.json()
    assert _field(created, "id", "consultation_id") is not None
    assert _is_running(created), (
        f"開始直後の状態は「回答作成中」のはずです: {created!r}")
    items = _list_consultations(consult_client)
    assert len(items) == 1
    assert (_is_running(items[0]) or _is_succeeded(items[0])
            or _is_failed(items[0]))


def test_execution_completes_and_saves_full_record(
        consult_client, db, fake_ai):
    _seed_rich_stock(db)
    cid, done, _created = _start_and_wait(consult_client, db, fake_ai)
    assert _is_succeeded(done), f"完了のはずです: {done!r}"
    assert "保有継続" in _answer_text(done)  # 回答全文
    assert SKILL_BODY_MARKER in _skill_snapshot(done)  # スキル本文の控え
    ctx = _context_text(done)
    assert "テスト銘柄" in ctx  # 文脈の控え
    assert REQUEST_TEXT in str(
        _field(done, "request", "wish", "user_request", "user_wish") or "") \
        or REQUEST_TEXT in json.dumps(done, ensure_ascii=False)  # 要望
    joined = json.dumps(done, ensure_ascii=False)
    assert CONN_NAME in joined or MODEL in joined  # 接続名／モデル名
    assert MODEL in joined
    assert _field(done, "created_at", "consulted_at", "started_at",
                  "executed_at", "datetime", "date") is not None  # 日時
    elapsed = _field(done, "elapsed_seconds", "elapsed", "duration",
                     "duration_seconds", "elapsed_ms", "took_seconds")
    assert elapsed is not None and float(elapsed) >= 0  # 所要時間
    assert SECRET_KEY not in joined  # APIキーは保存応答に出ない


def test_external_call_uses_connection_endpoint_model_and_key(
        consult_client, db, fake_ai):
    _seed_rich_stock(db)
    _start_and_wait(consult_client, db, fake_ai)
    assert fake_ai.requests, "外部APIが呼ばれていません"
    req = fake_ai.requests[-1]
    assert req["url"].startswith(ENDPOINT), req["url"]
    assert "chat/completions" in req["url"] or "completions" in req["url"]
    payload = req["json"] or {}
    assert payload.get("model") == MODEL
    auth = str(req["headers"].get("Authorization")
               or req["headers"].get("authorization") or "")
    assert SECRET_KEY in auth


def test_history_is_per_stock_and_newest_first(consult_client, db, fake_ai):
    _seed_rich_stock(db)
    seed_stock_holding(db, code=OTHER_CODE, name="別銘柄")
    cid1, _d1, _c = _start_and_wait(consult_client, db, fake_ai)
    cid2, _d2, _c = _start_and_wait(
        consult_client, db, fake_ai, request="二件目の要望")
    _start_and_wait(consult_client, db, fake_ai, code=OTHER_CODE)
    items = _list_consultations(consult_client, code=CODE)
    ids = [_field(i, "id", "consultation_id") for i in items]
    assert ids == [cid2, cid1], f"銘柄で絞り新しい順のはずです: {ids}"
    other = _list_consultations(consult_client, code=OTHER_CODE)
    assert len(other) == 1


def test_start_rejects_unknown_skill(consult_client, db, fake_ai):
    _seed_rich_stock(db)
    conn = _create_connection(consult_client)
    r = _start(consult_client, skill_id=999999, connection_id=conn["id"])
    assert 400 <= r.status_code < 500, r.text
    assert _list_consultations(consult_client) == []


def test_start_rejects_unknown_connection(consult_client, db, fake_ai):
    _seed_rich_stock(db)
    skill = _create_skill(consult_client)
    r = _start(consult_client, skill_id=skill["id"], connection_id=999999)
    assert 400 <= r.status_code < 500, r.text
    assert _list_consultations(consult_client) == []


def test_start_rejects_unknown_code(consult_client, db, fake_ai):
    conn = _create_connection(consult_client)
    skill = _create_skill(consult_client)
    r = _start(consult_client, code="0000", skill_id=skill["id"],
               connection_id=conn["id"])
    assert 400 <= r.status_code < 500, r.text


def test_start_without_request_is_allowed(consult_client, db, fake_ai):
    _seed_rich_stock(db)
    cid, done, _c = _start_and_wait(
        consult_client, db, fake_ai, request="")
    assert _is_succeeded(done), done


# ------------------------------------------------------------ プロンプト組み立て

def test_prompt_order_base_skill_context_request(
        consult_client, db, fake_ai):
    _seed_rich_stock(db)
    _start_and_wait(consult_client, db, fake_ai)
    prompt = _prompt_text(fake_ai)
    i_md = prompt.find("Markdown")
    assert i_md >= 0, "ベース指示にMarkdown指定がありません"
    i_skill = prompt.find(SKILL_BODY_MARKER)
    i_ctx = prompt.find("テスト銘柄")
    i_req = prompt.find(REQUEST_TEXT)
    assert i_skill > i_md, "スキル本文はベース指示の後のはずです"
    assert i_ctx > i_skill, "文脈はスキル本文の後のはずです"
    assert i_req > i_ctx, "要望は文脈の後のはずです"


def test_prompt_context_includes_facts(consult_client, db, fake_ai):
    _seed_rich_stock(db)
    _start_and_wait(consult_client, db, fake_ai)
    prompt = _prompt_text(fake_ai)
    assert CODE in prompt and "テスト銘柄" in prompt  # 基本情報
    assert "1,000" in prompt or "1000" in prompt  # 現在値
    assert "900" in prompt  # 前日比の材料（前日終値）
    assert "特定" in prompt and "100" in prompt  # 保有状況（口座・株数）
    assert "800" in prompt  # 平均取得単価
    assert "40" in prompt  # 1株配当
    assert "保有判断メモマーカー" in prompt  # 保有の判断
    assert "候補判断メモマーカー" in prompt  # 購入候補の判断
    assert "2026-11-02" in prompt or "2026/11/02" in prompt \
        or "2026-11-11" in prompt or "2026/11/11" in prompt  # 直近の売買履歴


def test_prompt_context_for_not_held_stock_says_no_holding(
        consult_client, db, fake_ai):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, '無保有銘柄',"
        " '東証')", (OTHER_CODE,))
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES (%s, '2026-12-01', 500)", (OTHER_CODE,))
    db.commit()
    _start_and_wait(consult_client, db, fake_ai, code=OTHER_CODE)
    prompt = _prompt_text(fake_ai)
    assert "保有なし" in prompt or "保有していない" in prompt \
        or "保有状況なし" in prompt


def test_prompt_excludes_past_consultations(consult_client, db, fake_ai):
    _seed_rich_stock(db)
    fake_ai.answer = f"## 過去の回答\n\n{PAST_MARKER}を含む回答です"
    _start_and_wait(consult_client, db, fake_ai,
                    request=f"{PAST_MARKER}の要望")
    fake_ai.requests.clear()
    fake_ai.answer = DEFAULT_ANSWER
    _start_and_wait(consult_client, db, fake_ai, request="二回目の要望")
    prompt = _prompt_text(fake_ai)
    assert PAST_MARKER not in prompt, "過去の相談が文脈に含まれています"


# ------------------------------------------------------------ 失敗系

def test_api_error_marks_failed_with_reason(consult_client, db, fake_ai):
    _seed_rich_stock(db)
    fake_ai.mode = "http500"
    cid, done, _c = _start_and_wait(consult_client, db, fake_ai)
    assert _is_failed(done), f"失敗に確定するはずです: {done!r}"
    reason = _error_text(done) or json.dumps(done, ensure_ascii=False)
    assert "500" in reason or "exploded" in reason, reason
    # 接続・スキルは自動で消えない
    assert consult_client.get(CONN_URL).json()
    assert consult_client.get(SKILL_URL).json()


def test_api_auth_error_marks_failed_with_reason(
        consult_client, db, fake_ai):
    _seed_rich_stock(db)
    fake_ai.mode = "http401"
    cid, done, _c = _start_and_wait(consult_client, db, fake_ai)
    assert _is_failed(done), done
    reason = _error_text(done) or json.dumps(done, ensure_ascii=False)
    assert "401" in reason or "api key" in reason.lower(), reason


def test_timeout_marks_failed_not_stuck_running(
        consult_client, db, fake_ai):
    _seed_rich_stock(db)
    fake_ai.mode = "timeout"
    cid, done, _c = _start_and_wait(consult_client, db, fake_ai)
    assert _is_failed(done), f"タイムアウトでも失敗に確定するはずです: {done!r}"
    assert _error_text(done), "失敗理由が残るはずです"


def test_failed_consultation_retry_is_new_record(
        consult_client, db, fake_ai):
    _seed_rich_stock(db)
    fake_ai.mode = "http500"
    cid1, done1, _c = _start_and_wait(consult_client, db, fake_ai)
    assert _is_failed(done1)
    fake_ai.mode = "ok"
    cid2, done2, _c = _start_and_wait(consult_client, db, fake_ai)
    assert cid2 != cid1
    assert _is_succeeded(done2)
    assert len(_list_consultations(consult_client)) == 2


# ------------------------------------------------------------ 相談ページと削除

def test_consultation_page_renders_markdown_and_meta(
        consult_client, db, fake_ai):
    _seed_rich_stock(db)
    seed_settings(db)
    cid, done, _c = _start_and_wait(consult_client, db, fake_ai)
    r = consult_client.get(f"/consultations/{cid}")
    assert r.status_code == 200, r.status_code
    assert "<h2" in r.text and "結論" in r.text  # Markdown描画
    assert "<strong>保有継続</strong>" in r.text or "**保有継続**" not in r.text
    assert "<table" in r.text  # 表も描画される
    assert "テスト銘柄" in r.text and CODE in r.text  # 銘柄
    assert SKILL_NAME in r.text  # スキル
    assert MODEL in r.text  # モデル
    assert REQUEST_TEXT in r.text  # 要望
    assert SKILL_BODY_MARKER in r.text  # スキル本文の詳細表示
    assert "テスト銘柄" in r.text  # 文脈の詳細表示（同ページ内）
    assert "削除" in r.text  # 削除操作
    assert SECRET_KEY not in r.text


def test_consultation_page_sanitizes_script_in_answer(
        consult_client, db, fake_ai):
    _seed_rich_stock(db)
    fake_ai.answer = (
        "## 回答\n\n本文です。\n\n<script>alert('xss-marker')</script>\n"
        "<img src=x onerror=\"alert('xss2')\">")
    cid, done, _c = _start_and_wait(consult_client, db, fake_ai)
    assert _is_succeeded(done)
    r = consult_client.get(f"/consultations/{cid}")
    assert r.status_code == 200
    assert "<script>alert('xss-marker')</script>" not in r.text
    assert "onerror" not in r.text


def test_consultation_page_unknown_id_is_404(consult_client, db):
    seed_settings(db)
    r = consult_client.get("/consultations/999999")
    assert r.status_code == 404


def test_delete_consultation_removes_from_list_page_and_history(
        consult_client, db, fake_ai):
    _seed_rich_stock(db)
    seed_settings(db)
    cid, done, _c = _start_and_wait(consult_client, db, fake_ai)
    r = consult_client.delete(f"{CONSULT_URL}/{cid}")
    assert r.status_code in (200, 204), r.text
    assert _list_consultations(consult_client) == []
    assert _get_consultation(consult_client, cid).status_code == 404
    assert consult_client.get(f"/consultations/{cid}").status_code == 404
    page = consult_client.get(f"/stocks/{CODE}")
    assert "AI相談" in page.text
    history_section = page.text[page.text.index("AI相談"):]
    assert str(cid) not in history_section or "回答を見る" not in history_section


def test_detail_history_shows_completed_with_view_link(
        consult_client, db, fake_ai):
    _seed_rich_stock(db)
    seed_settings(db)
    cid, done, _c = _start_and_wait(consult_client, db, fake_ai)
    page = consult_client.get(f"/stocks/{CODE}")
    assert page.status_code == 200
    section = page.text[page.text.index("AI相談"):]
    assert "完了" in section
    assert f"/consultations/{cid}" in section  # 回答を見る導線
    assert "回答を見る" in section


def test_detail_history_shows_failure_reason(consult_client, db, fake_ai):
    _seed_rich_stock(db)
    seed_settings(db)
    fake_ai.mode = "http500"
    cid, done, _c = _start_and_wait(consult_client, db, fake_ai)
    page = consult_client.get(f"/stocks/{CODE}")
    section = page.text[page.text.index("AI相談"):]
    assert "失敗" in section
    assert "500" in section or "exploded" in section


# ------------------------------------------------------------ アプリログ

def test_logs_record_start_and_completion_as_info(
        consult_client, db, fake_ai):
    _seed_rich_stock(db)
    _start_and_wait(consult_client, db, fake_ai)
    rows = _consult_log_rows(db)
    assert rows, "相談の開始・完了がアプリログに記録されていません"
    assert all(r["severity"] == "INFO" for r in rows), rows
    bodies = " ".join(str(r["body"]) for r in rows)
    assert re.search(r"\.(started|created|requested)", bodies) \
        or "start" in bodies, bodies
    assert re.search(r"\.(completed|finished|succeeded|done)", bodies) \
        or "complet" in bodies, bodies


def test_logs_record_failure_as_error(consult_client, db, fake_ai):
    _seed_rich_stock(db)
    fake_ai.mode = "http500"
    _start_and_wait(consult_client, db, fake_ai)
    rows = [r for r in _consult_log_rows(db) if r["severity"] == "ERROR"]
    assert rows, "失敗が ERROR で記録されていません"


def test_logs_never_contain_answer_context_or_api_key(
        consult_client, db, fake_ai):
    _seed_rich_stock(db)
    _start_and_wait(consult_client, db, fake_ai)
    fake_ai.mode = "http500"
    _start_and_wait(consult_client, db, fake_ai)
    dump = json.dumps(
        [{"body": r["body"], "attributes": r["attributes"]}
         for r in _log_rows(db)], ensure_ascii=False, default=str)
    assert SECRET_KEY not in dump
    assert "保有継続" not in dump  # 回答本文
    assert SKILL_BODY_MARKER not in dump  # 文脈・スキル本文
    assert REQUEST_TEXT not in dump
