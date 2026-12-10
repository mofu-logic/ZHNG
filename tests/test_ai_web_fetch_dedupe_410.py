"""Issue #410: AI相談の web_fetch で同一URLの再取得を重複排除する。

仕様（Issue #410 本文）:
1. web_fetch 実行前に、同一相談内で同じURLの保存済み結果
   （ai_tool_results、Issue #395 のオフロード基盤）があるか確認し、
   あれば再取得せず保存済みカードを返す。
2. URL照合は完全一致が基本（末尾スラッシュ等の揺れの扱いは
   実装判断とし、ここでは同一視するテストを書かない）。
3. 取得に失敗したURLは保存されていないため再試行可能
   （失敗は重複排除の対象外）。
4. ログでは重複排除で返したことが判別できる形にする
   （ai_tool.web_fetch への属性追加など実装判断。ここでは属性名を
   固定せず、通常取得の記録と判別できることを確認する）。
5. ツールOFF時は従来と同一の挙動（OFF時はツール自体が送られない
   ため、ここでは相談に紐づかない従来経路が重複排除の影響を
   受けないことだけを確認する。OFF時のプロンプト・tools 不送信は
   既存テスト test_ai_tool_results_395.py が担保する）。
範囲外: 相談をまたぐキャッシュ、web_search の重複排除。

フェイク境界（既存テストの流儀）: 取得そのものは
``app.core.ai_tools._fetch_text_and_title`` を monkeypatch で
差し替え、呼び出し回数と URL を記録する。保存・照合は実 DB
（ai_tool_results）に対して行う。実ネットワーク・実時刻には
依存しない。

Red の確認（想定）: 現行コードは保存済み結果の照合をしないため、
同一相談・同一URLの2回目も再取得して新しい行を保存し、ログにも
重複排除の判別材料が無いことで失敗する想定。別相談・失敗後再試行・
従来経路のテストは、過剰な重複排除を防ぐ回帰ガードとして現行でも
通る想定。セットアップ由来のエラー（DB 接続等）では失敗しないこと。
"""
import json
import re
import time

import app.core.ai_tools as ai_tools

URL = "https://story.example.test/story"
OTHER_URL = "https://story.example.test/other"
TITLE = "物語記事タイトルマーカー"
BODY = "冒頭マーカー先頭の事実。" + "本文の続きです。" * 100

# 重複排除で返したことを示す語（属性名・属性値・イベント名のいずれか）。
# 実装判断の余地を残すため、特定の属性名には固定しない。
_DEDUPE_RE = re.compile(
    r"dedup|duplicat|cache|reus|stored|saved|existing|hit"
    r"|重複|再利用|保存済み|既存",
    re.I,
)


# ------------------------------------------------------------ helpers

def _make_consultation(db):
    row = db.execute(
        "INSERT INTO ai_consultations (code, status)"
        " VALUES ('9999', 'succeeded') RETURNING id").fetchone()
    db.commit()
    return int(row["id"])


class _CountingFetch:
    """_fetch_text_and_title のフェイク。呼び出しを記録する。"""

    def __init__(self):
        self.calls = []
        self.fail_first = False

    def __call__(self, url):
        self.calls.append(str(url))
        if self.fail_first and len(self.calls) == 1:
            raise RuntimeError("取得できませんでした: HTTP 503")
        return BODY, TITLE


def _install_fetch(monkeypatch, fail_first=False):
    fetch = _CountingFetch()
    fetch.fail_first = fail_first
    monkeypatch.setattr(ai_tools, "_fetch_text_and_title", fetch)
    return fetch


def _fetch_tool(url, consultation_id):
    return ai_tools.execute_tool(
        "web_fetch", {"url": url}, consultation_id=consultation_id)


def _parse_result_id(card):
    m = re.search(r"result[_ ]?id\D{0,4}(\d+)", card, re.I)
    return int(m.group(1)) if m else None


def _saved_rows(db, consultation_id):
    return db.execute(
        "SELECT * FROM ai_tool_results WHERE consultation_id = %s"
        " ORDER BY id", (consultation_id,)).fetchall()


def _web_fetch_log_rows(db, consultation_id, count):
    """ai_tool.* の成功ログを id 順に返す（記録の遅延に少し待つ）。"""
    rows = []
    for _ in range(40):
        rows = [
            r for r in db.execute(
                "SELECT * FROM app_logs ORDER BY id").fetchall()
            if str(r["body"]).startswith("ai_tool.")
            and isinstance(r["attributes"], dict)
            and r["attributes"].get("consultation_id") == consultation_id
            and r["attributes"].get("success") in (True, "true")
        ]
        if len(rows) >= count:
            return rows
        time.sleep(0.05)
    return rows


# ------------------------------------------------------------ 重複排除

def test_second_fetch_same_url_same_consultation_reuses_saved_card(
        db, monkeypatch):
    cid = _make_consultation(db)
    fetch = _install_fetch(monkeypatch)

    first = _fetch_tool(URL, cid)
    second = _fetch_tool(URL, cid)

    # 2回目は再取得しない
    assert fetch.calls == [URL], (
        f"同一相談・同一URLの2回目で再取得しています: {fetch.calls}")
    # 保存済みカードが返る（同じ結果ID・URL・タイトル・プレビュー）
    first_id = _parse_result_id(first)
    assert first_id is not None, f"1回目のカードに結果IDがありません: {first[:300]}"
    assert _parse_result_id(second) == first_id, (
        f"2回目が保存済みカード（result_id: {first_id}）を"
        f"返していません: {second[:300]}")
    assert URL in second
    assert TITLE in second
    assert "冒頭マーカー" in second
    # 保存行は増えない
    rows = _saved_rows(db, cid)
    assert len(rows) == 1, (
        f"重複排除されず保存行が増えています: {len(rows)}行")
    assert int(rows[0]["id"]) == first_id


def test_fetch_different_url_same_consultation_still_fetches(
        db, monkeypatch):
    cid = _make_consultation(db)
    fetch = _install_fetch(monkeypatch)

    _fetch_tool(URL, cid)
    _fetch_tool(OTHER_URL, cid)

    assert fetch.calls == [URL, OTHER_URL], (
        f"別URLまで重複排除されています: {fetch.calls}")
    assert len(_saved_rows(db, cid)) == 2


def test_same_url_in_other_consultation_is_not_deduped(db, monkeypatch):
    cid1 = _make_consultation(db)
    cid2 = _make_consultation(db)
    fetch = _install_fetch(monkeypatch)

    first = _fetch_tool(URL, cid1)
    second = _fetch_tool(URL, cid2)

    # 相談をまたぐキャッシュは範囲外: 別相談では取得する
    assert fetch.calls == [URL, URL], (
        f"別相談でも重複排除されています: {fetch.calls}")
    assert _parse_result_id(second) is not None
    assert _parse_result_id(second) != _parse_result_id(first)
    assert len(_saved_rows(db, cid1)) == 1
    assert len(_saved_rows(db, cid2)) == 1


# ------------------------------------------------------------ 失敗後の再試行

def test_retry_after_fetch_failure_attempts_fetch_again(db, monkeypatch):
    cid = _make_consultation(db)
    fetch = _install_fetch(monkeypatch, fail_first=True)

    first = _fetch_tool(URL, cid)
    assert "エラー" in first, f"取得失敗がエラー文字列になっていません: {first[:300]}"
    assert _saved_rows(db, cid) == [], "失敗した取得が保存されています"

    second = _fetch_tool(URL, cid)

    # 失敗は重複排除の対象外: 再試行で取得を試み、成功すれば保存される
    assert fetch.calls == [URL, URL], (
        f"失敗後の再試行で取得を試みていません: {fetch.calls}")
    assert _parse_result_id(second) is not None, (
        f"再試行の成功でカードが返っていません: {second[:300]}")
    assert len(_saved_rows(db, cid)) == 1


# ------------------------------------------------------------ ログ判別

def test_deduped_fetch_is_distinguishable_in_log(db, monkeypatch):
    cid = _make_consultation(db)
    _install_fetch(monkeypatch)

    first = _fetch_tool(URL, cid)
    _fetch_tool(URL, cid)
    first_id = _parse_result_id(first)
    assert first_id is not None

    rows = _web_fetch_log_rows(db, cid, count=2)
    assert len(rows) >= 2, (
        "web_fetch の成功ログが2回分記録されていません"
        f"（重複排除時も記録されるはず）: {len(rows)}件")
    normal, deduped = rows[0], rows[1]
    normal_attrs = normal["attributes"]
    deduped_attrs = deduped["attributes"]

    # 通常取得の記録と判別できること。判別材料は実装判断
    # （属性追加など）のため、次をいずれか満たせばよい:
    # - イベント名が通常取得と違う、または重複排除を示す語を含む
    # - 属性名・属性値に重複排除を示す語を含む
    # - 通常取得に無い属性が付いている（属性追加）
    # - 同じ属性の値が通常取得と違い、重複排除側の値が真である
    body_differs = str(deduped["body"]) != str(normal["body"])
    marker_text = (
        str(deduped["body"]) + " "
        + json.dumps(deduped_attrs, ensure_ascii=False))
    has_marker = bool(_DEDUPE_RE.search(marker_text))
    extra_keys = set(deduped_attrs) - set(normal_attrs)
    flipped_truthy = any(
        key in normal_attrs
        and deduped_attrs[key] != normal_attrs[key]
        and deduped_attrs[key] in (True, "true")
        for key in deduped_attrs
    )
    assert body_differs or has_marker or extra_keys or flipped_truthy, (
        "重複排除で返したことがログで判別できません: "
        f"通常={normal['body']} {normal_attrs} / "
        f"2回目={deduped['body']} {deduped_attrs}")

    # 重複排除の記録は、保存済み結果を指すこと
    assert deduped_attrs.get("result_id") is not None, (
        f"重複排除のログに result_id がありません: {deduped_attrs}")
    assert int(deduped_attrs["result_id"]) == first_id, deduped_attrs
    assert deduped_attrs.get("url") == URL, deduped_attrs


# ------------------------------------------------------------ 従来経路

def test_fetch_without_consultation_keeps_legacy_behavior(
        db, monkeypatch):
    """相談に紐づかない従来経路（ツールOFF時の代替ではないが、
    保存基盤を使わない経路）は重複排除の影響を受けず、毎回取得して
    本文をそのまま返す。"""
    fetch = _install_fetch(monkeypatch)

    first = ai_tools.execute_tool("web_fetch", {"url": URL})
    second = ai_tools.execute_tool("web_fetch", {"url": URL})

    assert fetch.calls == [URL, URL], fetch.calls
    assert first == BODY
    assert second == BODY
