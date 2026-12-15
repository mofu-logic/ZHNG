"""Issue #472 続き: 文脈への数値追加と「文脈の数値を使う」指示。

仕様（Issue #472 コメント「文脈への数値追加と『文脈の数値を使う』
指示（2026-12-15、会話で決定）」）:

1. 相談開始時に、決定論的に取れる数値を文脈へ足す。対象は EDINET
   財務系列と日本国債10年利回り（既存ツールで取れるもの）。
   配当マスタや現在値は既に文脈にあるので重ねない。
2. 文脈の数値は出典と時点を明示する。取れなかったものは不足として
   明示し、推測で補わせない。
3. プロンプトで「文脈にある数値はそれを使い、探し直さないこと。
   不足しているものだけを調べること」と伝える。Web検索は定性情報
   と不足分に絞る。
4. フェーズ分離ON／OFFの両方に効かせる。ツール自体は残す
   （不足分や最新値の再確認に使えるままにする）。
5. 文脈の組み立て失敗で相談を落とさない。取得に時間がかかる場合は
   上限を設け、不足として明示する。

本ファイルが固定する命名・配置の契約（実装担当への引き渡し）:

- 文脈への追加は ``app.core.ai_context.append_context_values
  (context, code, *, jgb_fetcher=None, edinet_fetcher=None,
  timeout_seconds=<既定10秒以内>)`` が担い、追加後の文脈文字列を
  返す。既存の ``build_context``（DBの事実だけ）は変えない。
  既定の取得関数は ``ai_context`` に import した
  ``fetch_latest_jgb_10y_yield``（引数なし、既存ツールの実体）と
  ``fetch_financial_series``（銘柄コード引数、既存ツールの実体）で、
  差し替え境界はこの2名とする（実ネットワークに触れるテストを
  書かないため）。
- 相談作成ルートは、レコード保存前に ``append_context_values`` で
  文脈へ数値を足し、足した文脈を控えとして保存する。取得失敗・
  時間切れでも相談作成は成功し、文脈に不足が明示される。
- 取得の上限は ``timeout_seconds``（1件あたり）。上限を超えた取得は
  待たずに不足として明示する（取得関数が戻らなくても文脈組み立て
  が上限付近で返ること）。片方の失敗・時間切れで、もう片方の
  取得結果は捨てない。
- 「文脈の数値を使う」指示は、ツール有効時のガイダンスだけに
  置かない。フェーズ分離OFF（``build_messages`` の system）と
  ON（各フェーズ。収集はツール無効時も、執筆も）の両方に効く
  場所に置く。ツール案内側の旧来の無条件な取得指示
  （「必要なときは…ツールで取得」）は、文脈に無い不足分だけを
  調べる形に改める。

実ネットワーク・実時刻には依存しない。取得関数はフェイクに差し替え、
時間切れは短い上限と短い sleep で確かめる。フィクスチャの数値は
架空の値。

Red の確認（想定）: 現行コードには ``append_context_values`` が無く、
相談作成時の文脈に国債利回り・財務系列が入らず、プロンプトにも
「文脈の数値を使う」指示が無いため、ツール存続のガード1件を除いて
失敗する想定。セットアップ由来のエラーでは失敗しないこと。
"""

import inspect
import time
from datetime import date

import pytest

from app.core import ai_context
from app.core.ai_prompt import (
    TOOL_CARD_GUIDANCE,
    build_messages,
    build_phase_messages,
)
from app.core.ai_tool_definitions import TOOL_DEFINITIONS
from conftest import seed_settings, seed_stock_holding

CODE = "9999"
BASE_CONTEXT = "## 基本情報\n銘柄名: テスト銘柄\n\n## 現在値と前日比\n現在値: 1,000円"
JGB_URL = "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv"
EDINET_TEXT = (
    "銘柄コード 9999 の開示書類の財務系列（出典: EDINET、単位: 百万円）\n"
    "対象期間 2025-04-01〜2026-03-31: 有価証券報告書（提出日 2026-06-25）\n"
    "売上高 123,456"
)


def _require_append():
    func = getattr(ai_context, "append_context_values", None)
    assert callable(func), (
        "app.core.ai_context.append_context_values がありません"
        "（文脈への数値追加の入口）")
    return func


def _jgb_ok(calls=None):
    def fake(*args, **kwargs):
        if calls is not None:
            calls.append((args, kwargs))
        return {"reference_date": date(2026, 12, 10),
                "yield_percent": 1.234,
                "source_url": JGB_URL, "fallback": False}
    return fake


def _edinet_ok(calls=None):
    def fake(code, **kwargs):
        if calls is not None:
            calls.append(code)
        return {"status": "ok", "stock_code": code,
                "text": EDINET_TEXT, "reason": None}
    return fake


def _assert_missing(ctx, label):
    assert label in ctx, ctx
    assert "不足" in ctx, f"{label} の不足が明示されていません: {ctx}"
    assert "推測" in ctx, f"推測で補わない旨がありません: {ctx}"


# ------------------------------------------------- append_context_values

def test_append_adds_jgb_and_edinet_with_source_and_date():
    jgb_calls, edinet_calls = [], []
    ctx = _require_append()(
        BASE_CONTEXT, CODE,
        jgb_fetcher=_jgb_ok(jgb_calls),
        edinet_fetcher=_edinet_ok(edinet_calls))
    # 既存の文脈はそのまま残り、数値が後ろに足される
    assert ctx.startswith(BASE_CONTEXT)
    # 国債10年利回り: 値・基準日（時点）・出典を明示
    assert "日本国債10年利回り" in ctx
    assert "1.234" in ctx and "%" in ctx
    assert "2026-12-10" in ctx
    assert "財務省" in ctx and JGB_URL in ctx
    # EDINET財務系列: 出典・対象期間を含む取得結果がそのまま入る
    assert EDINET_TEXT in ctx
    # 取得は相談開始時に1回ずつ、EDINETには相談の銘柄コードを渡す
    assert len(jgb_calls) == 1
    assert edinet_calls == [CODE]


def test_append_jgb_failure_marks_missing_and_keeps_edinet():
    def boom(*args, **kwargs):
        raise RuntimeError("接続できません")
    ctx = _require_append()(
        BASE_CONTEXT, CODE,
        jgb_fetcher=boom, edinet_fetcher=_edinet_ok())
    _assert_missing(ctx, "日本国債10年利回り")
    assert "1.234" not in ctx  # 値を捏造しない
    assert EDINET_TEXT in ctx  # 片方の失敗でもう片方を捨てない


@pytest.mark.parametrize("status,text", [
    ("pending", "開示書類の財務系列は準備中です（抽出を依頼済み）。"
                "この情報は不足として明示し、推測で補わないでください。"),
    ("unsupported", "対応できない会計基準のため取得できません。"
                    "この情報は不足として明示し、推測で補わないでください。"),
    ("unavailable", "解析用DBへ接続できないため取得できません。"
                    "この情報は不足として明示し、推測で補わないでください。"),
])
def test_append_edinet_not_ready_marks_missing(status, text):
    def fake(code, **kwargs):
        return {"status": status, "stock_code": code,
                "text": text, "reason": text}
    ctx = _require_append()(
        BASE_CONTEXT, CODE,
        jgb_fetcher=_jgb_ok(), edinet_fetcher=fake)
    # 取れなかった理由と不足明示が文脈に入り、国債の値は残る
    assert text in ctx
    _assert_missing(ctx, "財務系列")
    assert "1.234" in ctx


def test_append_edinet_stale_keeps_cached_text_with_note():
    stale_text = ("開示書類の財務系列は更新中です。以下は更新前の"
                  "キャッシュです。最新分は不足として明示し、"
                  "推測で補わないでください。\n\n" + EDINET_TEXT)

    def fake(code, **kwargs):
        return {"status": "stale", "stock_code": code,
                "text": stale_text, "reason": "待ち時間が切れました"}
    ctx = _require_append()(
        BASE_CONTEXT, CODE,
        jgb_fetcher=_jgb_ok(), edinet_fetcher=fake)
    assert stale_text in ctx


def test_append_edinet_exception_marks_missing_and_keeps_jgb():
    def boom(code, **kwargs):
        raise RuntimeError("想定外の失敗")
    ctx = _require_append()(
        BASE_CONTEXT, CODE,
        jgb_fetcher=_jgb_ok(), edinet_fetcher=boom)
    _assert_missing(ctx, "財務系列")
    assert EDINET_TEXT not in ctx
    assert "1.234" in ctx


def test_append_both_failures_still_returns_context():
    def boom_jgb(*args, **kwargs):
        raise RuntimeError("失敗")
    def boom_edinet(code, **kwargs):
        raise RuntimeError("失敗")
    ctx = _require_append()(
        BASE_CONTEXT, CODE,
        jgb_fetcher=boom_jgb, edinet_fetcher=boom_edinet)
    assert ctx.startswith(BASE_CONTEXT)
    _assert_missing(ctx, "日本国債10年利回り")
    _assert_missing(ctx, "財務系列")


def test_append_jgb_timeout_marks_missing_without_waiting():
    def slow(*args, **kwargs):
        time.sleep(1.0)
        return _jgb_ok()()
    started = time.monotonic()
    ctx = _require_append()(
        BASE_CONTEXT, CODE, jgb_fetcher=slow,
        edinet_fetcher=_edinet_ok(), timeout_seconds=0.1)
    elapsed = time.monotonic() - started
    assert elapsed < 0.8, f"上限を超えて待ちました: {elapsed:.2f}秒"
    _assert_missing(ctx, "日本国債10年利回り")
    assert any(w in ctx for w in ("上限", "時間", "タイムアウト")), ctx
    assert EDINET_TEXT in ctx


def test_append_edinet_timeout_marks_missing_without_waiting():
    def slow(code, **kwargs):
        time.sleep(1.0)
        return _edinet_ok()(code)
    started = time.monotonic()
    ctx = _require_append()(
        BASE_CONTEXT, CODE, jgb_fetcher=_jgb_ok(),
        edinet_fetcher=slow, timeout_seconds=0.1)
    elapsed = time.monotonic() - started
    assert elapsed < 0.8, f"上限を超えて待ちました: {elapsed:.2f}秒"
    _assert_missing(ctx, "財務系列")
    assert any(w in ctx for w in ("上限", "時間", "タイムアウト")), ctx
    assert "1.234" in ctx


def test_append_default_timeout_is_capped():
    param = inspect.signature(
        _require_append()).parameters.get("timeout_seconds")
    assert param is not None, "timeout_seconds 引数がありません"
    assert param.default is not inspect.Parameter.empty
    assert 0 < param.default <= 10, (
        f"既定の取得上限は10秒以内にすること: {param.default}")


# ------------------------------------------------- プロンプトの指示

_NO_RESEARCH_WORDS = ("探し直さない", "調べ直さない", "再取得しない",
                      "探し直す必要", "改めて調べない", "調べ直す必要")


def _assert_use_context_instruction(text):
    assert "文脈" in text, text
    assert any(w in text for w in _NO_RESEARCH_WORDS), (
        f"文脈の数値を探し直さない指示がありません: {text}")
    assert "不足" in text, text


def test_non_phased_prompt_tells_to_use_context_values():
    msgs = build_messages("スキルマーカー", "文脈マーカー", "要望マーカー")
    _assert_use_context_instruction(msgs[0]["content"])


def test_tool_guidance_limits_search_to_missing_and_qualitative():
    _assert_use_context_instruction(TOOL_CARD_GUIDANCE)
    assert "だけ" in TOOL_CARD_GUIDANCE, TOOL_CARD_GUIDANCE
    assert "定性" in TOOL_CARD_GUIDANCE, (
        f"Web検索を定性情報に絞る指示がありません: {TOOL_CARD_GUIDANCE}")
    # 旧来の無条件な取得指示は残さない（文脈にある数値まで
    # ツールで取り直させないため）
    assert "必要なときは、推測せず get_jgb_10y_yield" \
        not in TOOL_CARD_GUIDANCE
    assert "必要なときは、推測せず get_edinet_financial_series" \
        not in TOOL_CARD_GUIDANCE


@pytest.mark.parametrize("phase,kwargs", [
    ("collecting", {}),
    ("collecting", {"tools_enabled": False}),
    ("calculating", {"collected": "収集マーカー"}),
    ("writing", {"collected": "収集マーカー",
                 "calculation_text": "計算マーカー"}),
])
def test_phased_prompt_tells_to_use_context_values(phase, kwargs):
    msgs = build_phase_messages(
        phase, "スキルマーカー", "文脈マーカー", "要望マーカー", **kwargs)
    whole = msgs[0]["content"] + "\n" + msgs[1]["content"]
    _assert_use_context_instruction(whole)


def test_tools_remain_available():
    # ツール自体は残す（不足分・最新値の確認用）。回帰ガード。
    names = {t["function"]["name"] for t in TOOL_DEFINITIONS}
    assert {"web_search", "web_fetch", "get_jgb_10y_yield",
            "get_edinet_financial_series"} <= names


# ------------------------------------------------- 相談作成時の文脈

def _seed_consultation_prereqs(client, db):
    seed_stock_holding(db, code=CODE)
    seed_settings(db)
    conn = db.execute(
        "INSERT INTO ai_connections(name, endpoint, model)"
        " VALUES ('テスト接続', 'https://ai.example.test/v1', 'm1')"
        " RETURNING id").fetchone()
    skill = db.execute(
        "INSERT INTO ai_skills(markdown) VALUES (%s) RETURNING id",
        ("---\nname: s\ndescription: d\n---\n\nスキル本文\n",)).fetchone()
    db.commit()
    return skill["id"], conn["id"]


def _patch_fetchers(monkeypatch, jgb, edinet):
    # 差し替え境界は ai_context に import された取得関数の2名。
    monkeypatch.setattr(
        ai_context, "fetch_latest_jgb_10y_yield", jgb, raising=False)
    monkeypatch.setattr(
        ai_context, "fetch_financial_series", edinet, raising=False)
    # 背景実行は止め、保存された文脈だけを確かめる。
    import app.routes.ai_consultations as routes
    monkeypatch.setattr(routes, "run_consultation", lambda cid: None)


def test_consultation_creation_stores_context_with_values(
        client, db, monkeypatch):
    _patch_fetchers(monkeypatch, _jgb_ok(), _edinet_ok())
    skill_id, connection_id = _seed_consultation_prereqs(client, db)
    r = client.post("/api/v1/ai-consultations", json={
        "code": CODE, "skill_id": skill_id,
        "connection_id": connection_id, "request": ""})
    assert r.status_code in (200, 201), r.text
    ctx = r.json()["context"]
    # 既存の文脈（現在値・配当）に加えて数値が控えに残る
    assert "現在値" in ctx and "1株配当（会社予想）" in ctx
    assert "日本国債10年利回り" in ctx and "1.234" in ctx
    assert "2026-12-10" in ctx and "財務省" in ctx
    assert EDINET_TEXT in ctx


def test_consultation_creation_survives_fetch_failures(
        client, db, monkeypatch):
    def boom_jgb(*args, **kwargs):
        raise RuntimeError("失敗")
    def boom_edinet(code, **kwargs):
        raise RuntimeError("失敗")
    _patch_fetchers(monkeypatch, boom_jgb, boom_edinet)
    skill_id, connection_id = _seed_consultation_prereqs(client, db)
    r = client.post("/api/v1/ai-consultations", json={
        "code": CODE, "skill_id": skill_id,
        "connection_id": connection_id, "request": ""})
    # 文脈の組み立て失敗で相談を落とさない
    assert r.status_code in (200, 201), r.text
    ctx = r.json()["context"]
    assert "現在値" in ctx
    _assert_missing(ctx, "日本国債10年利回り")
    _assert_missing(ctx, "財務系列")
