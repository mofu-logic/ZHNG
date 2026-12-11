"""AIスキル／要望テンプレート編集ダイアログの入力欄が内容幅いっぱいに広がること。

背景（PR #438 の本番撮影で判明）:
両ダイアログの横幅は接続ダイアログと同じ 640px に揃ったが、
中身の入力欄（テキストエリア等）が右半分ほどの幅に寄り、
左側が大きく空いていた。幅を揃えた目的はテキストエリアを
広く使うことなので、入力欄はダイアログの内容幅（左右
パディングを除いた幅）いっぱいに広がらなければならない。

原因（2026-12-11 本番実測）:
- テキストエリア自体は width:100%、共通 CSS
  （.dlg .addform）も grid-template-columns: minmax(0, 1fr) と
  入力欄 width:100% を指定している。
- しかし開くときの setupDialogScroll（base.html）が、フォーム
  直下の要素を .dlg-scroll 領域へ移し、フォームを
  display:flex / flex-direction:column に書き換える。このとき
  .addform の align-items: end（横並びフォーム用）が残るため、
  縦並びでは横方向の寄せになり、.dlg-scroll が中身の
  max-content 幅まで縮んで右端に寄る。width:100% は縮んだ
  ラベル／領域に対する 100% でしかない。
- 実測値（ダイアログ 640px、内容幅 596px）: スキルの
  テキストエリアは幅 295px で右寄せ、要望テンプレートの
  名前・本文は幅 431px で右寄せ。接続ダイアログは中身の
  max-content が内容幅以上あるため偶然いっぱいに見え、
  問題が隠れていた。

本テストで固定する契約（実装方式は縛らない）:
- 両ダイアログの入力欄（表示中の input / textarea / select、
  チェックボックス・ラジオを除く）が、ダイアログの内容幅の
  左端から右端までいっぱいに広がること（描画座標で検証）。
  対象フォームや共通 CSS、開くときの JS のどこで直してもよい。
- ダイアログ幅 640px は変えないこと。
- 回帰防止として、接続ダイアログの入力欄も内容幅いっぱいの
  ままであること（現行でも合格する想定）。

Red の確認（想定）: スキル・要望テンプレートの入力欄は
内容幅より狭く右に寄っているため失敗し、接続ダイアログは
合格する。
"""

import pytest
from playwright.sync_api import expect

DIALOG_WIDTH = 640
TOLERANCE_PX = 2

# (呼び名, 追加ボタン id, overlay id, 期待する入力欄の name 列)
TEXTAREA_DIALOGS = [
    ("AIスキル編集ダイアログ", "ai-skill-add", "ai-skill-overlay",
     ["skill_md"]),
    ("要望テンプレート編集ダイアログ", "ai-req-add", "ai-req-overlay",
     ["req_name", "req_body"]),
]
CONNECTION_DIALOG = (
    "AIモデル接続編集ダイアログ", "ai-conn-add", "ai-conn-overlay")

_MEASURE_JS = """(overlay) => {
  const dlg = document.querySelector(overlay + ' .dlg');
  const r = dlg.getBoundingClientRect();
  const cs = getComputedStyle(dlg);
  const padLeft = parseFloat(cs.paddingLeft);
  const padRight = parseFloat(cs.paddingRight);
  const fields = Array.from(
      dlg.querySelectorAll('form input, form textarea, form select'))
    .filter(el => !['checkbox', 'radio', 'hidden'].includes(el.type))
    .map(el => {
      const fr = el.getBoundingClientRect();
      return {name: el.name || el.id, tag: el.tagName,
              x: fr.x, width: fr.width};
    })
    .filter(f => f.width > 0);
  return {
    dlgX: r.x, dlgWidth: r.width,
    contentLeft: r.x + padLeft,
    contentWidth: r.width - padLeft - padRight,
    fields,
  };
}"""


def _open_and_measure(page, app_server, add_button_id, overlay_id):
    page.goto(app_server + "/settings?tab=ai")
    page.click(f"#{add_button_id}")
    dlg = page.locator(f"#{overlay_id} .dlg")
    expect(dlg).to_be_visible()
    # 開くときの遷移 (transform) が終わってから測る。
    page.wait_for_timeout(500)
    return page.evaluate(_MEASURE_JS, f"#{overlay_id}")


def _assert_fields_fill_content_width(label, measured):
    assert abs(measured["dlgWidth"] - DIALOG_WIDTH) <= TOLERANCE_PX, (
        f"{label}の幅が {DIALOG_WIDTH}px ではなく "
        f"{measured['dlgWidth']:.0f}px です")
    problems = []
    for field in measured["fields"]:
        left_gap = field["x"] - measured["contentLeft"]
        width_gap = measured["contentWidth"] - field["width"]
        if abs(left_gap) > TOLERANCE_PX or abs(width_gap) > TOLERANCE_PX:
            problems.append(
                f"{label}の入力欄 {field['name']}（{field['tag']}）が"
                f"内容幅いっぱいに広がっていません: "
                f"入力欄 x={field['x']:.0f} 幅={field['width']:.0f}px、"
                f"内容幅 左端={measured['contentLeft']:.0f} "
                f"幅={measured['contentWidth']:.0f}px"
                f"（左の空き {left_gap:.0f}px、"
                f"幅の不足 {width_gap:.0f}px）")
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize(
    "label,add_button_id,overlay_id,expected_names",
    TEXTAREA_DIALOGS,
    ids=["skill", "request-template"])
def test_textarea_dialog_fields_fill_content_width(
        page, app_server, label, add_button_id, overlay_id,
        expected_names):
    measured = _open_and_measure(
        page, app_server, add_button_id, overlay_id)
    names = [f["name"] for f in measured["fields"]]
    assert names == expected_names, (
        f"{label}で測れた入力欄が想定と違います: {names} "
        f"（想定 {expected_names}）")
    _assert_fields_fill_content_width(label, measured)


def test_connection_dialog_fields_still_fill_content_width(
        page, app_server):
    """回帰防止：接続ダイアログの入力欄は内容幅いっぱいのまま。"""
    label, add_button_id, overlay_id = CONNECTION_DIALOG
    measured = _open_and_measure(
        page, app_server, add_button_id, overlay_id)
    names = [f["name"] for f in measured["fields"]]
    assert "conn_name" in names and "base_instruction" in names, (
        f"{label}で測れた入力欄が想定と違います: {names}")
    _assert_fields_fill_content_width(label, measured)
