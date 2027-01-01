"""Issue #838: 投資信託の説明文を「？」へ移す（案B）。

仕様（ろじさん決定）:
- 配置は案B（見出しと「？」の横並び行。既存のヘルプ付き
  フレックス行 `.pagehead` を節見出し h2 にも使う形）。
  案A（見出しの中に「？」を置く形）は見栄えが良くないため
  不採用。
- 文言は現行のまま移し、吹き出し内は句点の区切りで改行する
  （3文を1文ずつ行に。改行は文字列に直接書く）。
- 「？」は既存部品（help_tip／共有ツールチップ）そのままで、
  新しい部品は作らない。常時表示の説明文は置かない。
- 今回は投資信託のみで、他画面は対象外。
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

TIP = (
    "非上場の一般投資信託です。\n"
    "基準価額は自動取得せず、手入力かCSV取り込みで更新します。\n"
    "基準価額と平均取得額は1万口あたりの金額、"
    "分配金は毎月分配される額です。"
)
ONE_LINE = TIP.replace("\n", "")


def test_trust_heading_is_pagehead_row_with_help(client, db):
    r = client.get("/")
    assert r.status_code == 200, r.text
    html = r.text
    # 案B: 見出し h2 と「？」が横並び行（.pagehead）に入る。
    # 案A（h2 の中に「？」）ではない。
    row = re.search(
        r"<div class=\"pagehead\">\s*<h2>投資信託</h2>\s*"
        r"<span class=\"help tip-right\" tabindex=\"0\" "
        r"data-tip=\"([^\"]*)\" aria-describedby=\"tooltip-popover\">"
        r"\?</span>\s*</div>",
        html,
    )
    assert row, "投資信託の見出しと「？」の横並び行が見つからない"
    # 文言は現行のまま、句点の区切りで改行する
    assert row.group(1) == TIP
    assert "<h2>投資信託 <span" not in html
    # 常時表示の説明文（1行の注記）は無い
    assert ONE_LINE not in html
    assert f"<div class=\"note\">{ONE_LINE}</div>" not in html
    # 見出し行の次はボタン行（説明文1行分が消えて上がる）
    after = html[row.end():]
    assert after.lstrip().startswith("<div class=\"action-row-10\">")
    assert "投資信託の追加" in after
    assert "投資信託のインポート" in after


def test_pagehead_css_covers_h2():
    css = (REPO_ROOT / "web" / "app" / "static" / "app.css").read_text(
        encoding="utf-8")
    # .pagehead は h1 用だったため、h2 でも見出しの余白を
    # 消して横並び行の余白（20px 0 8px）にそろえる
    assert re.search(
        r"\.pagehead h1,\s*\.pagehead h2,\s*\.pagehead h3\s*\{\s*margin:\s*0;",
        css,
    ), ".pagehead の h2 の余白手当てが無い"


def test_holdings_screen_spec_follows_help_placement():
    doc = (REPO_ROOT / "docs" / "screens" / "stock-list.md").read_text(
        encoding="utf-8")
    assert "投資信託の見出しの横の「？」" in doc
    assert "表の見出しの下に" not in doc
