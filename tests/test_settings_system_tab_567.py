"""設定画面にシステムタブを作る振る舞いを定義するテスト（#567、Red）。

仕様（合意済み）:

- 設定画面のタブは「一般」「AI」「システム」の順。システムタブの
  URLパラメータは ?tab=system。タブは既存部品（.tabs/.tab の
  リンク、選択中は active）を使う。
- 一般タブに残る節：KPI / 優待（データ取得節は #637 で廃止）。システムタブへ移る
  節：ログ / OpenTelemetry連携 / 開発者向け。AIタブの節は不変。
  証券会社は移行対象に挙がっていないため、一般タブに残る
  （設定項目自体は変えない）。
- パラメータなし・不正値は従来どおり一般タブを開く（既定は一般）。
- 選択中タブだけの節を描画する（サーバ側で出し分ける）。
  非選択タブの節・入力項目はHTMLに含めない。
- 一般タブ冒頭文は移行後の内容に合わせる（「アプリ全体の設定」
  という、システム／AIタブへ分かれた実態と合わない言い方を
  残さない）。システムタブにも即時保存の案内を置く。
- 保存方式（即時保存）と設定項目は変えない。システムタブでも
  設定フォーム（id="settings-form"）と失敗表示
  （id="settings-save-error-system"）を持ち、change契機で
  /api/v1/settings へ保存する配線が描画されること。一般／
  システム両タブの入力項目を合わせると従来の全項目になり、
  重複も欠落も無いこと。

節の有無は見出し（h2）の並びと入力項目の name で照合する
（tests/test_settings_tabs_419.py の流儀）。スクリプト内の
項目名の言及と区別するため、入力項目は <input> の name 属性
だけを見る。

Red の確認（想定）: 現行実装はタブが一般／AIの2つで、
?tab=system は一般タブに倒れ、ログ／OpenTelemetry連携／
開発者向けは一般タブにあるため、AssertionError で失敗する
（セットアップエラーではない）。

なお、旧配置を前提にした既存テスト（test_settings_tabs_419.py、
test_settings_data_section_body_295.py、test_api.py、
test_a11y_labels.py、test_switch_ui.py、
test_switch_alignment.py 等）の追随と docs/screens/settings.md
の更新は実装側で行う（#419 のときと同じ分担）。
"""
import re

import pytest

from conftest import seed_settings

GENERAL_SECTIONS = ["操作", "KPI", "KPIカード", "優待", "証券会社"]
AI_SECTIONS = ["AIモデル接続", "AIスキル", "要望テンプレート"]
SYSTEM_SECTIONS = ["ログ", "OpenTelemetry連携", "開発者向け"]

GENERAL_FIELDS = [
    "hide_result_dialog",
    "tax_rate_pct",
    "target_dividend_total",
    "target_dividend_after_tax",
    "target_monthly_dividend",
    "target_yield_buy_pct",
    "target_yield_now_pct",
    "target_yield_portfolio_pct",
    "benefit_deadline_alert_days",
]
SYSTEM_FIELDS = [
    "log_retention_days",
    "otel_enabled",
    "otel_endpoint",
    "swagger_enabled",
]

AI_MARKERS = [
    'id="ai-connections"',
    'id="ai-skills"',
    'id="ai-request-templates"',
]

KPI_PAYLOAD = dict(
    tax_rate_pct=20.315, target_dividend_total=1200000,
    target_yield_buy_pct=3.0, target_yield_now_pct=3.5,
    target_yield_portfolio_pct=4.0,
)


def _headings(page):
    """ページ内の h2 見出しのテキストを出現順に返す。"""
    return [
        re.sub(r"<[^>]+>", "", inner).strip()
        for inner in re.findall(r"<h2[^>]*>(.*?)</h2>", page, re.S)
    ]


def _tabs(page):
    """タブのリンクを [(ラベル, href, クラス一覧)] で出現順に返す。"""
    container = re.search(
        r'<div[^>]*class="[^"]*\btabs\b[^"]*"[^>]*>(.*?)</div>',
        page,
        re.S,
    )
    assert container, "設定画面にタブ（.tabs）がありません"
    tabs = []
    for attrs, label in re.findall(
        r"<a\b([^>]*)>(.*?)</a>", container.group(1), re.S
    ):
        classes = re.search(r'class="([^"]*)"', attrs)
        class_list = classes.group(1).split() if classes else []
        if "tab" not in class_list:
            continue
        href = re.search(r'href="([^"]*)"', attrs)
        text = re.sub(r"<[^>]+>", "", label).strip()
        tabs.append((text, href.group(1) if href else "", class_list))
    return tabs


def _assert_tabs(page, selected_label):
    tabs = _tabs(page)
    assert [label for label, _href, _cls in tabs] == [
        "一般", "AI", "システム",
    ], (
        "タブは「一般」「AI」「システム」の順であること: "
        f"{[label for label, _href, _cls in tabs]!r}"
    )
    expected_hrefs = {
        "一般": ("/settings?tab=general", "?tab=general"),
        "AI": ("/settings?tab=ai", "?tab=ai"),
        "システム": ("/settings?tab=system", "?tab=system"),
    }
    for label, href, class_list in tabs:
        assert href in expected_hrefs[label], (
            f"「{label}」タブのリンクが "
            f"{expected_hrefs[label][0]} を指していません: {href!r}"
        )
        if label == selected_label:
            assert "active" in class_list, (
                f"選択中のタブ「{label}」に active クラスがありません"
                f"（クラス: {class_list!r}）"
            )
        else:
            assert "active" not in class_list, (
                f"非選択のタブ「{label}」に active クラスが"
                "付いています"
            )


def _settings_form_fields(page):
    """設定フォーム内の <input> の name を出現順に返す。"""
    start = page.find('id="settings-form"')
    assert start >= 0, (
        '設定フォーム（id="settings-form"）がありません'
        "（即時保存の形は一般／システム両タブで共通にすること）"
    )
    end = page.index("</form>", start)
    return re.findall(
        r'<input[^>]*\bname="([^"]+)"', page[start:end]
    )


def _intro_text(page):
    """最初の節見出し（h2）より前の表示テキスト（冒頭文を含む）。"""
    head = page[page.index("<h1"):page.index("<h2")]
    return re.sub(r"<[^>]+>", "", head)


def _get(client, db, path):
    seed_settings(db)
    response = client.get(path)
    assert response.status_code == 200, (
        f"GET {path} が {response.status_code} を返しました"
    )
    return response.text


def _assert_general_tab(page):
    assert _headings(page) == GENERAL_SECTIONS, (
        "一般タブではKPI／優待／証券会社だけが"
        "見出しとして並ぶこと（ログ／OpenTelemetry連携／"
        "開発者向けはシステムタブへ移すこと）"
        f"（期待: {GENERAL_SECTIONS!r}、実際: {_headings(page)!r}）"
    )
    fields = _settings_form_fields(page)
    for name in GENERAL_FIELDS:
        assert name in fields, f"一般タブに設定項目 {name} がありません"
    for name in SYSTEM_FIELDS:
        assert name not in fields, (
            f"一般タブにシステム側の設定項目 {name} が残っています"
        )
    assert 'id="brokers"' in page, "一般タブに証券会社の一覧がありません"
    for marker in AI_MARKERS:
        assert marker not in page, (
            f"一般タブにAIの節の要素 {marker} が含まれています"
        )
    _assert_tabs(page, "一般")


def _assert_system_tab(page):
    assert _headings(page) == SYSTEM_SECTIONS, (
        "システムタブではログ／OpenTelemetry連携／開発者向け"
        "だけが見出しとして並ぶこと"
        f"（期待: {SYSTEM_SECTIONS!r}、実際: {_headings(page)!r}）"
    )
    fields = _settings_form_fields(page)
    for name in SYSTEM_FIELDS:
        assert name in fields, (
            f"システムタブに設定項目 {name} がありません"
        )
    for name in GENERAL_FIELDS:
        assert name not in fields, (
            f"システムタブに一般側の設定項目 {name} が含まれています"
            "（非選択タブの節はHTMLに含めないこと）"
        )
    assert 'id="brokers"' not in page, (
        "システムタブに証券会社の一覧が含まれています"
        "（証券会社は一般タブに残すこと）"
    )
    for marker in AI_MARKERS:
        assert marker not in page, (
            f"システムタブにAIの節の要素 {marker} が含まれています"
        )
    _assert_tabs(page, "システム")


# ---------------- 1. ?tab=system はシステムタブ


def test_settings_tab_system_opens_system_tab(client, db):
    page = _get(client, db, "/settings?tab=system")
    _assert_system_tab(page)


# ---------------- 2. 一般タブには移行後の節だけが残る


@pytest.mark.parametrize(
    "path", ["/settings", "/settings?tab=general"]
)
def test_settings_general_tab_keeps_remaining_sections(client, db, path):
    page = _get(client, db, path)
    _assert_general_tab(page)


# ---------------- 3. 不正値は一般タブに倒す（既定は一般のまま）


@pytest.mark.parametrize("tab", ["foo", ""])
def test_settings_invalid_tab_param_opens_general_tab(client, db, tab):
    page = _get(client, db, f"/settings?tab={tab}")
    _assert_general_tab(page)


# ---------------- 4. AIタブの節は不変で、タブは3つになる


def test_settings_ai_tab_sections_unchanged(client, db):
    page = _get(client, db, "/settings?tab=ai")
    assert _headings(page) == AI_SECTIONS, (
        "AIタブの節は従来どおりであること"
        f"（期待: {AI_SECTIONS!r}、実際: {_headings(page)!r}）"
    )
    for marker in AI_MARKERS:
        assert marker in page, f"AIタブに {marker} がありません"
    assert 'id="settings-form"' not in page, (
        "AIタブに設定フォームが含まれています"
    )
    _assert_tabs(page, "AI")


# ---------------- 5. 冒頭文


def test_settings_general_intro_matches_remaining_sections(client, db):
    page = _get(client, db, "/settings")
    intro = _intro_text(page)
    assert "アプリ全体" not in intro, (
        "一般タブ冒頭文に「アプリ全体の設定」という言い方が"
        "残っています（ログ等はシステムタブ、AI設定はAIタブへ"
        "分かれた実態に合わせて見直すこと）: "
        f"{intro.strip()!r}"
    )
    assert "保存" in intro and (
        "変更" in intro or "入力" in intro
    ), (
        "一般タブ冒頭文に即時保存の案内がありません: "
        f"{intro.strip()!r}"
    )


def test_settings_system_intro_has_instant_save_guidance(client, db):
    page = _get(client, db, "/settings?tab=system")
    # まずシステムタブが開いていること（一般へのフォールバックで
    # 一般タブの冒頭文を読んで合格しないようにする）。
    assert _headings(page) == SYSTEM_SECTIONS, (
        f"システムタブが開いていません: {_headings(page)!r}"
    )
    intro = _intro_text(page)
    assert "保存" in intro and (
        "変更" in intro or "入力" in intro
    ), (
        "システムタブ冒頭に即時保存の案内がありません"
        "（項目を変更するとその時点で保存される旨を置くこと）: "
        f"{intro.strip()!r}"
    )


# ---------------- 6. 即時保存と設定項目は変えない


def test_settings_system_tab_keeps_instant_save(client, db):
    page = _get(client, db, "/settings?tab=system")
    _assert_tabs(page, "システム")
    assert 'id="settings-form"' in page
    assert 'id="settings-save-error-system"' in page, (
        "システムタブに保存失敗の表示領域"
        "（id=\"settings-save-error-system\"）がありません"
    )
    assert "設定を保存" not in page, (
        "システムタブに一括保存ボタンが置かれています"
        "（即時保存のままにすること）"
    )
    assert re.search(
        r"addEventListener\(\s*['\"]change['\"]", page
    ), (
        "システムタブに change 契機の即時保存の配線がありません"
    )
    assert "/api/v1/settings" in page, (
        "システムタブの保存先が設定API（/api/v1/settings）では"
        "ありません"
    )


def test_settings_fields_split_without_loss_or_duplication(client, db):
    general = _settings_form_fields(_get(client, db, "/settings"))
    system = _settings_form_fields(
        client.get("/settings?tab=system").text
    )
    assert sorted(general + system) == sorted(
        GENERAL_FIELDS + SYSTEM_FIELDS
    ), (
        "一般／システム両タブの設定項目を合わせると従来の全項目に"
        "なること（欠落も追加も無いこと）"
        f"（一般: {general!r}、システム: {system!r}）"
    )
    assert not set(general) & set(system), (
        "同じ設定項目が両タブに重複しています: "
        f"{sorted(set(general) & set(system))!r}"
    )


def test_settings_swagger_docs_button_moves_to_system_tab(client, db):
    """開発者向けの /docs を開くボタンもシステムタブへ移る。"""
    seed_settings(db)
    r = client.put(
        "/api/v1/settings",
        json={**KPI_PAYLOAD, "swagger_enabled": True},
    )
    assert r.status_code == 200, r.status_code
    system = client.get("/settings?tab=system").text
    assert _headings(system) == SYSTEM_SECTIONS, (
        f"システムタブが開いていません: {_headings(system)!r}"
    )
    assert "/docs を開く（Swagger UI）" in system, (
        "システムタブに /docs を開くボタンがありません"
        "（開発者向けの節と一緒に移すこと）"
    )
    general = client.get("/settings").text
    assert "/docs を開く（Swagger UI）" not in general, (
        "一般タブに /docs を開くボタンが残っています"
    )
