"""Issue #288 PR-4: 保有イベント画面の型寄せ（項目13〜15）の期待を定義する。

実装前はすべて期待した理由で失敗する（Red）ことが前提。
静的照合は既存の test_type_audit_wording_288_pr1.py /
test_empty_states_259.py 等の流儀（テンプレート／スクリプトを読み、
意味のあるフックだけを固定する）に倣い、描画結果の確認は既存の
test_holding_events_page.py のシードとフラグメント取得を使う。
絞り込み時の表示切り替えそのもの（実ブラウザ）は e2e の範囲とし、
ここでは単体で担保できる形（.note の存在・初期非表示・スクリプトの
参照と0件条件）を優先する。

仕様:
13. 件数表示（#he-count）は .filters の中から外し、表の直上の
    ツールバー行（.tbltoolbar）の左端に置く。フィルタ行の子要素は
    フィルタ項目だけにする（DESIGN.md 第6節「フィルタ」「ツールバー行」）。
14. 絞り込み結果が0件のとき「選択した条件に合う保有イベントは
    ありません。」を .note で出す（DESIGN.md 第6節「空状態」:
    表の外なら表の下に置く）。銘柄未選択時の案内
    「銘柄を選択してください。」(#he-prompt) とは別の要素とし、
    初期状態では非表示で、取得した行数が0件のときにスクリプトが
    表示を切り替える（マスタの #mf-empty／保有株一覧の #hf-empty と
    同じ流儀）。
15. holding_events_rows.html の voided 行の弱め方はインラインの
    opacity ではなく ink-faint（文字色）の表現にする
    （DESIGN.md 第6節「行ごとの背景色」: 状態で行全体を弱める
    場合は ink-faint とする）。既存の ink-faint の仕組みは
    .muted-gray（app.css: .muted-gray と
    tbody tr:has(.muted-gray) が var(--color-ink-faint) を使う）。
"""
import datetime
import re
from pathlib import Path

from conftest import seed_settings
from test_holding_events_page import _seed_baseline, _seed_event

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = REPO_ROOT / "web" / "app" / "templates"
APP_CSS = REPO_ROOT / "web" / "app" / "static" / "app.css"

EMPTY_TEXT = "選択した条件に合う保有イベントはありません。"
PROMPT_TEXT = "銘柄を選択してください。"


def _read(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


def _filters_block(src):
    m = re.search(r'<div class="filters"[^>]*>(.*?)</div>', src, re.S)
    assert m, "holding_events.html に .filters がありません"
    return m


def _toolbar_block(src):
    m = re.search(r'<div class="tbltoolbar"[^>]*>(.*?)</div>', src, re.S)
    assert m, (
        "holding_events.html にツールバー行 (.tbltoolbar) がありません"
        "（件数表示は表の直上のツールバー行に置く）"
    )
    return m


def _empty_note(src):
    """絞り込み0件の .note 要素 (開始タグ, id) を返す。"""
    for m in re.finditer(r'<div class="note"[^>]*>([^<]*)</div>', src):
        if EMPTY_TEXT in m.group(1):
            tag = m.group(0)
            idm = re.search(r'id="([^"]+)"', tag)
            return m, (idm.group(1) if idm else None)
    raise AssertionError(
        f"絞り込み0件の空状態「{EMPTY_TEXT}」(.note) がありません"
    )


# ------------------------------------------------------- 13. 件数表示の置き場

def test_count_display_is_not_inside_filters():
    src = _read("holding_events.html")
    block = _filters_block(src).group(1)
    assert "he-count" not in block, (
        "件数表示 (#he-count) が .filters の中に残っています"
        "（フィルタ行の子要素はフィルタ項目だけにする）"
    )
    assert "fcount" not in block, (
        "件数表示 (.fcount) が .filters の中に残っています"
    )
    # フィルタ項目そのものは従来どおり残る。
    for name in ("code", "broker", "account_type"):
        assert f'name="{name}"' in block, f"フィルタ項目 {name} がありません"


def test_count_display_is_in_tbltoolbar_above_table():
    src = _read("holding_events.html")
    toolbar = _toolbar_block(src)
    assert 'id="he-count"' in toolbar.group(1), (
        "ツールバー行の中に件数表示 (#he-count) がありません"
    )
    assert "fcount" in toolbar.group(1), (
        "件数表示は他の画面と同じ .fcount の流儀にする"
    )
    assert "データ数：0件" in toolbar.group(1), (
        "件数表示の初期文言は「データ数：0件」"
    )
    # ツールバー行はフィルタ行より後、表（.tblwrap）の直上に置く。
    filters = _filters_block(src)
    tblwrap_at = src.index('<div class="tblwrap">')
    assert filters.end() < toolbar.start() < tblwrap_at, (
        "ツールバー行はフィルタ行と表の間に置く"
    )
    between = src[toolbar.end():tblwrap_at]
    assert between.strip() == "", (
        f"ツールバー行と表の間に別の要素を挟まない: {between.strip()!r}"
    )


def test_count_display_is_at_left_end_of_tbltoolbar():
    src = _read("holding_events.html")
    inner = _toolbar_block(src).group(1).strip()
    assert inner.startswith("<span"), (
        "ツールバー行の左端（最初の要素）は件数表示にする"
    )
    first_tag = inner.split(">", 1)[0]
    assert 'id="he-count"' in first_tag, (
        f"ツールバー行の左端は #he-count でなければなりません: {first_tag!r}"
    )


def test_page_count_rendered_in_tbltoolbar_not_filters(client, db):
    seed_settings(db)
    _seed_baseline(db)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    body = r.text
    filters = _filters_block(body).group(1)
    assert "he-count" not in filters and "fcount" not in filters, (
        "描画結果でも件数表示が .filters の中にあります"
    )
    toolbar = _toolbar_block(body)
    assert 'id="he-count"' in toolbar.group(1)
    assert "データ数：0件" in toolbar.group(1)


# ------------------------------------------------------- 14. 絞り込み0件の空状態

def test_filter_empty_note_exists_hidden_below_table():
    src = _read("holding_events.html")
    m, empty_id = _empty_note(src)
    assert empty_id, "絞り込み0件の .note には表示切替用の id が必要です"
    assert empty_id != "he-prompt", (
        "絞り込み0件の空状態は銘柄未選択時の案内 (#he-prompt) とは"
        "別の要素にする"
    )
    tag = m.group(0)
    assert "display:none" in tag.replace(" ", "") or \
        "display: none" in tag, (
            "絞り込み0件の .note は初期状態では非表示のはずです"
            "（マスタの #mf-empty と同じ）"
        )
    # 空状態の置き場所は型に従う: 表の外なら表の下に置く。
    assert m.start() > src.index("</table>"), (
        "絞り込み0件の .note は表の下に置く"
    )


def test_filter_empty_note_is_distinct_from_no_code_prompt():
    src = _read("holding_events.html")
    assert src.count(EMPTY_TEXT) == 1, (
        "絞り込み0件の文言は1か所だけに置く"
    )
    prompt = re.search(r'<div class="note" id="he-prompt"[^>]*>([^<]*)</div>',
                       src)
    assert prompt, "銘柄未選択時の案内 (#he-prompt) がありません"
    assert PROMPT_TEXT in prompt.group(1), (
        "銘柄未選択時の案内文言は従来どおりにする"
    )
    assert EMPTY_TEXT not in prompt.group(1), (
        "銘柄未選択時の案内に絞り込み0件の文言を混ぜない"
    )


def _empty_note_variable(src):
    """getElementById で空状態要素を受けている変数名を返す。"""
    _m, empty_id = _empty_note(src)
    assert empty_id
    m = re.search(
        r"(?:const|let|var)\s+(\w+)\s*=\s*document\.getElementById\("
        rf"""['"]{re.escape(empty_id)}['"]\)""",
        src,
    )
    assert m, (
        f"スクリプトが空状態要素 #{empty_id} を getElementById で"
        "参照していません"
    )
    return m.group(1), empty_id


def test_script_toggles_filter_empty_note_on_zero_rows():
    src = _read("holding_events.html")
    var, _empty_id = _empty_note_variable(src)
    assert re.search(rf"\b{var}\.style\.display\s*=", src), (
        f"スクリプトが空状態要素 ({var}) の表示を切り替えていません"
    )
    assert re.search(
        r"length\s*===?\s*0|count\s*===?\s*0|shown\s*===?\s*0", src
    ), (
        "取得した行数が0件のときに空状態を表示する条件"
        "（行数 === 0 相当）がスクリプトにありません"
    )


def test_script_hides_filter_empty_note_when_no_code_selected():
    src = _read("holding_events.html")
    var, empty_id = _empty_note_variable(src)
    m = re.search(r"if \(!code\) \{(.*?)\n    \}", src, re.S)
    assert m, "銘柄未選択時の分岐 (if (!code)) がありません"
    block = m.group(1)
    assert var in block or empty_id in block, (
        "銘柄未選択に戻したときは絞り込み0件の空状態を隠し、"
        "未選択時の案内だけを出す"
    )
    assert "hePrompt.style.display = ''" in block or \
        'hePrompt.style.display = ""' in block, (
            "銘柄未選択時は案内 (#he-prompt) を再表示する"
        )


def test_page_filter_empty_note_rendered_hidden_and_prompt_kept(client, db):
    seed_settings(db)
    _seed_baseline(db)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    body = r.text
    m, empty_id = _empty_note(body)
    assert empty_id and empty_id != "he-prompt"
    assert "display:none" in m.group(0).replace(" ", "") or \
        "display: none" in m.group(0)
    assert PROMPT_TEXT in body, "銘柄未選択時の案内が描画されていません"


# ------------------------------------------------------- 15. voided 行の弱め方

def test_voided_row_has_no_inline_opacity():
    src = _read("holding_events_rows.html")
    assert "opacity" not in src, (
        "voided 行の弱め方にインラインの opacity が残っています"
    )


def test_voided_row_uses_ink_faint_expression():
    src = _read("holding_events_rows.html")
    # voided の分岐の近くで ink-faint の表現（.muted-gray）を使う。
    hits = [
        m.start() for m in re.finditer(r"row\.status == 'voided'", src)
    ]
    assert hits, "voided 行の分岐がありません"
    assert any(
        "muted-gray" in src[max(0, at - 160):at + 160]
        or "ink-faint" in src[max(0, at - 160):at + 160]
        for at in hits
    ), (
        "voided 行の弱め方は ink-faint（文字色）の表現にする"
        "（既存の仕組みは .muted-gray）"
    )
    # .muted-gray が ink-faint の文字色であることを CSS 側でも固定する。
    css = APP_CSS.read_text(encoding="utf-8")
    assert re.search(
        r"tr:has\(\.muted-gray\)\s*\{[^}]*var\(--color-ink-faint\)", css
    ) or re.search(r"\.muted-gray\s*\{[^}]*var\(--color-ink-faint\)", css), (
        ".muted-gray は var(--color-ink-faint) の文字色でなければなりません"
    )


def test_rows_fragment_voided_row_uses_ink_faint_not_opacity(client, db):
    seed_settings(db)
    _seed_baseline(db, on=datetime.date(2026, 1, 10))
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 11),
                delta_shares=50, price=1000,
                voided_at=datetime.datetime(
                    2026, 1, 12, tzinfo=datetime.timezone.utc))
    r = client.get("/holding-events/rows", params={"code": "9999"})
    assert r.status_code == 200, r.status_code
    assert "opacity" not in r.text, (
        "voided 行のフラグメントに opacity が残っています"
    )
    trs = re.findall(r"<tr[^>]*>.*?</tr>", r.text, re.S)
    voided = [t for t in trs if "ユーザー削除済み" in t]
    normal = [t for t in trs if "ユーザー削除済み" not in t]
    assert voided, "voided 行（ユーザー削除済み）が返っていません"
    assert normal, "通常行が返っていません"
    for tr in voided:
        assert "muted-gray" in tr or "ink-faint" in tr, (
            "voided 行は ink-faint（.muted-gray）の表現で弱める: "
            f"{tr[:200]!r}"
        )
    for tr in normal:
        assert "muted-gray" not in tr, (
            "通常行まで .muted-gray で弱めない"
        )
