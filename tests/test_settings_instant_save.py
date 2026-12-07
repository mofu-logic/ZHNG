"""設定画面の即時保存（保存の形の是正）を定義するテスト（Red）。

仕様の正本は docs/screens/settings.md「保存の形」「保存の成否の
伝え方」:

1. 「設定を保存」ボタンは置かない。項目ごとに即時保存する。
   - テキスト・数値・時刻はフォーカスを外したとき（change）に保存。
   - スイッチ・選択は変えた瞬間（change）に保存。
2. 保存の成功はトースト（base.html の共通部品 showToast）で知らせる。
3. 保存の失敗は、理由が読めるよう消えずに残る形で表示し、表示値は
   保存前の状態に戻す。
4. 証券会社の管理は現行どおり即時操作のまま（変更対象外）。
5. 優待期限アラート日数の説明文は、優待メモで期限の値に注意色の
   タグを付ける実装済みの形に合わせる。新文面は本ファイルの
   NEW_BENEFIT_NOTE のとおり（テスト担当が決定し、実装担当も
   同じ文面に合わせる）。

実装の契約（このテストで固定する最小限の形）:

- 失敗表示の置き場は、設定画面内に id="settings-save-error" の
  要素として静的に置き、保存処理がその要素を参照して理由を
  表示する（トーストのように自動で消える形にしない）。
- 即時保存の配線は settings.html テンプレート自身のスクリプトに
  置く（base.html の showToast 定義だけでは「設定画面が成功時に
  トーストを呼ぶ」ことの固定にならないため、呼び出しは
  テンプレート側で照合する）。

流儀は tests/test_display_bundle_110.py（描画済みページの構造
テスト＋テンプレート実物の走査）と tests/test_toast_component.py
（テンプレート実物の静的照合）に合わせる。

Red の確認（想定）: 現行実装は一括保存（submit ボタン＋submit
ハンドラ）であり、change 契機の保存・トースト呼び出し・残る
失敗表示のいずれも無いため、新規の期待は AssertionError で
失敗する。証券会社の回帰ピンだけが現行でも合格する想定。
"""
import re
from pathlib import Path

from conftest import seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
SETTINGS_HTML = TEMPLATES_DIR / "settings.html"

# テスト担当が決めた新しい説明文（実装担当もこの文面に合わせる）。
NEW_BENEFIT_NOTE = (
    "優待メモの期限までの残り日数がこの日数以下（期限切れを含む）に"
    "なると、サマリーにアラートを表示し、優待メモでは期限に"
    "注意色のタグを付けます。"
)
OLD_BENEFIT_PHRASE = "画面上部にアラートを表示します"

ERROR_AREA_ID = "settings-save-error"


def _template():
    return SETTINGS_HTML.read_text(encoding="utf-8")


def _settings_form(page_or_src):
    """settings フォーム（id="settings-form"）の範囲を切り出す。"""
    start = page_or_src.index('id="settings-form"')
    end = page_or_src.index("</form>", start)
    return page_or_src[start:end]


def _change_handler_region(src):
    """change イベントの保存ハンドラ周辺（同一 script 内）を返す。"""
    m = re.search(r"addEventListener\(\s*['\"]change['\"]", src)
    assert m, (
        "設定画面に change イベントの保存処理がありません"
        "（テキスト・数値・時刻はフォーカスを外したとき、"
        "スイッチ・選択は変えた瞬間に保存すること）"
    )
    script_start = src.rfind("<script", 0, m.start())
    script_end = src.find("</script>", m.start())
    return src[script_start:script_end]


# ------------------------------------- 1. 「設定を保存」ボタン廃止


def test_settings_page_has_no_save_button(client, db):
    seed_settings(db)
    page = client.get("/settings").text
    assert "設定を保存" not in page, (
        "設定画面に「設定を保存」ボタンが残っています"
        "（項目ごとの即時保存に変更すること）"
    )
    form = _settings_form(page)
    assert 'type="submit"' not in form, (
        "設定フォームに submit ボタンが残っています"
        "（一括保存の形を廃止すること）"
    )


def test_settings_template_has_no_save_button():
    src = _template()
    assert "設定を保存" not in src
    form = _settings_form(src)
    assert 'type="submit"' not in form


def test_settings_form_has_no_submit_save_handler():
    src = _template()
    assert not re.search(
        r"settings-form['\"]?\)?\s*\.?\s*addEventListener\(\s*['\"]submit['\"]",
        src,
    ), (
        "設定フォームの submit による一括保存ハンドラが残っています"
        "（保存は項目ごとの change 契機に移すこと）"
    )
    # settings-form への submit リスナーが別記法でも残らないこと。
    form_script = src[src.index('id="settings-form"'):]
    assert not re.search(
        r"getElementById\(['\"]settings-form['\"]\)"
        r"[\s\S]{0,120}?addEventListener\(['\"]submit['\"]",
        form_script,
    )


# ------------------------------------- 5. 優待期限の説明文の見直し


def test_benefit_deadline_note_new_wording_on_page(client, db):
    seed_settings(db)
    page = client.get("/settings").text
    assert NEW_BENEFIT_NOTE in page, (
        "優待期限アラート日数の説明文が新しい文面になっていません: "
        f"{NEW_BENEFIT_NOTE!r}"
    )
    assert OLD_BENEFIT_PHRASE not in page, (
        "旧文面（サマリーと優待メモの画面上部にアラートを表示）が"
        "残っています。優待メモの実態（期限に注意色のタグ）と"
        "食い違うため見直すこと"
    )


def test_benefit_deadline_note_new_wording_in_template():
    src = _template()
    assert NEW_BENEFIT_NOTE in src
    assert OLD_BENEFIT_PHRASE not in src


# ------------------------------------- 1. 即時保存の配線（change）


def test_settings_inputs_wired_to_change_event():
    src = _template()
    region = _change_handler_region(src)
    # ハンドラはフォーム全体（または全入力）を対象にし、項目ごとに
    # 個別の保存ボタンを押す形にはしない。フォームの値をまとめて
    # 読む（FormData）か、各項目名をハンドラ側で扱うこと。
    editable = [
        name
        for name in re.findall(r'name="([^"]+)"', _settings_form(src))
        if name != "target_monthly_income"  # 自動算出（readonly）
    ]
    assert editable, "設定フォームに編集可能な項目がありません"
    assert "FormData" in region or all(
        name in region for name in editable
    ), (
        "change ハンドラが設定フォームの項目を扱っていません"
        f"（対象項目: {editable!r}）"
    )


def test_settings_change_handler_saves_via_settings_api():
    region = _change_handler_region(_template())
    assert "/api/v1/settings" in region, (
        "change ハンドラが設定 API（/api/v1/settings）へ"
        "保存していません"
    )
    assert re.search(r"['\"]PUT['\"]|apiJson\(\s*['\"]PUT['\"]", region), (
        "change ハンドラが PUT で設定を保存していません"
    )


# ------------------------------------- 2. 成功はトーストで知らせる


def test_settings_instant_save_reports_success_with_toast():
    src = _template()
    assert re.search(r"showToast\s*\(\s*['\"`]", src), (
        "設定画面のスクリプトに showToast の呼び出しがありません"
        "（保存の成功は共通部品 showToast のトーストで知らせること）"
    )
    region = _change_handler_region(src)
    assert "showToast" in region, (
        "showToast の呼び出しが change 契機の保存処理と"
        "結び付いていません（保存成功時に呼ぶこと）"
    )


# --------------------------- 3. 失敗は残る形で表示し、値を戻す


def test_settings_has_persistent_error_area(client, db):
    seed_settings(db)
    page = client.get("/settings").text
    assert f'id="{ERROR_AREA_ID}"' in page, (
        f"保存失敗の理由を残して表示する領域（id=\"{ERROR_AREA_ID}\"）が"
        "設定画面にありません（失敗表示は自動で消える形にしないこと）"
    )
    assert f'id="{ERROR_AREA_ID}"' in _template()


def test_settings_failure_is_shown_in_persistent_error_area():
    src = _template()
    region = _change_handler_region(src)
    assert ERROR_AREA_ID in region, (
        "保存処理が失敗表示領域（settings-save-error）を"
        "参照していません（失敗時に理由をそこへ表示すること）"
    )
    assert "catch" in region or ".catch(" in src, (
        "保存失敗時の処理（catch）が change 契機の保存処理に"
        "ありません"
    )


def test_settings_failure_reverts_displayed_value():
    region = _change_handler_region(_template())
    # 失敗時は表示値を保存前の状態に戻す: 保存前の値を控えておき、
    # 失敗経路で入力の value / checked へ書き戻す形であること。
    assert re.search(r"\.value\s*=|\.checked\s*=", region), (
        "失敗時に表示値を保存前の状態へ戻す書き戻しが"
        "change 契機の保存処理にありません"
    )
    assert re.search(
        r"dataset\.|previous|prevValue|oldValue|保存前", region
    ), (
        "保存前の値を控える仕組みが change 契機の保存処理に"
        "ありません（戻すには保存前の値の保持が要ります）"
    )


# --------------------------- 4. 証券会社は現行どおり（回帰ピン）


def test_broker_management_kept_as_immediate_operations(client, db):
    # Regression pin (already true today): broker management stays
    # its own immediate-operation form, outside the settings form.
    seed_settings(db)
    page = client.get("/settings").text
    assert 'id="broker-form"' in page
    assert "証券会社の追加" in page
    assert 'id="brokers"' in page
