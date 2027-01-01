"""保有銘柄一覧のインポートダイアログ「時点確認」の文言確認（Playwright）。

docs/screens/stock-list.md（決定、2026-12-07）どおり、見出し・説明・
選択肢ラベルの「一覧」が「CSV」に揃っていることを、実ブラウザで
ダイアログを開いて確認する。静的HTMLの文字列検証は
tests/test_holdings_import.py 側が担い、こちらは表示された文言を見る。
"""
from playwright.sync_api import expect


def _open_import_dialog(page, app_server):
    page.goto(app_server + "/")
    page.click("#holding-import-open")
    overlay = page.locator("#holding-import-dialog")
    expect(overlay).to_be_visible()
    return overlay


def test_import_dialog_as_of_heading_and_explanation(page, app_server):
    overlay = _open_import_dialog(page, app_server)
    expect(overlay).to_contain_text("このCSVデータはいつの時点のものですか")
    expect(overlay).to_contain_text(
        "このCSVがいつ時点のものかで、今日の売買の数え方が変わります。"
        "CSVを作った時点に合うものを選んでください"
    )


def test_import_dialog_as_of_choice_labels_use_csv(page, app_server):
    overlay = _open_import_dialog(page, app_server)
    expect(overlay).to_contain_text(
        "前営業日時点（今日の売買はCSVに含まれていないものとして別に数える）"
    )
    expect(overlay).to_contain_text(
        "当日時点（今日の売買はCSVに含まれているものとして扱う）"
    )
    # 3つ目の選択肢には「一覧」が無く、変更対象外（従来どおり）。
    expect(overlay).to_contain_text(
        "日付を指定（指定した日の終了時点の実績として扱う）"
    )


def test_import_dialog_as_of_wording_has_no_old_list_wording(page, app_server):
    overlay = _open_import_dialog(page, app_server)
    text = overlay.text_content()
    assert "この一覧はいつの時点のものですか" not in text
    assert "いつの時点の実績かで今日の売買の扱いが変わるため確認します。" not in text
    assert "今日の売買は一覧に含まれていない" not in text
    assert "今日の売買は一覧に含まれている" not in text


def test_import_dialog_as_of_date_width_unchanged(page, app_server):
    """ラジオと同じ行の日付入力の幅が従来どおり (124px 相当) であること。

    ダイアログ内フォーム要素をコンテナ幅に合わせる共通是正
    (test_dialog_select_overflow.py) が、ラジオボタンと同じラベル行に
    置かれた日付入力にまで効いて幅を広げてはいけない
    (PR #371 レビュー R-1 の回帰防止)。
    """
    _open_import_dialog(page, app_server)
    page.wait_for_timeout(500)
    box = page.locator("#holding-import-form input[name=as_of_date]").bounding_box()
    assert box is not None
    assert abs(box["width"] - 124) <= 2, (
        f"日付入力の幅が従来の 124px から変わっています: {box["width"]:.0f}px"
    )
