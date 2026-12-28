"""設定画面の即時保存の E2E（実ブラウザ）。

仕様の正本は docs/screens/settings.md「保存の形」「保存の成否の
伝え方」:

- 「設定を保存」ボタンは無く、数値項目はフォーカスを外したとき
  （change）、スイッチは変えた瞬間に保存される。
- 保存の成功はトースト（.toast）で知らせる。
- 保存の失敗は、消えずに残る表示（#settings-save-error-general）で理由を
  示し、表示値は保存前の状態に戻り、サーバ側の値も変わらない。

実時刻・実ネットワークには依存しない（外部アクセスは発生せず、
保存先は e2e 用シード DB に対するアプリ自身の API のみ）。
保存の応答を待ってから次へ進む流儀は tests_e2e/test_smoke.py の
設定保存の実例に合わせる。

Red の確認（想定）: 現行実装には保存ボタン経由の一括保存しか
無いため、フォーカスを外しただけ・スイッチを変えただけでは
PUT が飛ばず、トーストも失敗表示領域も無いため失敗する。
"""

from playwright.sync_api import expect

TOAST = ".toast"
ERROR_AREA = "#settings-save-error-general"
TAX_FIELD = "input[name='tax_rate_pct']"
SWAGGER_SWITCH = "input.switch[name='swagger_enabled']"


def _get_settings(page, app_server):
    r = page.request.get(app_server + "/api/v1/settings")
    assert r.ok, f"GET /api/v1/settings が失敗しました: {r.status}"
    return r.json()


def _is_settings_put(response):
    return (
        response.request.method == "PUT"
        and "/api/v1/settings" in response.url
    )


def test_number_field_saves_on_blur_with_toast_and_persists(
    page, app_server
):
    """数値項目を変更してフォーカスを外すと保存され、保持される。"""
    before = _get_settings(page, app_server)["tax_rate_pct"]
    assert before != 25

    page.goto(app_server + "/settings")
    field = page.locator(TAX_FIELD)
    expect(field).to_have_value(str(before))

    field.fill("25")
    # フォーカスを外す（Tab）ことで change が発火し、保存される。
    with page.expect_response(_is_settings_put) as response_info:
        field.press("Tab")
    assert response_info.value.ok

    expect(page.locator(TOAST)).to_be_visible()
    assert _get_settings(page, app_server)["tax_rate_pct"] == 25

    page.reload()
    expect(page.locator(TAX_FIELD)).to_have_value("25")


def test_switch_saves_immediately_with_toast(page, app_server):
    """スイッチを切り替えると即時に保存され、トーストが出る。

    対象は残るスイッチの1つ（swagger_enabled）を使う。
    confirm_dialogs_enabled は #295 で廃止されたため使えない。
    シードに無い項目は既定で無効（False）から始まる。
    """
    before = _get_settings(page, app_server)["swagger_enabled"]
    assert before is False

    # swagger スイッチは #567 でシステムタブへ移った。
    # 再読み込み後の確認も同じ画面（システムタブ）で行う。
    page.goto(app_server + "/settings?tab=system")
    switch = page.locator(SWAGGER_SWITCH)
    expect(switch).not_to_be_checked()

    with page.expect_response(_is_settings_put) as response_info:
        switch.check()
    assert response_info.value.ok

    expect(page.locator(TOAST)).to_be_visible()
    assert _get_settings(page, app_server)["swagger_enabled"] is True

    page.reload()
    expect(page.locator(SWAGGER_SWITCH)).to_be_checked()


def test_invalid_value_shows_persistent_error_and_reverts(
    page, app_server
):
    """無効な値では失敗表示が残り、表示値とサーバ値が戻る。"""
    before = _get_settings(page, app_server)["tax_rate_pct"]

    page.goto(app_server + "/settings")
    field = page.locator(TAX_FIELD)
    expect(field).to_have_value(str(before))

    # 税率の範囲外（0〜100 を超える）値を入れてフォーカスを外す。
    field.fill("101")
    with page.expect_response(_is_settings_put) as response_info:
        field.press("Tab")
    assert not response_info.value.ok

    error = page.locator(ERROR_AREA)
    expect(error).to_be_visible()
    assert error.inner_text().strip(), (
        "失敗表示領域に理由の文言が表示されていません"
    )

    # トーストの表示時間（約2.6秒）を過ぎても失敗表示は消えない。
    page.wait_for_timeout(4000)
    expect(error).to_be_visible()
    assert error.inner_text().strip()

    # 表示値は保存前の値に戻り、サーバ側の値も変わっていない。
    assert float(field.input_value()) == float(before)
    assert _get_settings(page, app_server)["tax_rate_pct"] == before


TOTAL_FIELD = "input[name='target_dividend_total']"

# fetch をラップして最初の PUT の応答返却だけを保持し、保存中の
# 窓（対象項目が disabled になる間）を決定的に作るスクリプト。
_HOLD_FIRST_PUT_SCRIPT = """
window.__firstPutHeld = false;
window.__releaseFirstPut = null;
const origFetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const [url, opts] = args;
  const isSettingsPut = typeof url === 'string'
    && url.includes('/api/v1/settings')
    && opts && opts.method === 'PUT';
  const res = await origFetch(...args);
  if (isSettingsPut && !window.__firstPutHeld) {
    window.__firstPutHeld = true;
    await new Promise(resolve => { window.__releaseFirstPut = resolve; });
  }
  return res;
};
"""


def test_overlapping_save_does_not_overwrite_busy_field_with_zero(
    page, app_server
):
    """保存中に別項目を変更しても、保存中の項目が 0 で上書きされない。

    回帰テスト（PR #331 レビュー R1）: 保存 #1 の実行中はその項目が
    disabled になり FormData から落ちる。その間に別項目を変更すると、
    後続ペイロードで保存中の数値項目が Number(null) = 0 になり、
    サーバ保存値が 0 に上書きされて画面表示と食い違っていた。
    """
    before = _get_settings(page, app_server)
    assert before["tax_rate_pct"] != 25
    new_total = int(before["target_dividend_total"]) + 10000

    page.goto(app_server + "/settings")
    page.evaluate(_HOLD_FIRST_PUT_SCRIPT)

    tax = page.locator(TAX_FIELD)
    expect(tax).to_have_value(str(before["tax_rate_pct"]))
    tax.fill("25")
    # Tab で change が発火し保存 #1 が始まる。応答返却は保持される
    # ため、税率の入力欄は disabled のまま（保存中の窓）。
    tax.press("Tab")
    page.wait_for_function("window.__firstPutHeld === true")
    expect(tax).to_be_disabled()

    # 保存中の窓で別項目（年間配当予想）を変更し、保存 #2 をキューする。
    total = page.locator(TOTAL_FIELD)
    total.fill(str(new_total))
    total.press("Tab")

    # 保存 #1 の応答を解放すると保存 #2 が実行される。その応答を待つ。
    with page.expect_response(_is_settings_put) as response_info:
        page.evaluate("window.__releaseFirstPut()")
    assert response_info.value.ok

    # サーバ値は保存 #1 の税率 25 のままで、表示値とも一致する。
    after = _get_settings(page, app_server)
    assert after["tax_rate_pct"] == 25
    assert int(after["target_dividend_total"]) == new_total
    assert float(tax.input_value()) == 25


def test_instant_save_toast_uses_new_style(page, app_server):
    """即時保存のトーストも新仕様の配色・枠線・影で表示される。"""
    before = _get_settings(page, app_server)["tax_rate_pct"]
    assert before != 25
    page.goto(app_server + "/settings")
    field = page.locator(TAX_FIELD)
    expect(field).to_have_value(str(before))
    field.fill("25")
    with page.expect_response(_is_settings_put) as response_info:
        field.press("Tab")
    assert response_info.value.ok
    toast = page.locator(TOAST)
    expect(toast).to_be_visible()
    style = toast.evaluate(
        """el => { const s = getComputedStyle(el); return {
          backgroundColor: s.backgroundColor, color: s.color,
          borderTopColor: s.borderTopColor, boxShadow: s.boxShadow }; }"""
    )
    assert style["backgroundColor"] == "rgb(89, 89, 89)", style
    assert style["color"] == "rgb(255, 255, 255)", style
    assert style["borderTopColor"] == "rgb(77, 77, 77)", style
    assert "rgba(20, 28, 45, 0.24)" in style["boxShadow"], style
