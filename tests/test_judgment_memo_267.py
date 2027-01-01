"""Issue #267 PR-5: 判断メモの表示の統一（判断6）.

仕様（期待する振る舞い）:

- 判断メモは共通部品 memo_tip（省略＋ホバーで全文ポップ
  アップ）に統一し, 表の行は1行に収める（Issue #267 本文の
  判断6, Issue #260 のコメント「判断6：判断メモの表示」が正.
  表の行はその行のサマリで, 全文はポップアップや編集で
  見られればよい, という考え方）.
- 保有株一覧の判断メモだけが全文を折り返して表示していた
  （dashboard_rows.html の class="memo" セル）. 他のメモ
  （売買履歴・購入候補・優待メモ）はすでに memo_tip を
  使っている.
- 判断メモ専用だった .memo の CSS は, 使用箇所が無くなる
  ため除去する（デッドコードを持たない）.

流儀は tests/test_delete_flow_267.py（静的照合＋描画確認）
に合わせる.
"""
import re
from pathlib import Path

from conftest import seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
APP_CSS = REPO_ROOT / "web" / "app" / "static" / "app.css"

LONG_NOTE = "配当と優待の両方が厚く長期で持ちたい銘柄です"  # 21 chars


def test_dashboard_rows_use_memo_tip_for_judgment_note():
    text = (TEMPLATES_DIR / "dashboard_rows.html").read_text(encoding="utf-8")
    assert "memo_tip(i.judgment_note)" in text, (
        "保有株一覧の判断メモが共通部品 memo_tip を使っていません"
    )
    assert 'class="memo"' not in text, (
        "判断メモのセルに旧来の全文表示（class=\"memo\"）が残っています"
    )


def test_memo_css_rule_removed():
    css = APP_CSS.read_text(encoding="utf-8")
    assert not re.search(r"\.memo\s*\{", css), (
        "app.css に使用箇所の無い .memo ルールが残っています"
        "（.memo-tip は別ルールとして残ります）"
    )
    assert ".memo-tip" in css, ".memo-tip のルールまで消えています"


def _seed(db):
    seed_settings(db)
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES"
        " ('1111', 'アルファ工業', '東証')"
    )
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('1111', '特定', 'A証券', 800, 100)"
    )
    db.execute(
        "INSERT INTO stock_judgments(code, judgment_note) VALUES"
        " ('1111', %s)",
        (LONG_NOTE,),
    )
    db.commit()


def test_rendered_judgment_note_is_truncated_with_tip(client, db):
    _seed(db)
    r = client.get("/stocks/holdings/rows")
    assert r.status_code == 200, r.text
    html = r.text
    assert 'class="memo-tip"' in html, (
        "描画された判断メモが memo-tip の形になっていません"
    )
    assert f'data-tip="{LONG_NOTE}"' in html, (
        "全文がホバーの data-tip に入っていません"
    )
    assert f"<td class=\"memo\">{LONG_NOTE}</td>" not in html, (
        "判断メモが全文のまま表示されています"
    )


def test_tooltip_wiring_is_delegated_for_replaced_rows():
    # 保有株一覧はフィルタ／ソートで tbody を差し替えるため,
    # ツールチップの結線は読み込み時点の要素への直接付与では
    # なく, document への委譲でなければならない（差し替え後の
    # 行でもホバーで全文が出ること）.
    base = (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")
    assert "document.addEventListener('mouseover'" in base, (
        "ツールチップが document への委譲になっていません"
        "（部分更新後の行で全文ポップアップが出ません）"
    )
    assert "closest('.help, .memo-tip')" in base, (
        "委譲先で .memo-tip を引く形になっていません"
    )
    assert "querySelectorAll('.memo-tip').forEach" not in base, (
        "読み込み時点の要素への直接結線が残っています"
    )
