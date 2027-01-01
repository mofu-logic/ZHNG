"""AIスクリーニング「理由」ポップアップの600px化（#754）の仕様テスト。

仕様（合意済み、規定は #753）:
- 表内の省略テキスト用ツールチップの幅は中身の重さで決める。
  判断メモのような軽量なメモは300px、理由のような簡単な分析を
  含む重いテキストは600px。
- AIスクリーニング画面の「理由」は、サーバ描画
  （ai_screening_rows.html）と実行中の動的更新
  （ai_screening.html の setReasonCell）の両方で600pxになる。
- 共通マクロ memo_tip の既定は300pxのままで、他の画面の軽量な
  メモ（判断メモ・購入候補メモ・優待メモ・ログ等）へ波及しない。
- 部品見本のツールチップの記載と見本も規定に追随する。

実ブラウザでの幅の切り替えは
tests_e2e/test_reason_tooltip_width_754.py で固定する。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "web" / "app" / "templates"
APP_CSS = ROOT / "web" / "app" / "static" / "app.css"


def _read(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


def test_reason_cell_server_rendering_is_wide():
    src = _read("ai_screening_rows.html")
    assert "memo_tip(r.reason, wide=true, sentence_breaks=true)" in src, (
        "理由セル（サーバ描画）が600px用の形になっていません"
    )


def test_reason_cell_dynamic_update_is_wide():
    src = _read("ai_screening.html")
    assert "span.className = 'memo-tip memo-tip-wide'" in src, (
        "理由セル（動的更新）が600px用の形になっていません"
    )


def test_memo_tip_default_stays_light_and_wide_is_opt_in():
    src = _read("_macros.html")
    assert "macro memo_tip(text, wide=false, sentence_breaks=false)" in src
    assert "memo-tip{% if wide %} memo-tip-wide{% endif %}" in src, (
        "wide 指定時だけ広い形になるマクロになっていません"
    )


def test_wide_only_used_for_reason_and_catalog_sample():
    # 軽量なメモへ波及させない: memo_tip の wide（600px）を使うのは
    # 理由セルと部品見本の見本だけ。「？」の420px変種（#1004）の
    # help_tip wide とは別に数える。
    users = {
        p.name
        for p in TEMPLATES.glob("*.html")
        if re.search(r"memo_tip\([^)]*wide=true",
                     p.read_text(encoding="utf-8"), re.S)
        or "memo-tip-wide" in p.read_text(encoding="utf-8")
    }
    assert users == {
        "_macros.html",
        "ai_screening_rows.html",
        "ai_screening.html",
        "base.html",
        "component_catalog.html",
    }, users


def test_popover_widths_300_and_600():
    css = APP_CSS.read_text(encoding="utf-8")
    light = re.search(r"#tooltip-popover\.tip-memo \{([^}]*)\}", css)
    assert light and "width: 300px" in light.group(1), (
        "軽量なメモ用の300pxが残っていません"
    )
    wide = re.search(r"#tooltip-popover\.tip-memo-wide \{([^}]*)\}", css)
    assert wide and "width: 600px" in wide.group(1), (
        "重いテキスト用の600pxがありません"
    )
    # 600px側が300px側より後にあり、幅を上書きできること。
    assert light.start() < wide.start()


def test_shared_script_toggles_wide_class():
    base = _read("base.html")
    assert "classList.toggle('tip-memo-wide'" in base, (
        "共有スクリプトが600px用のクラスを切り替えていません"
    )
    assert "memo-tip-wide" in base


def test_catalog_follows_rule(client, db):
    page = client.get("/component-catalog").text
    assert "600px" in page, "部品見本の記載が600pxに追随していません"
    assert 'class="memo-tip memo-tip-wide"' in page, (
        "部品見本に600px用の見本がありません"
    )
    # 軽量なメモの見本（300px側）も残る。
    assert 'class="memo-tip"' in page
