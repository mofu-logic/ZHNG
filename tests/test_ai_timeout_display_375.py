"""Issue #375: AIモデル接続のタイムアウト表示（設定画面）。

仕様:
1. 設定画面（GET /settings）の「AIモデル接続」一覧表に
   「タイムアウト（秒）」の列があり、登録済みの各接続の
   ``timeout_seconds`` の値がその接続の行に表示される。
2. AIモデル接続の追加・編集ダイアログの「タイムアウト（秒）」欄に、
   入力範囲の上限が分かる注記がある。範囲は10〜3600秒で、最大は
   1時間（3600秒）であることが利用者に伝わる文言であること
   （例: 「10〜3600秒（最大1時間）」）。

既存の ``tests/test_ai_settings.py`` / ``tests/test_ai_connection_timeout.py``
と同様に、接続の登録はテスト用エンドポイント・偽キーで行い、
実時刻・実ネットワークには依存しない。

Red の確認（想定）: 現行の ``web/app/templates/settings.html`` では
一覧表の見出しは「接続名／エンドポイント／APIキー／使用モデル」のみで
タイムアウト列が無く、値も行のセルとしては表示されない（編集ボタンの
data 属性にのみ入っている）。ダイアログのタイムアウト欄にも範囲の
注記が無い。したがって本ファイルのテストは、列見出し・行の値・
注記の不在を理由に失敗する想定。セットアップ由来のエラー
（DB 接続等）では失敗しないこと。
"""

import re
from html.parser import HTMLParser

import pytest

CONN_URL = "/api/v1/ai-connections"

ENDPOINT = "https://ai.example.test/v1"
SECRET_KEY = "test-only-fake-key-1111"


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


def _create_connection(client, **overrides):
    payload = {
        "name": "テスト接続",
        "endpoint": ENDPOINT,
        "api_key": SECRET_KEY,
        "model": "model-a",
    }
    payload.update(overrides)
    return client.post(CONN_URL, json=payload)


class _AiConnectionsTableParser(HTMLParser):
    """id="ai-connections" の表だけを読み、見出しと行（セル文字列）を集める。

    編集ボタンの data-* 属性など、セル本文ではない場所に入っている値は
    集めない（一覧の「表示」を検証するため）。
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.headers = []
        self.rows = []
        self._in_table = False
        self._in_thead = False
        self._in_tbody = False
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == "table" and attr.get("id") == "ai-connections":
            self._in_table = True
        elif self._in_table and tag == "thead":
            self._in_thead = True
        elif self._in_table and tag == "tbody":
            self._in_tbody = True
        elif self._in_table and self._in_tbody and tag == "tr":
            self._row = []
        elif self._in_table and tag in ("th", "td"):
            self._cell = []

    def handle_endtag(self, tag):
        if tag == "table" and self._in_table:
            self._in_table = False
            self._in_thead = False
            self._in_tbody = False
        elif tag == "thead":
            self._in_thead = False
        elif tag == "tbody":
            self._in_tbody = False
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None
        elif tag in ("th", "td") and self._cell is not None:
            text = "".join(self._cell).strip()
            if self._in_thead and tag == "th":
                self.headers.append(text)
            elif self._row is not None and tag == "td":
                self._row.append(text)
            self._cell = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def _ai_connections_table(page):
    parser = _AiConnectionsTableParser()
    parser.feed(page)
    assert parser.headers or parser.rows, (
        "設定画面に id=ai-connections の AIモデル接続一覧表が"
        "見つかりません"
    )
    return parser.headers, parser.rows


def _row_for(rows, name):
    for row in rows:
        if row and row[0] == name:
            return row
    raise AssertionError(
        f"AIモデル接続一覧に接続名 {name!r} の行がありません: {rows!r}"
    )


def _timeout_cell_texts(row):
    """行のセルのうちタイムアウト値らしいものの正規化した文字列。

    「123」「123秒」「123 秒」のような表示ゆれは許容し、数値部分だけを
    取り出して返す。
    """
    values = []
    for cell in row:
        m = re.fullmatch(r"(\d+)\s*秒?", cell)
        if m:
            values.append(m.group(1))
    return values


def _settings_page(ai_client):
    r = ai_client.get("/settings?tab=ai")
    assert r.status_code == 200, r.text
    return r.text


# --------------------------------------- 1. 一覧表のタイムアウト列と値


def test_settings_page_ai_connections_table_has_timeout_column(
    ai_client, db
):
    created = _create_connection(ai_client, timeout_seconds=123)
    assert created.status_code == 201, created.text

    headers, _rows = _ai_connections_table(_settings_page(ai_client))
    assert "タイムアウト（秒）" in headers, (
        "AIモデル接続一覧表に「タイムアウト（秒）」の列見出しが"
        f"ありません: {headers!r}"
    )


def test_settings_page_shows_each_connections_timeout_in_its_row(
    ai_client, db
):
    first = _create_connection(ai_client, timeout_seconds=123)
    assert first.status_code == 201, first.text
    second = _create_connection(
        ai_client, name="別の接続", timeout_seconds=2345
    )
    assert second.status_code == 201, second.text

    _headers, rows = _ai_connections_table(_settings_page(ai_client))

    first_row = _row_for(rows, "テスト接続")
    assert "123" in _timeout_cell_texts(first_row), (
        "「テスト接続」の行に timeout_seconds=123 がセルとして"
        f"表示されていません: {first_row!r}"
    )
    assert "2345" not in _timeout_cell_texts(first_row), (
        "「テスト接続」の行に別の接続のタイムアウトが"
        f"表示されています: {first_row!r}"
    )

    second_row = _row_for(rows, "別の接続")
    assert "2345" in _timeout_cell_texts(second_row), (
        "「別の接続」の行に timeout_seconds=2345 がセルとして"
        f"表示されていません: {second_row!r}"
    )


def test_settings_page_shows_default_timeout_600_in_row(ai_client, db):
    # timeout_seconds を省略して登録した接続（既定値600）も、
    # その値が一覧の行に表示されること。
    created = _create_connection(ai_client)
    assert created.status_code == 201, created.text
    assert created.json()["timeout_seconds"] == 600, created.text

    _headers, rows = _ai_connections_table(_settings_page(ai_client))
    row = _row_for(rows, "テスト接続")
    assert "600" in _timeout_cell_texts(row), (
        "既定値の接続の行に timeout_seconds=600 がセルとして"
        f"表示されていません: {row!r}"
    )


# --------------------------------- 2. ダイアログのタイムアウト範囲注記


def _ai_conn_form_text(page):
    """追加・編集ダイアログ（id="ai-conn-form"）の表示テキストを取り出す。

    input の min/max 属性のような属性値は表示文言ではないため、
    タグを取り除いたテキストだけを対象にする。
    """
    m = re.search(
        r'<form[^>]*id="ai-conn-form"[^>]*>(.*?)</form>',
        page,
        re.S,
    )
    assert m, "設定画面に AIモデル接続ダイアログ（ai-conn-form）がありません"
    return re.sub(r"<[^>]+>", " ", m.group(1))


def test_ai_connection_dialog_shows_timeout_range_note(ai_client, db):
    text = _ai_conn_form_text(_settings_page(ai_client))

    # 「タイムアウト（秒）」欄の近傍に注記があること。
    idx = text.find("タイムアウト")
    assert idx >= 0, "ダイアログに「タイムアウト（秒）」欄がありません"
    around = text[max(0, idx - 20): idx + 200]
    around = re.sub(r"\s+", "", around)

    assert re.search(r"10[〜～~\-−]3600秒", around), (
        "タイムアウト欄の注記に範囲「10〜3600秒」が分かる文言が"
        f"ありません: {around!r}"
    )
    assert re.search(r"最大1時間|1時間まで|上限1時間|最大で1時間", around), (
        "タイムアウト欄の注記に最大が1時間（3600秒）であることが"
        f"分かる文言がありません: {around!r}"
    )
