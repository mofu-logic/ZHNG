"""Issue #415: AI相談の取得結果保存で制御文字を除去する。

背景: PDFフォールバック抽出（trafilatura）結果にNULバイトが含まれ、
ai_tool_results への保存が DataError（PostgreSQL text fields cannot
contain NUL (0x00) bytes）で失敗し、モデルにエラーが返った。

定義する振る舞い:
- 取得結果（本文・タイトル）の保存前に、NULを含む制御文字を除去し、
  保存が例外にならないこと。モデルへ返る参照カード（プレビュー）と
  read_result のチャンクにも制御文字が残らないこと。
- タブ・改行・復帰は本文に必要な空白として保持すること。
- 通常のテキスト（日本語・記号含む）は変化しないこと。
- 同種の外部由来テキストを保存する経路として、回答本文と失敗理由
  （エラー文）も、制御文字を含んでも保存でき、除去されて残ること。

除去対象は C0 制御文字（タブ・改行・復帰を除く）と DEL。C1 制御
文字も「制御文字」に含まれるため、別テストで同じ扱いを定義する。
実ネットワーク・実時刻には依存しない。
"""
import app.core.ai_consultation as ac
import app.core.ai_tools as ai_tools
from app.core.ai_tool_results import get_result, save_result

# 除去されるべき制御文字（タブ \x09・改行 \x0a・復帰 \x0d は含まない）
C0_CONTROLS = (
    "\x00\x01\x02\x03\x04\x05\x06\x07\x08"
    "\x0b\x0c\x0e\x0f\x10\x11\x12\x13\x14\x15\x16\x17"
    "\x18\x19\x1a\x1b\x1c\x1d\x1e\x1f\x7f"
)
C1_CONTROLS = "".join(chr(c) for c in range(0x80, 0xA0))


def _make_consultation(db):
    row = db.execute(
        "INSERT INTO ai_consultations (code, status)"
        " VALUES ('9999', 'running') RETURNING id").fetchone()
    db.commit()
    return row["id"]


def _assert_no_controls(text, controls=C0_CONTROLS):
    remaining = [hex(ord(ch)) for ch in text if ch in controls]
    assert not remaining, f"制御文字が残っています: {remaining} / {text!r}"


# ------------------------------------------------------------ 取得結果の保存

def test_save_result_strips_control_chars_from_content_and_title(db):
    cid = _make_consultation(db)
    content = "前" + C0_CONTROLS + "中\x00後"
    title = "題\x00名\x01\x1b\x7fです"
    # NUL を含んでも保存で例外にならないこと（現行は DataError）
    rid = save_result(cid, "https://example.test/a", title, content)
    row = get_result(cid, rid)
    assert row["content"] == "前中後", repr(row["content"])
    assert row["title"] == "題名です", repr(row["title"])


def test_save_result_strips_c1_control_chars(db):
    cid = _make_consultation(db)
    rid = save_result(
        cid, "https://example.test/c1", "題",
        "前" + C1_CONTROLS + "後")
    row = get_result(cid, rid)
    assert row["content"] == "前後", repr(row["content"])


def test_save_result_keeps_tab_newline_and_carriage_return(db):
    cid = _make_consultation(db)
    content = "列1\t列2\n次の行\r\n復帰のみ\r末尾\n"
    rid = save_result(cid, "https://example.test/ws", "題", content)
    row = get_result(cid, rid)
    assert row["content"] == content, repr(row["content"])


def test_save_result_keeps_normal_text_unchanged(db):
    cid = _make_consultation(db)
    content = (
        "売上高は1,234億円（前年比+5.6%）。配当利回りは3.21%で、"
        "「増配」方針を維持。記号: !#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
        " 全角スペース　と絵文字📈、結合文字か\u3099もそのまま。")
    title = "決算短信（2026年3月期）"
    rid = save_result(cid, "https://example.test/normal", title, content)
    row = get_result(cid, rid)
    assert row["content"] == content
    assert row["title"] == title


# ------------------------------------------------------------ カード／読み出し

def test_web_fetch_card_and_stored_content_have_no_control_chars(
        db, monkeypatch):
    cid = _make_consultation(db)
    dirty = "冒頭の本文\x00です。\x01\x0b\x0c\x1b[31m赤字\x7fの続き。\n次行。"
    monkeypatch.setattr(
        ai_tools, "_fetch_text_and_title",
        lambda url: (dirty, "題\x00名"))
    card = ai_tools._run_web_fetch_saved(
        "https://example.test/dirty", cid)
    assert not card.startswith("エラー"), card
    _assert_no_controls(card)
    assert "冒頭の本文です。" in card
    assert "題名" in card

    rows = db.execute(
        "SELECT * FROM ai_tool_results WHERE consultation_id = %s",
        (cid,)).fetchall()
    assert len(rows) == 1
    _assert_no_controls(rows[0]["content"])
    assert rows[0]["content"] == "冒頭の本文です。[31m赤字の続き。\n次行。"
    assert rows[0]["title"] == "題名"

    chunk = ai_tools._run_read_result(
        {"result_id": rows[0]["id"], "offset": 0}, cid)
    assert not chunk.startswith("エラー"), chunk
    _assert_no_controls(chunk)
    assert "冒頭の本文です。" in chunk


# ------------------------------------------------------------ 回答本文・失敗理由

def _make_runnable_consultation(db):
    conn = db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model)"
        " VALUES ('制御文字テスト接続', 'https://ai.example.test/v1',"
        " NULL, 'model-a') RETURNING id").fetchone()
    row = db.execute(
        "INSERT INTO ai_consultations(code, skill_markdown,"
        " connection_id, context, request, status)"
        " VALUES ('9999', 'スキル本文', %s, '文脈', '', 'running')"
        " RETURNING id", (conn["id"],)).fetchone()
    db.commit()
    return row["id"]


def _stored_consultation(db, cid):
    return db.execute(
        "SELECT * FROM ai_consultations WHERE id = %s",
        (cid,)).fetchone()


def test_answer_with_control_chars_is_saved_stripped(db, monkeypatch):
    cid = _make_runnable_consultation(db)
    answer = "結論\x00です。\x01\x07\n- 根拠\t表\x0cのとおり\x7f。"
    monkeypatch.setattr(
        ac, "_post_chat",
        lambda connection, messages, tools=None, timeout=None, is_cancelled=None: {
            "choices": [{"message": {"content": answer}}]})
    ac.run_consultation(cid)
    done = _stored_consultation(db, cid)
    assert done["status"] == "succeeded", done
    assert done["answer"] == "結論です。\n- 根拠\t表のとおり。", \
        repr(done["answer"])


def test_failure_reason_with_control_chars_is_saved_stripped(
        db, monkeypatch):
    cid = _make_runnable_consultation(db)

    def _boom(connection, messages, tools=None, timeout=None,
              is_cancelled=None):
        raise RuntimeError("外部エラー\x00の理由\x01\x1bです")

    monkeypatch.setattr(ac, "_post_chat", _boom)
    ac.run_consultation(cid)
    done = _stored_consultation(db, cid)
    assert done["status"] == "failed", done
    _assert_no_controls(done["error"] or "")
    assert "外部エラーの理由です" in done["error"]
