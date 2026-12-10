"""Issue #395: ai_tool_results モジュールと ai_tools 追加経路の単体テスト。

対象テスト（test_ai_tool_results_395.py）が相談フロー経由で確認する
契約のうち、純粋関数（カード整形・チャンク分割）と、従来互換の
web_fetch ラッパー、タイトル抽出の代替経路、取得時のエラー経路を
直接確認する。実ネットワーク・実時刻には依存しない。
"""
import types

import pytest

import app.core.ai_tools as ai_tools
from app.core.ai_tool_results import format_card, format_chunk, get_result
from app.core.ai_tool_results import save_result


# ------------------------------------------------------------ card / chunk

def test_format_card_without_title_omits_title_line():
    card = format_card(7, "https://example.test/a", "", "あ" * 800)
    assert "result_id: 7" in card
    assert "タイトル" not in card
    assert "800字" in card
    assert len(card) <= 1500


def test_format_chunk_merges_short_remainder_into_final_chunk():
    row = {"id": 3, "content": "x" * 4100}
    chunk = format_chunk(row, 0)
    assert chunk.endswith("（続きはありません。これで終了です (end)）")
    assert "x" * 4100 in chunk


def test_format_chunk_middle_and_offset_clamp():
    row = {"id": 3, "content": "y" * 9000}
    middle = format_chunk(row, 4000)
    assert "next_offset: 8000" in middle
    clamped = format_chunk(row, 99999)
    assert "offset: 9000" in clamped
    assert "続きはありません" in clamped


# ------------------------------------------------------------ save / get

def test_save_and_get_result_scoped_by_consultation(db):
    cur = db.execute(
        "INSERT INTO ai_consultations (code, status)"
        " VALUES ('9999', 'succeeded') RETURNING id")
    cid = cur.fetchone()["id"]
    db.commit()
    try:
        rid = save_result(cid, "https://example.test/a", "題", "本文です")
        row = get_result(cid, rid)
        assert row["content"] == "本文です"
        assert get_result(cid + 100000, rid) is None
        assert get_result(cid, rid + 100000) is None
    finally:
        db.execute("DELETE FROM ai_consultations WHERE id = %s", (cid,))
        db.commit()
    assert get_result(cid, rid) is None  # CASCADE で消えている


# ------------------------------------------------------------ title

def test_extract_title_falls_back_to_html_title(monkeypatch):
    def _boom(html):
        raise RuntimeError("no metadata")

    monkeypatch.setattr(ai_tools.trafilatura, "extract_metadata", _boom)
    html = "<html><head><title> 題名テスト </title></head><body></body></html>"
    assert ai_tools._extract_title(html, "https://example.test/") == "題名テスト"
    assert ai_tools._extract_title("<p>題なし</p>", "https://e.test/") == ""


def test_extract_text_falls_back_to_tag_stripped_text(monkeypatch):
    monkeypatch.setattr(ai_tools.trafilatura, "extract", lambda *a, **k: None)
    text = ai_tools._extract_text("<p>代替テキストです</p>", "https://e.test/")
    assert "代替テキストです" in text


# ------------------------------------------------------------ web_fetch互換

def test_web_fetch_wrapper_truncates_long_text(monkeypatch):
    monkeypatch.setattr(
        ai_tools, "_fetch_text_and_title",
        lambda url: ("x" * 25000, "題"))
    out = ai_tools.web_fetch("https://93.184.216.34/a")
    assert len(out) <= 21000
    assert "切り取りました" in out


def test_web_fetch_wrapper_returns_short_text_as_is(monkeypatch):
    monkeypatch.setattr(
        ai_tools, "_fetch_text_and_title", lambda url: ("短い本文", ""))
    assert ai_tools.web_fetch("https://93.184.216.34/a") == "短い本文"


# ------------------------------------------------------------ fetch errors

class _FakeResponse:
    def __init__(self, status_code, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


def _install_fake_http(monkeypatch, responder):
    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, headers=None):
            return responder(url)

    fake_httpx = types.SimpleNamespace(Client=FakeClient)
    monkeypatch.setattr(ai_tools, "httpx", fake_httpx)


def test_fetch_raises_on_http_error_status(monkeypatch):
    _install_fake_http(monkeypatch, lambda url: _FakeResponse(404, "no"))
    with pytest.raises(RuntimeError, match="HTTP 404"):
        ai_tools._fetch_text_and_title("https://93.184.216.34/missing")


def test_fetch_raises_on_redirect_without_location(monkeypatch):
    _install_fake_http(monkeypatch, lambda url: _FakeResponse(302))
    with pytest.raises(RuntimeError, match="リダイレクトが多すぎます"):
        ai_tools._fetch_text_and_title("https://93.184.216.34/r")


def test_fetch_raises_on_too_many_redirects(monkeypatch):
    _install_fake_http(
        monkeypatch,
        lambda url: _FakeResponse(302, headers={"Location": "/next"}))
    with pytest.raises(RuntimeError, match="リダイレクトが多すぎます"):
        ai_tools._fetch_text_and_title("https://93.184.216.34/loop")


def test_fetch_raises_when_no_text_extracted(monkeypatch):
    _install_fake_http(
        monkeypatch, lambda url: _FakeResponse(200, "<html></html>"))
    monkeypatch.setattr(ai_tools.trafilatura, "extract", lambda *a, **k: None)
    monkeypatch.setattr(ai_tools, "_extract_text", lambda html, url: "")
    with pytest.raises(RuntimeError, match="本文を抽出できませんでした"):
        ai_tools._fetch_text_and_title("https://93.184.216.34/empty")


# ------------------------------------------------------------ execute_tool

def test_execute_tool_web_fetch_without_consultation_uses_legacy_path(
        client, monkeypatch):
    monkeypatch.setattr(
        ai_tools, "_fetch_text_and_title", lambda url: ("本文テスト", "題"))
    out = ai_tools.execute_tool(
        "web_fetch", {"url": "https://93.184.216.34/a"})
    assert out == "本文テスト"


def test_execute_tool_read_result_with_non_numeric_id(client):
    out = ai_tools.execute_tool(
        "read_result", '{"result_id": "abc"}', consultation_id=1)
    assert "エラー" in out


def test_execute_tool_read_result_with_broken_json_arguments(client):
    out = ai_tools.execute_tool(
        "read_result", "not-json", consultation_id=1)
    assert "エラー" in out


def test_execute_tool_unknown_tool_returns_error_string(client):
    out = ai_tools.execute_tool("no_such_tool", {}, consultation_id=1)
    assert "エラー" in out
    assert "不明なツール" in out
