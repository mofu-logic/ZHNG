"""保有銘柄一覧の是正の描画・操作確認（Playwright）。

実ネットワークに依存しない: 名前解決は e2e シードのマスタにある
コード（4444）で確認し、引けないケースは形式不正コードで確認する。
"""
from playwright.sync_api import expect


def test_sidebar_and_table_and_action_position(page, app_server):
    page.goto(app_server + "/")
    # 1. 画面名
    expect(page.locator(".side-label", has_text="保有銘柄一覧")).to_have_count(1)
    # 2. 買付日列が無い
    headers = page.locator("#holdings thead th").all_text_contents()
    assert "買付日" not in [h.strip() for h in headers]
    assert "判断日" in [h.strip() for h in headers]
    # 3. 主アクションがフィルタより上（座標）
    add_box = page.locator("#holding-add-open").bounding_box()
    import_box = page.locator("#holding-import-open").bounding_box()
    filters_box = page.locator(".filters").bounding_box()
    assert add_box["y"] + add_box["height"] <= filters_box["y"] + 1
    assert import_box["y"] + import_box["height"] <= filters_box["y"] + 1


def test_import_dialog_radios_are_horizontal(page, app_server):
    page.goto(app_server + "/")
    page.click("#holding-import-open")
    # ラジオのラベル: コントロールと文言が同じ行（y座標がほぼ一致）
    label = page.locator(
        "#holding-import-form label:has(input[name='as_of_kind'])"
    ).first
    expect(label).to_be_visible()
    info = label.evaluate(
        """(el) => {
          const input = el.querySelector('input[type=radio]');
          const ir = input.getBoundingClientRect();
          const range = document.createRange();
          const node = [...el.childNodes].find(
            n => n.nodeType === 3 && n.textContent.trim());
          range.selectNodeContents(node);
          const tr = range.getBoundingClientRect();
          return {inputY: ir.y + ir.height / 2,
                  textY: tr.y + tr.height / 2,
                  inputX: ir.x, textX: tr.x};
        }"""
    )
    assert abs(info["inputY"] - info["textY"]) < 6, info
    assert info["inputX"] < info["textX"], info


def test_add_form_name_resolution_enables_button(page, app_server):
    page.goto(app_server + "/")
    page.click("#holding-add-open")
    save = page.locator("#holding-add-save")
    expect(save).to_have_text("追加する")
    expect(save).to_be_disabled()
    form = page.locator("#holding-add-form")
    # マスタにあるコード（シード 4444）→ 銘柄名が出て押せる
    form.locator("input[name='code']").fill("4444")
    expect(page.locator("#holding-add-preview")).to_contain_text("ノート工業")
    expect(save).to_be_enabled()
    # 形式不正のコード → 押せない
    form.locator("input[name='code']").fill("ab")
    expect(save).to_be_disabled()
