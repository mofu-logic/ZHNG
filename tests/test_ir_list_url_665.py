"""Issue #665: 保有株のニュースで公式IR一覧URLを保持するテスト。

仕様:
- URLの保持だけを入れる。他の改善は入れない。
- 銘柄ごとに1行の別テーブル ``ai_ir_list_urls``。列は銘柄コード
  (``code``)、公式IR一覧URL (``list_url``)、見つけた日時
  (``found_at``)、最後に取得できた日時 (``last_success_at``)、
  連続失敗回数 (``consecutive_failures``)。
- 最初は今まで通り探して見つかったURLを保存する。次回からは
  保存済みURLを先に渡す。
- URL変更時は保存済みURLの取得失敗後に探し直し、新しいURLで
  取得できた時点で置き換える。古いURLは新しいURLが確認できる
  まで消さない。
- 連続失敗の閾値は2回。1回は一時障害として扱い、2回続いたら
  探し直す。404のようにページが無いと分かる失敗は待たずに
  その場で探し直す。

振る舞いの定義（このテストで固定する）:
- 保存済みURLの取得成否はモデル任せにせず、プログラム側で先に
  取得して判定する。成功したら連続失敗回数を0に戻し、最後に
  取得できた日時を更新して、保存済みURLをモデルへ先に渡す。
- 一時障害の1回目は探し直さず、その銘柄はその回の失敗として
  記録する（連続失敗回数だけ増える）。途中で成功したら回数は
  0に戻るので、失敗が2回続いたときだけ探し直す。
- 探し直して見つかった新しいURLは、プログラム側で取得できた
  時点で初めて置き換える（見つけた日時もその時点になる）。
  新しいURLが取得できない／探し直し自体が失敗した／新しいURLが
  返らなかった場合は、古いURLを残す。
- 初回に見つかったURLも、取得を確認できたものだけ保存する。
  確認できなくても、その回の判定結果（特筆なし／発表あり）は
  従来どおり扱い、次回また探す。
- 「特筆なし」のときも一覧URLを返させる。発表が無い日が大半で、
  その日に見つけたURLを保存できないと保持が始まらないため。

実時刻・実ネットワークには依存しない。モデル呼び出し
(``ai_ir_check._run_stage1``) とページ取得
(``ai_ir_check.web_fetch``) をフェイクに差し替える。日時は
古いシード値との前後関係だけを見る。
"""
from datetime import date, datetime, timezone

import psycopg
import pytest

from app.core import ai_ir_check as ir
from conftest import seed_settings, seed_stock_holding

TODAY = date(2026, 12, 24)
OLD_URL = "https://example.co.jp/ir/news/"
NEW_URL = "https://example.co.jp/ir/announcements/"
OTHER_URL = "https://example.co.jp/other/ir/"
OLD_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _seed_connection(db):
    row = db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model,"
        " tools_enabled) VALUES ('接続A', 'http://model.invalid/v1',"
        " NULL, 'model-a', true) RETURNING id").fetchone()
    db.commit()
    return row["id"]


def _setup(db, code="9999", shares=100):
    seed_settings(db)
    seed_stock_holding(db, code=code, name="テスト銘柄", shares=shares)
    _seed_connection(db)
    _clear_saved(db)


def _require_table(db):
    row = db.execute(
        "SELECT to_regclass('public.ai_ir_list_urls') AS reg").fetchone()
    assert row["reg"] is not None, (
        "ai_ir_list_urls テーブルがありません（未実装）")
    db.commit()


def _clear_saved(db):
    _require_table(db)
    db.execute("DELETE FROM ai_ir_list_urls")
    db.commit()


def _seed_saved(db, code="9999", url=OLD_URL, failures=0):
    db.execute(
        "INSERT INTO ai_ir_list_urls(code, list_url, found_at,"
        " last_success_at, consecutive_failures)"
        " VALUES (%s, %s, %s, %s, %s)",
        (code, url, OLD_TIME, OLD_TIME, failures))
    db.commit()


def _saved_rows(db, code="9999"):
    rows = db.execute(
        "SELECT code, list_url, found_at, last_success_at,"
        " consecutive_failures FROM ai_ir_list_urls"
        " WHERE code = %s ORDER BY code", (code,)).fetchall()
    db.commit()
    return rows


def _saved(db, code="9999"):
    rows = _saved_rows(db, code)
    assert len(rows) == 1, f"保存行が1行ではありません: {rows}"
    return rows[0]


class _FakeStage1:
    """1段目モデルのフェイク。答えを順に返し、呼び出しを記録する。"""

    def __init__(self, answers, events):
        self.answers = list(answers)
        self.events = events
        self.calls = []

    def __call__(self, connection, messages):
        self.events.append(("stage1", None))
        self.calls.append(messages)
        if not self.answers:
            raise AssertionError(
                "想定外の1段目呼び出し（探し直してはいけない場面）")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def joined(self, index=0):
        return "\n".join(m["content"] for m in self.calls[index])


class _FakeFetch:
    """ページ取得のフェイク。URLごとに本文か例外を返す。"""

    def __init__(self, outcomes, events):
        self.outcomes = dict(outcomes)
        self.events = events
        self.calls = []

    def __call__(self, url):
        self.events.append(("fetch", url))
        self.calls.append(url)
        if url not in self.outcomes:
            raise AssertionError(f"想定外の取得先: {url}")
        outcome = self.outcomes[url]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _run_once(db, monkeypatch, stage1, fetch):
    monkeypatch.setattr(ir, "_run_stage1", stage1)
    monkeypatch.setattr(ir, "web_fetch", fetch)
    # 一覧URLの取得確認はルート付き境界（#739）。このテストの
    # フェイクは静的取得の成否だけを表すので、成功は "auto"、
    # 例外は描画取得でも駄目だった最終失敗としてそのまま返す。
    monkeypatch.setattr(
        ir, "web_fetch_with_fetch_route",
        lambda url, prefer_rendered=False: (fetch(url), "auto"))
    with ir.db() as conn:
        run = ir.start_ir_check(conn)
    ir.run_ir_check(run["id"], today=TODAY)
    with ir.db() as conn:
        return ir.latest_ir_check(conn)


def _http_error(status):
    # web_fetch がHTTPエラーを返すときの既存の文言形式
    return RuntimeError(f"取得できませんでした: HTTP {status}")


# ---------------------------------------------------------------- スキーマ

def test_table_has_one_row_per_stock_and_expected_columns(db):
    _require_table(db)
    _clear_saved(db)
    columns = {
        row["column_name"]: row
        for row in db.execute(
            "SELECT column_name, data_type, is_nullable, column_default"
            " FROM information_schema.columns"
            " WHERE table_name = 'ai_ir_list_urls'").fetchall()
    }
    db.commit()
    assert columns["code"]["data_type"] == "text"
    assert columns["list_url"]["data_type"] == "text"
    assert columns["list_url"]["is_nullable"] == "NO"
    assert columns["found_at"]["data_type"] == "timestamp with time zone"
    assert columns["last_success_at"]["data_type"] == (
        "timestamp with time zone")
    assert columns["consecutive_failures"]["data_type"] == "integer"
    # 連続失敗回数は省略時0
    db.execute(
        "INSERT INTO ai_ir_list_urls(code, list_url, found_at,"
        " last_success_at) VALUES ('9999', %s, %s, %s)",
        (OLD_URL, OLD_TIME, OLD_TIME))
    db.commit()
    assert _saved(db)["consecutive_failures"] == 0
    # 銘柄ごとに1行（同じコードの2行目は入らない）
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(
            "INSERT INTO ai_ir_list_urls(code, list_url, found_at,"
            " last_success_at) VALUES ('9999', %s, %s, %s)",
            (NEW_URL, OLD_TIME, OLD_TIME))
    db.rollback()


# ---------------------------------------------------------------- 初回

def test_first_run_saves_url_found_even_without_announcement(
        db, monkeypatch):
    _setup(db)
    events = []
    stage1 = _FakeStage1([f"特筆なし\n一覧URL：{OLD_URL}"], events)
    fetch = _FakeFetch({OLD_URL: "IR一覧の本文"}, events)
    latest = _run_once(db, monkeypatch, stage1, fetch)
    assert latest["status"] == "succeeded"
    assert latest["items"] == []
    # 特筆なしでも一覧URLを返させる指示になっている
    assert any(
        "特筆なし" in line and "一覧URL" in line
        for line in stage1.joined().splitlines()), stage1.joined()
    # 見つかったURLは取得を確認してから保存する
    assert fetch.calls == [OLD_URL]
    row = _saved(db)
    assert row["list_url"] == OLD_URL
    assert row["found_at"] is not None
    assert row["last_success_at"] is not None
    assert row["consecutive_failures"] == 0


def test_first_run_saves_url_and_keeps_announcement_item(db, monkeypatch):
    _setup(db)
    events = []
    stage1 = _FakeStage1([
        "インパクト：低\nサマリ：役員人事のお知らせ\n"
        f"一覧URL：{OLD_URL}\nPDF：なし"], events)
    fetch = _FakeFetch({OLD_URL: "IR一覧の本文"}, events)
    latest = _run_once(db, monkeypatch, stage1, fetch)
    assert len(latest["items"]) == 1
    assert latest["items"][0]["summary"] == "役員人事のお知らせ"
    assert _saved(db)["list_url"] == OLD_URL


def test_first_run_without_list_url_saves_nothing(db, monkeypatch):
    _setup(db)
    events = []
    stage1 = _FakeStage1(["特筆なし"], events)
    fetch = _FakeFetch({}, events)
    latest = _run_once(db, monkeypatch, stage1, fetch)
    assert latest["status"] == "succeeded"
    assert _saved_rows(db) == []


def test_first_run_unconfirmed_url_is_not_saved_but_item_kept(
        db, monkeypatch):
    _setup(db)
    events = []
    stage1 = _FakeStage1([
        "インパクト：低\nサマリ：役員人事のお知らせ\n"
        f"一覧URL：{OLD_URL}\nPDF：なし"], events)
    fetch = _FakeFetch({OLD_URL: _http_error(503)}, events)
    latest = _run_once(db, monkeypatch, stage1, fetch)
    # 取得を確認できないURLは保存しないが、その回の結果は残る
    assert fetch.calls == [OLD_URL]
    assert len(latest["items"]) == 1
    assert _saved_rows(db) == []


# ---------------------------------------------------------------- 保存済み

def test_saved_url_is_fetched_first_passed_to_model_and_resets_failures(
        db, monkeypatch):
    _setup(db)
    _seed_saved(db, failures=1)
    events = []
    # モデルが一覧URLを返し直さなくても、取得成功で確定する
    stage1 = _FakeStage1(["特筆なし"], events)
    fetch = _FakeFetch({OLD_URL: "IR一覧の本文"}, events)
    latest = _run_once(db, monkeypatch, stage1, fetch)
    assert latest["status"] == "succeeded"
    # 保存済みURLを先に取得し、それからモデルへ渡す
    assert events[0] == ("fetch", OLD_URL)
    joined = stage1.joined()
    assert OLD_URL in joined
    assert any(word in joined for word in ("保存", "まず", "先に"))
    row = _saved(db)
    assert row["list_url"] == OLD_URL
    assert row["consecutive_failures"] == 0
    assert row["found_at"] == OLD_TIME  # 見つけた日時は変わらない
    assert row["last_success_at"] > OLD_TIME


@pytest.mark.parametrize("failure", [
    _http_error(403),
    _http_error(429),
    _http_error(503),
    TimeoutError("取得がタイムアウトしました"),
])
def test_first_transient_failure_does_not_research(
        db, monkeypatch, failure):
    _setup(db)
    _seed_saved(db, failures=0)
    events = []
    stage1 = _FakeStage1([], events)
    fetch = _FakeFetch({OLD_URL: failure}, events)
    latest = _run_once(db, monkeypatch, stage1, fetch)
    # 1回目は一時障害として扱い、探し直さない
    assert stage1.calls == []
    assert len(latest["failures"]) == 1
    assert latest["failures"][0]["code"] == "9999"
    assert latest["failures"][0]["error"]
    row = _saved(db)
    assert row["list_url"] == OLD_URL
    assert row["consecutive_failures"] == 1
    assert row["found_at"] == OLD_TIME
    assert row["last_success_at"] == OLD_TIME


def test_second_consecutive_failure_researches_and_replaces(
        db, monkeypatch):
    _setup(db)
    _seed_saved(db, failures=1)
    events = []
    stage1 = _FakeStage1([f"特筆なし\n一覧URL：{NEW_URL}"], events)
    fetch = _FakeFetch(
        {OLD_URL: _http_error(503), NEW_URL: "新しいIR一覧の本文"},
        events)
    latest = _run_once(db, monkeypatch, stage1, fetch)
    assert latest["status"] == "succeeded"
    # 保存済みURLの取得失敗後に探し直し、新しいURLを取得確認する
    assert events == [
        ("fetch", OLD_URL), ("stage1", None), ("fetch", NEW_URL)]
    row = _saved(db)
    assert row["list_url"] == NEW_URL
    assert row["consecutive_failures"] == 0
    assert row["found_at"] > OLD_TIME
    assert row["last_success_at"] > OLD_TIME


def test_success_between_failures_resets_consecutive_count(
        db, monkeypatch):
    _setup(db)
    _seed_saved(db, failures=0)
    events = []
    stage1 = _FakeStage1(["特筆なし"], events)
    fetch = _FakeFetch({OLD_URL: _http_error(503)}, events)
    _run_once(db, monkeypatch, stage1, fetch)
    assert _saved(db)["consecutive_failures"] == 1
    assert stage1.calls == []
    # 成功を挟むと回数は0に戻る
    fetch.outcomes[OLD_URL] = "IR一覧の本文"
    _run_once(db, monkeypatch, stage1, fetch)
    assert _saved(db)["consecutive_failures"] == 0
    assert len(stage1.calls) == 1
    # 次の失敗はまた1回目で、探し直さない
    fetch.outcomes[OLD_URL] = _http_error(503)
    _run_once(db, monkeypatch, stage1, fetch)
    assert _saved(db)["consecutive_failures"] == 1
    assert len(stage1.calls) == 1


@pytest.mark.parametrize("status", [404, 410])
def test_missing_page_researches_immediately(db, monkeypatch, status):
    _setup(db)
    _seed_saved(db, failures=0)
    events = []
    stage1 = _FakeStage1([f"特筆なし\n一覧URL：{NEW_URL}"], events)
    fetch = _FakeFetch(
        {OLD_URL: _http_error(status), NEW_URL: "新しいIR一覧の本文"},
        events)
    latest = _run_once(db, monkeypatch, stage1, fetch)
    # ページが無いと分かる失敗は、連続失敗を待たずその場で探し直す
    assert latest["status"] == "succeeded"
    assert len(stage1.calls) == 1
    row = _saved(db)
    assert row["list_url"] == NEW_URL
    assert row["consecutive_failures"] == 0
    assert row["found_at"] > OLD_TIME


def test_unconfirmed_new_url_keeps_old_url(db, monkeypatch):
    _setup(db)
    _seed_saved(db, failures=1)
    events = []
    stage1 = _FakeStage1([f"特筆なし\n一覧URL：{NEW_URL}"], events)
    fetch = _FakeFetch(
        {OLD_URL: _http_error(503), NEW_URL: _http_error(503)}, events)
    _run_once(db, monkeypatch, stage1, fetch)
    # 新しいURLが確認できるまで古いURLは消さない
    assert fetch.calls == [OLD_URL, NEW_URL]
    row = _saved(db)
    assert row["list_url"] == OLD_URL
    assert row["consecutive_failures"] == 2
    assert row["found_at"] == OLD_TIME
    assert row["last_success_at"] == OLD_TIME


def test_research_without_new_url_keeps_old_url(db, monkeypatch):
    _setup(db)
    _seed_saved(db, failures=1)
    events = []
    stage1 = _FakeStage1(["特筆なし"], events)
    fetch = _FakeFetch({OLD_URL: _http_error(503)}, events)
    _run_once(db, monkeypatch, stage1, fetch)
    row = _saved(db)
    assert row["list_url"] == OLD_URL
    assert row["consecutive_failures"] == 2
    assert row["found_at"] == OLD_TIME


def test_research_failure_keeps_old_url(db, monkeypatch):
    _setup(db)
    _seed_saved(db, failures=0)
    events = []
    stage1 = _FakeStage1(
        [RuntimeError("APIに接続できませんでした")], events)
    fetch = _FakeFetch({OLD_URL: _http_error(404)}, events)
    latest = _run_once(db, monkeypatch, stage1, fetch)
    assert len(latest["failures"]) == 1
    row = _saved(db)
    assert row["list_url"] == OLD_URL
    assert row["consecutive_failures"] == 1
    assert row["found_at"] == OLD_TIME


# ---------------------------------------------------------------- 対象範囲

def test_stock_no_longer_held_is_not_checked_and_row_kept(
        db, monkeypatch):
    _setup(db, shares=0)
    _seed_saved(db, failures=1)
    events = []
    stage1 = _FakeStage1([], events)
    fetch = _FakeFetch({}, events)
    latest = _run_once(db, monkeypatch, stage1, fetch)
    assert latest["total_count"] == 0
    assert stage1.calls == []
    assert fetch.calls == []
    row = _saved(db)
    assert row["list_url"] == OLD_URL
    assert row["consecutive_failures"] == 1


def test_stocks_are_tracked_independently(db, monkeypatch):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A")
    seed_stock_holding(db, code="2222", name="銘柄B")
    _seed_connection(db)
    _clear_saved(db)
    _seed_saved(db, code="1111", url=OLD_URL, failures=0)
    events = []
    stage1 = _FakeStage1([f"特筆なし\n一覧URL：{OTHER_URL}"], events)
    fetch = _FakeFetch(
        {OLD_URL: _http_error(503), OTHER_URL: "IR一覧の本文"}, events)
    _run_once(db, monkeypatch, stage1, fetch)
    # 1111は一時障害1回目で探し直さず、2222だけ初回の探索をする
    assert len(stage1.calls) == 1
    assert "2222" in stage1.joined()
    row_a = _saved(db, code="1111")
    assert row_a["list_url"] == OLD_URL
    assert row_a["consecutive_failures"] == 1
    row_b = _saved(db, code="2222")
    assert row_b["list_url"] == OTHER_URL
    assert row_b["consecutive_failures"] == 0
