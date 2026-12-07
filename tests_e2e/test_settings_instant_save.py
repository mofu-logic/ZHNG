"""設定画面の即時保存の E2E（実ブラウザ）。

仕様の正本は docs/screens/settings.md「保存の形」「保存の成否の
伝え方」:

- 「設定を保存」ボタンは無く、数値項目はフォーカスを外したとき
  （change）、スイッチは変えた瞬間に保存される。
- 保存の成功はトースト（.toast）で知らせる。
- 保存の失敗は、消えずに残る表示（#settings-save-error）で理由を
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
ERROR_AREA = "#settings-save-error"
TAX_FIELD = "input[name='tax_rate_pct']"
CONFIRM_SWITCH = "input.switch[name='confirm_dialogs_enabled']"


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
    """スイッチを切り替えると即時に保存され、トーストが出る。"""
    before = _get_settings(page, app_server)["confirm_dialogs_enabled"]
    assert before is True

    page.goto(app_server + "/settings")
    switch = page.locator(CONFIRM_SWITCH)
    expect(switch).to_be_checked()

    with page.expect_response(_is_settings_put) as response_info:
        switch.uncheck()
    assert response_info.value.ok

    expect(page.locator(TOAST)).to_be_visible()
    assert _get_settings(page, app_server)[
        "confirm_dialogs_enabled"
    ] is False

    page.reload()
    expect(page.locator(CONFIRM_SWITCH)).not_to_be_checked()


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
