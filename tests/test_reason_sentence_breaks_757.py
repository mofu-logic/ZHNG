"""AIスクリーニング「理由」ポップアップの句点改行（#757）の仕様テスト。

仕様（合意済み、B案）:
- 理由ポップアップ（600px）の表示だけ、句点「。」ごとに改行する。
  1文が長い場合はその中で自然に折り返す。表のセル
  （先頭20字＋「…」）と理由そのものの内容は変えない。
- 対象はAIスクリーニングの理由だけ。判断メモ等の軽量なメモ
  （300px）には波及させず、共通マクロ memo_tip の既定では
  改行しない（明示指定したときだけ変換する）。
- サーバ描画（ai_screening_rows.html）と実行中の動的更新
  （ai_screening.html の setReasonCell）の両方に同じ変換が効く。
  動的更新側の実ブラウザ確認は
  tests_e2e/test_reason_sentence_breaks_757.py で固定する。
- もともと改行が入っている場合は残して二重に増やさない
  （変換を2回かけても同じ）。末尾の句点の後には入れない。
- 句点の後に閉じ括弧・引用符が続く場合は、その後ろで改行する。
  ただし「。」と…」のように助詞で文が続く場合は改行しない。
"""
import re
from pathlib import Path

import pytest

from app.formatting import break_sentences
from app.templating import templates

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "web" / "app" / "templates"


def _read(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("text, expected", [
    # 基本：文ごとに改行し、末尾の句点の後には入れない。
    ("割安です。配当も安定しています。次も見ます。",
     "割安です。\n配当も安定しています。\n次も見ます。"),
    # 句点が無い／末尾だけなら変えない。
    ("割安で配当も安定しています", "割安で配当も安定しています"),
    ("割安です。", "割安です。"),
    ("", ""),
    # もともとの改行は残し、二重に増やさない（空行もそのまま）。
    ("一文目です。\n二文目です。三文目です。",
     "一文目です。\n二文目です。\n三文目です。"),
    ("一文目です。\n\n二文目です。",
     "一文目です。\n\n二文目です。"),
    ("一文目です。 \n二文目です。",
     "一文目です。 \n二文目です。"),
    # 閉じ括弧・引用符が続く場合は、その後ろで改行する。
    ("「割安です。」次に配当です。終わりです。",
     "「割安です。」\n次に配当です。\n終わりです。"),
    ("（注記です。）次に配当です。終わりです。",
     "（注記です。）\n次に配当です。\n終わりです。"),
    ("『割安です。』次に配当です。終わりです。",
     "『割安です。』\n次に配当です。\n終わりです。"),
    # 閉じ括弧の後に助詞で文が続く場合は改行しない。
    ("「割安です。」と評価しました。次です。",
     "「割安です。」と評価しました。\n次です。"),
    ("「割安です。」の評価です。次です。",
     "「割安です。」の評価です。\n次です。"),
    # 末尾が句点＋閉じ括弧でも改行を足さない。
    ("評価は「割安です。」", "評価は「割安です。」"),
    # 句点の後の空白は改行に置き換える（行頭に空白を残さない）。
    ("一文目です。 二文目です。", "一文目です。\n二文目です。"),
    ("一文目です。　二文目です。", "一文目です。\n二文目です。"),
    # 連続する句点はまとめて扱い、間には入れない。
    ("本当です。。次です。", "本当です。。\n次です。"),
    # 読点では改行しない（B案）。
    ("割安で、配当も安定し、財務も健全です。次です。",
     "割安で、配当も安定し、財務も健全です。\n次です。"),
])
def test_break_sentences_rule(text, expected):
    assert break_sentences(text) == expected


def test_break_sentences_none_and_idempotent():
    assert break_sentences(None) == ""
    text = "割安です。「配当も安定です。」と評価しました。次も見ます。"
    once = break_sentences(text)
    assert break_sentences(once) == once


def _render_rows(reason):
    row = {
        "code": "0000", "name": "見本", "category": "保有銘柄",
        "policy": None, "industry": None, "close_price": None,
        "dividend_yield": None, "benefit_yield": None, "per": None,
        "pbr": None, "equity_ratio": None, "market_cap_m": None,
        "benefit_status": None, "benefit_record_months": None,
        "score": 80, "reason": reason,
    }
    return templates.env.get_template("ai_screening_rows.html").render(
        rows=[row])


def test_server_rendering_breaks_only_popup_text():
    reason = ("割安で配当も安定しています。財務も健全で、"
              "増配の余地があります。次も見ます。")
    html = _render_rows(reason)
    # ポップアップ（data-tip）だけ句点で改行される。
    assert 'data-tip="割安で配当も安定しています。\n財務も健全で、' in html
    assert "増配の余地があります。\n次も見ます。" in html
    # 表のセルは先頭20字＋「…」のまま（改行を入れない）。
    assert ">" + reason[:20] + "…</span>" in html


def test_server_rendering_short_reason_unchanged():
    # 20字以下はポップアップにならず、そのまま出る（対象外）。
    html = _render_rows("割安です。次も見ます。")
    assert "data-tip" not in html
    assert "割安です。次も見ます。" in html


def test_memo_tip_default_does_not_break():
    src = _read("_macros.html")
    assert "macro memo_tip(text, wide=false, sentence_breaks=false)" in src
    # 変換は明示指定のときだけ data-tip に効く。
    assert "text|sentence_breaks if sentence_breaks else text" in src


def test_sentence_breaks_only_for_reason_and_catalog_sample():
    # 軽量なメモへ波及させない：指定するのは理由セルと
    # 部品見本の理由の見本だけ。
    users = {
        p.name
        for p in TEMPLATES.glob("*.html")
        if "sentence_breaks=true" in p.read_text(encoding="utf-8")
    }
    assert users == {"ai_screening_rows.html", "component_catalog.html"}, users
    assert "memo_tip(r.reason, wide=true, sentence_breaks=true)" in _read(
        "ai_screening_rows.html")


def test_dynamic_update_uses_same_rule():
    src = _read("ai_screening.html")
    # 動的更新も data-tip だけ変換し、セルの省略表示は元の理由から作る。
    assert "span.dataset.tip = breakSentences(reason);" in src
    assert "span.textContent = reason.slice(0, 20) + '…';" in src
    # Python側と同じ規則の部品（句点・閉じ括弧・助詞・既存改行）。
    assert "function breakSentences(text)" in src
    assert "offset + m.length === whole.length" in src
    for token in ("。+", "」』）)】〕〉》", "とはがをにでもやの、"):
        assert token in src, token


def test_catalog_sample_shows_sentence_breaks(client, db):
    page = client.get("/component-catalog").text
    wide = re.search(
        r'class="memo-tip memo-tip-wide"[^>]*data-tip="([^"]*)"', page)
    assert wide, "部品見本に600px用の見本がありません"
    assert "。\n" in wide.group(1), (
        "部品見本の理由の見本で句点改行が分かる形になっていません"
    )
    # 軽量なメモの見本（300px側）は改行変換なしのまま残る。
    assert 'class="memo-tip"' in page
