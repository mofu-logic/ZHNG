"""Issue #271: 部品見本ページ（/component-catalog）の実描画（E2E）。

本番確認で見つかった不具合の再現テスト。見本ページのスクリプトが
共通スクリプト（base.html）の定義より前に実行され、
``buildPolicyChecks is not defined`` の pageerror でスクリプト
ブロック全体が止まると、方針チェックボックスが描画されず、
後段で登録するダイアログ見本・表の部分更新の配線も効かなくなる。
静的な HTML の文字列だけでは検出できないため、実ブラウザで
描画と操作の結果を固定する。
"""

from playwright.sync_api import expect

from helpers import dialog_message, dialog_ok, dialog_title

POLICY_CHECKS = "#catalog-policy-checks input[type='checkbox']"
CATALOG_ROWS = "#catalog-tbody tr"


def _open_catalog(page, app_server, errors):
    """コンソール／ページエラーを集めながら見本ページを開く。"""
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on(
        "console",
        lambda msg: errors.append(msg.text) if msg.type == "error" else None,
    )
    page.goto(app_server + "/component-catalog")
    return errors


def test_catalog_no_console_or_page_errors(page, app_server):
    """ページ読み込みでコンソール／ページエラーが出ない。"""
    errors = _open_catalog(page, app_server, [])
    expect(page.locator("h1")).to_have_text("部品見本")
    assert errors == [], f"ページ読み込みでエラーが出ました: {errors}"


def test_catalog_policy_checks_rendered(page, app_server):
    """方針チェックボックス（値上がり／配当／優待）が描画される。

    見本の初期方針は「配当・優待」なので、配当と優待だけが
    チェック済みになる（buildPolicyChecks の引数どおり）。
    """
    page.goto(app_server + "/component-catalog")
    checks = page.locator(POLICY_CHECKS)
    expect(checks).to_have_count(3)
    values = checks.evaluate_all("els => els.map(el => el.value)")
    assert values == ["値上がり", "配当", "優待"]
    checked = checks.evaluate_all("els => els.map(el => el.checked)")
    assert checked == [False, True, True]


def test_catalog_show_dialog_opens(page, app_server):
    """ダイアログ見本ボタンで showDialog のダイアログが実際に開く。"""
    page.goto(app_server + "/component-catalog")
    page.click("#catalog-show-dialog")
    expect(dialog_title(page)).to_have_text("ダイアログの見本")
    expect(dialog_message(page)).to_have_text(
        "showDialog の見本です。実データには触れていません。"
    )
    dialog_ok(page).click()


def test_catalog_table_filter_partial_update(page, app_server):
    """表の見本: 検索入力だけで行が再読み込みなしに部分更新される。

    Issue #287 PR-1: フィルタを DESIGN.md のフィルタの型に統一する。
    「絞り込む」ボタンは無く、#catalog-q の変更（change、または
    デバウンス付き input）で /component-catalog/rows を取得して
    行と件数表示をその場で差し替える。ボタンのクリックは使わない。

    発火方式が change の実装でも通るよう、入力後に Tab で入力欄を
    離れる（change の確定）ところまでを「入力」とする。デバウンス
    付き input の実装では Tab の前に既に発火している。
    再読み込みが起きていないことは、window に置いた印が
    残ることで証明する（test_logs_filter_262 と同じ方式）。
    """
    page.goto(app_server + "/component-catalog")
    expect(page.locator(CATALOG_ROWS)).to_have_count(4)
    expect(
        page.get_by_role("button", name="絞り込む")
    ).to_have_count(0)
    page.evaluate("window.__noReloadMark = 42")

    page.locator("#catalog-q").press_sequentially("トヨタ")
    page.keyboard.press("Tab")

    expect(page.locator(CATALOG_ROWS)).to_have_count(1)
    expect(page.locator(CATALOG_ROWS, has_text="トヨタ自動車")).to_have_count(1)
    expect(page.locator("#catalog-count")).to_have_text("データ数：1件")
    assert page.evaluate("window.__noReloadMark") == 42

    # 入力を消すと全件に戻ることも、同じく入力だけで差し替わる。
    page.locator("#catalog-q").fill("")
    page.keyboard.press("Tab")
    expect(page.locator(CATALOG_ROWS)).to_have_count(4)
    expect(page.locator("#catalog-count")).to_have_text("データ数：4件")
    assert page.evaluate("window.__noReloadMark") == 42


def test_catalog_filter_enter_does_not_reload(page, app_server):
    """検索入力で Enter を押してもページ全体は再読み込みされない。

    Issue #287 PR-1: Enter キー等でページ全体が再読み込みされる
    形を残さない。入力で絞り込まれた後に Enter を押しても、
    window の印と絞り込み結果がそのまま残ることで確認する。
    """
    page.goto(app_server + "/component-catalog")
    expect(page.locator(CATALOG_ROWS)).to_have_count(4)
    page.locator("#catalog-q").press_sequentially("トヨタ")
    page.keyboard.press("Tab")
    expect(page.locator(CATALOG_ROWS)).to_have_count(1)

    page.evaluate("window.__noReloadMark = 42")
    url_before = page.url
    page.locator("#catalog-q").press("Enter")

    expect(page.locator(CATALOG_ROWS)).to_have_count(1)
    expect(page.locator("#catalog-count")).to_have_text("データ数：1件")
    assert page.url == url_before
    assert page.evaluate("window.__noReloadMark") == 42


# ------------------------------------------------- 部品見本の作り直し
# 節立て・並び・名称を DESIGN.md 第6節「部品目録」に一致させる
# 作り直しの実描画の確認。節の順序・名称は仕様で固定されている
# ため固定してよい。見本データの具体値や見本ボタンの id は
# 固定せず、節見出し（h2）から節の中身（.section-body）を
# たどって操作する形にする（既存の配線で固定されている
# #catalog-show-dialog 等は既存テストが引き続き担う）。

import re
import time

EXPECTED_CATALOG_H2 = [
    "カラー",
    "タイポグラフィ",
    "ヘッダ",
    "サイドナビ",
    "KPI カード",
    "表の仕様（クラス）",
    "表",
    "ツールバー行",
    "フィルタ",
    "ボタン",
    "入力欄",
    "メモ入力欄",
    "スイッチ",
    "チェックボックス",
    "ラジオボタン・チェックボックスのラベル",
    "方針チェックボックス",
    "タグ",
    "タブ",
    "ダイアログ",
    "削除・取消",
    "結果表示",
    "トースト",
    "処理中表示",
    "フォーム用ダイアログ",
    "ツールチップ",
    "追加フォーム",
    "フォームのヒント",
    "銘柄コードの入力",
    "注記",
    "アラート",
    "見出し",
    "節のインデント",
    "空状態",
    "進捗表示",
    "ボタンの無効化",
    "リンク",
]


def _catalog_section(page, heading):
    """h2 の見出しテキストから、その節の中身（.section-body）を返す。"""
    return page.locator(
        f"xpath=//h2[normalize-space()='{heading}']"
        "/following-sibling::div[contains(@class,'section-body')][1]"
    )
    hittable = confirm.evaluate(
        """el => {
          const r = el.getBoundingClientRect();
          const hit = document.elementFromPoint(
            r.x + r.width / 2, r.y + r.height / 2);
          return hit === el || el.contains(hit);
        }"""
    )
    assert hittable, "確定ボタンの中心に別の要素が重なっています"
    confirm.click()
    expect(dialog).to_have_count(0)


def test_catalog_all_section_headings_visible(page, app_server):
    """全節の見出しが目録順に表示される（カラー／タイポグラフィ＋34件）。"""
    page.goto(app_server + "/component-catalog")
    headings = page.locator("main h2")
    expect(headings).to_have_count(len(EXPECTED_CATALOG_H2))
    texts = [t.strip() for t in headings.all_inner_texts()]
    assert texts == EXPECTED_CATALOG_H2, texts
    for i in range(len(EXPECTED_CATALOG_H2)):
        expect(headings.nth(i)).to_be_visible()


def test_catalog_toast_appears_and_disappears(page, app_server):
    """トーストの見本ボタンでトーストが出て、自動で消える。"""
    page.goto(app_server + "/component-catalog")
    section = _catalog_section(page, "トースト")
    section.locator("button").first.click()
    toast = page.locator(".toast")
    expect(toast).to_be_visible()
    assert toast.inner_text().strip(), "トーストに文言がありません"
    expect(page.locator(".toast")).to_have_count(0, timeout=15000)


def test_catalog_form_dialog_opens_and_closes(page, app_server):
    """フォーム用ダイアログが見本ボタンで開き、取消と確定で閉じる。"""
    page.goto(app_server + "/component-catalog")
    section = _catalog_section(page, "フォーム用ダイアログ")
    opener = section.locator("button").first
    dialog = page.locator(".dlg-overlay:visible .dlg")

    opener.click()
    expect(dialog).to_have_count(1)
    cancel = dialog.locator(".dlg-btns .dlg-cancel")
    if cancel.count() == 0:
        cancel = dialog.locator(".dlg-btns button", has_text="キャンセル")
    expect(cancel).to_have_count(1)
    cancel.click()
    expect(dialog).to_have_count(0)

    opener.click()
    expect(dialog).to_have_count(1)
    confirm = dialog.locator(".dlg-btns button:not(.dlg-cancel)")
    expect(confirm).to_have_count(1)
    confirm.click()
    expect(dialog).to_have_count(0)


def test_catalog_tall_dialog_confirm_button_reachable(page, app_server):
    """背の高いダイアログでも確定ボタンに常時届く（#248 の型）。

    短いビューポートで開き、確定ボタンがビューポート内に収まり、
    中心が実際に当たる（elementFromPoint）こと、押して閉じられる
    ことを確認する。開くボタンの id は固定せず、文言から探す。
    """
    page.set_viewport_size({"width": 1280, "height": 500})
    page.goto(app_server + "/component-catalog")
    opener = page.get_by_role("button").filter(has_text="背の高い").first
    expect(opener).to_have_count(1)
    opener.click()
    dialog = page.locator(".dlg-overlay:visible .dlg")
    expect(dialog).to_have_count(1)
    confirm = dialog.locator(".dlg-btns button:not(.dlg-cancel)")
    expect(confirm).to_have_count(1)
    expect(confirm).to_be_visible()
    box = confirm.bounding_box()
    assert box is not None
    assert box["y"] + box["height"] <= 500 + 1, (
        f"確定ボタンがビューポートの下端より下です: {box}"
    )
    hittable = confirm.evaluate(
        """el => {
          const r = el.getBoundingClientRect();
          const hit = document.elementFromPoint(
            r.x + r.width / 2, r.y + r.height / 2);
          return hit === el || el.contains(hit);
        }"""
    )
    assert hittable, "確定ボタンの中心に別の要素が重なっています"
    confirm.click()
    expect(dialog).to_have_count(0)


def _code_input_controls(page):
    section = _catalog_section(page, "銘柄コードの入力")
    code_input = section.locator("input[type='text']").first
    buttons = section.locator("button")
    confirm = None
    for i in range(buttons.count()):
        text = buttons.nth(i).inner_text()
        if any(w in text for w in ("確定", "登録", "追加", "保存")):
            confirm = buttons.nth(i)
            break
    if confirm is None and buttons.count():
        confirm = buttons.last
    return section, code_input, confirm


def test_catalog_code_input_unresolvable_keeps_confirm_disabled(
    page, app_server
):
    """引けないコードでは銘柄名が出ず、確定ボタンは無効のまま。

    引けないコードは、見本の固定データに無いことが明らかな
    形式（英字のみ）を使う。解決の発火方式（change／input）は
    問わず、入力後に Tab で離れるところまでを「入力」とする。
    """
    page.goto(app_server + "/component-catalog")
    _section, code_input, confirm = _code_input_controls(page)
    assert confirm is not None, "銘柄コードの節に確定ボタンがありません"
    expect(confirm).to_be_disabled()
    code_input.fill("ZZZZ")
    page.keyboard.press("Tab")
    page.wait_for_timeout(500)
    expect(confirm).to_be_disabled()


def test_catalog_code_input_resolvable_shows_name_and_enables_confirm(
    page, app_server
):
    """引けるコードで銘柄名が表示され、確定ボタンが有効になる。

    引けるコードの具体値は仕様で固定されていないため、節自身が
    提示する案内（見本で引けるコードの提示）のテキストから
    候補のコードを組み立て、順に試す形にする。
    """
    page.goto(app_server + "/component-catalog")
    section, code_input, confirm = _code_input_controls(page)
    assert confirm is not None, "銘柄コードの節に確定ボタンがありません"
    text = section.inner_text()
    candidates = list(dict.fromkeys(re.findall(r"(?<!\d)(\d{4}[A-Z]?)(?!\d)", text)))
    assert candidates, (
        "銘柄コードの節に、引けるコードの提示（案内）がありません"
    )
    name_area = section.locator(
        "[id*='name'], [class*='name'], [id*='preview'], [class*='preview']"
    )
    enabled_code = None
    for code in candidates:
        code_input.fill(code)
        page.keyboard.press("Tab")
        try:
            expect(confirm).to_be_enabled(timeout=2000)
            enabled_code = code
            break
        except AssertionError:
            continue
    assert enabled_code, (
        f"提示されたコード {candidates} のどれでも確定ボタンが"
        "有効になりませんでした"
    )
    assert name_area.count() >= 1, "銘柄名の表示先がありません"
    expect(name_area.first).not_to_have_text("")


def test_catalog_memo_textarea_autogrows(page, app_server):
    """メモ入力欄は入力に合わせて自動で伸びる（手動リサイズではない）。"""
    page.goto(app_server + "/component-catalog")
    section = _catalog_section(page, "メモ入力欄")
    textarea = section.locator("textarea").first
    expect(textarea).to_have_count(1)
    before = textarea.bounding_box()["height"]
    textarea.fill("\n".join(f"見本のメモ{i}行目" for i in range(1, 16)))
    deadline = time.time() + 5
    after = before
    while time.time() < deadline:
        after = textarea.bounding_box()["height"]
        if after > before:
            break
        page.wait_for_timeout(200)
    assert after > before, (
        f"メモ入力欄が入力で伸びていません: before={before} after={after}"
    )


def test_catalog_switch_in_table_row_toggles(page, app_server):
    """スイッチの見本（表の行・.switch-cell 内）が切り替わる。"""
    page.goto(app_server + "/component-catalog")
    section = _catalog_section(page, "スイッチ")
    switch = section.locator("td.switch-cell input.switch").first
    expect(switch).to_have_count(1)
    was_checked = switch.is_checked()
    if was_checked:
        switch.uncheck()
    else:
        switch.check()
    assert switch.is_checked() != was_checked, (
        "スイッチを操作しても状態が切り替わりません"
    )
