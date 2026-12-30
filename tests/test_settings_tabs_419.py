"""設定画面を一般／AIのタブに分割する振る舞いを定義するテスト（#419、Red）。

仕様（合意済み）:

- 設定画面（/settings）を「一般」「AI」「システム」の3タブに
  分割する（システムタブは #567 で追加）。部品は
  DESIGN.md 目録の既存タブ（pill形、選択中は navy 背景に白文字、
  .tabs/.tab クラス）を使い、注文と株式イベント画面の既存パターンに
  揃える。タブはリンクで、?tab=general / ?tab=ai / ?tab=system を指す。
- 一般タブの節：KPI / 優待 / 証券会社（データ取得節は #637 で廃止）
- AIタブの節：AIモデル接続 / AIスキル / 要望テンプレート
- システムタブの節：ログ / OpenTelemetry連携 / 開発者向け
- タブ状態はURLクエリに持つ（?tab=ai / ?tab=general /
  ?tab=system）。パラメータ
  なし・不正値の場合は一般タブを開く。既定タブは一般。
- 選択中タブだけの節を描画する（サーバ側で出し分ける。ADR-008 の
  原則）。非選択タブの節はHTMLに含めない。
- 即時保存・ダイアログ編集など各節の既存挙動は不変。設定項目の
  追加・削除はしない（既存挙動は既存テストが固定しているため、
  ここでは節の出し分けだけを定義する）。

節の有無は見出し（h2）の並びと、節を代表する要素の id
（設定フォーム・証券会社の表／AI各節の表）で照合する。見出しの
文字列だけではナビゲーション等の同名の語と区別できないため。
ダイアログやスクリプトの置き場は節そのものではないので照合しない。

Red の確認（想定）: 現行実装はタブが無く全節を1画面に描画する
ため、全テストが AssertionError で失敗する（セットアップエラー
ではない）。
"""
import re

import pytest

from conftest import seed_settings, seed_stock_holding

GENERAL_SECTIONS = [
    "操作",
    "KPI",
    "KPIカード",
    "優待",
    "証券会社",
]
AI_SECTIONS = ["AIモデル接続", "AIスキル", "要望テンプレート"]

# 節を代表する要素の id（節が描画されれば必ず現れるもの）。
GENERAL_MARKERS = ['id="settings-form"', 'id="brokers"']
AI_MARKERS = [
    'id="ai-connections"',
    'id="ai-skills"',
    'id="ai-request-templates"',
]


def _headings(page):
    """ページ内の h2 見出しのテキストを出現順に返す。"""
    return [
        re.sub(r"<[^>]+>", "", inner).strip()
        for inner in re.findall(r"<h2[^>]*>(.*?)</h2>", page, re.S)
    ]


def _tabs(page):
    """タブのリンクを {ラベル: (href, クラス一覧)} で返す。

    .tabs の入れ物の中にある .tab クラスのリンクだけをタブとみなす。
    """
    container = re.search(
        r'<div[^>]*class="[^"]*\btabs\b[^"]*"[^>]*>(.*?)</div>',
        page,
        re.S,
    )
    assert container, (
        "設定画面にタブ（.tabs）がありません"
        "（「一般」「AI」「システム」の3タブに分割すること）"
    )
    tabs = {}
    for attrs, label in re.findall(
        r"<a\b([^>]*)>(.*?)</a>", container.group(1), re.S
    ):
        classes = re.search(r'class="([^"]*)"', attrs)
        class_list = classes.group(1).split() if classes else []
        if "tab" not in class_list:
            continue
        href = re.search(r'href="([^"]*)"', attrs)
        text = re.sub(r"<[^>]+>", "", label).strip()
        tabs[text] = (href.group(1) if href else "", class_list)
    return tabs


def _assert_tab_selected(page, selected_label):
    tabs = _tabs(page)
    assert set(tabs) == {"一般", "AI", "システム"}, (
        f"タブは「一般」「AI」「システム」の3つであること: {sorted(tabs)!r}"
    )
    for label, (_href, class_list) in tabs.items():
        if label == selected_label:
            assert "active" in class_list, (
                f"選択中のタブ「{label}」に active クラスがありません"
                f"（クラス: {class_list!r}）"
            )
        else:
            assert "active" not in class_list, (
                f"非選択のタブ「{label}」に active クラスが付いています"
                f"（クラス: {class_list!r}）"
            )


def _assert_general_tab(page):
    assert _headings(page) == GENERAL_SECTIONS, (
        "一般タブでは一般の節だけが見出しとして並ぶこと"
        f"（期待: {GENERAL_SECTIONS!r}、実際: {_headings(page)!r}）"
    )
    for marker in GENERAL_MARKERS:
        assert marker in page, f"一般タブに {marker} がありません"
    for marker in AI_MARKERS:
        assert marker not in page, (
            f"一般タブにAIの節の要素 {marker} が含まれています"
            "（非選択タブの節はHTMLに含めないこと）"
        )
    _assert_tab_selected(page, "一般")


def _assert_ai_tab(page):
    assert _headings(page) == AI_SECTIONS, (
        "AIタブではAIの節だけが見出しとして並ぶこと"
        f"（期待: {AI_SECTIONS!r}、実際: {_headings(page)!r}）"
    )
    for marker in AI_MARKERS:
        assert marker in page, f"AIタブに {marker} がありません"
    for marker in GENERAL_MARKERS:
        assert marker not in page, (
            f"AIタブに一般の節の要素 {marker} が含まれています"
            "（非選択タブの節はHTMLに含めないこと）"
        )
    _assert_tab_selected(page, "AI")


def _get(client, db, path):
    seed_settings(db)
    response = client.get(path)
    assert response.status_code == 200, (
        f"GET {path} が {response.status_code} を返しました"
    )
    return response.text


# ---------------- 1. パラメータなしは一般タブ（既定）


def test_settings_without_tab_param_opens_general_tab(client, db):
    page = _get(client, db, "/settings")
    _assert_general_tab(page)


# ---------------- 2. ?tab=ai はAIタブ


def test_settings_tab_ai_opens_ai_tab(client, db):
    page = _get(client, db, "/settings?tab=ai")
    _assert_ai_tab(page)


# ---------------- 3. ?tab=general は一般タブ


def test_settings_tab_general_opens_general_tab(client, db):
    page = _get(client, db, "/settings?tab=general")
    _assert_general_tab(page)


# ---------------- 4. 不正値は一般タブに倒す


@pytest.mark.parametrize("tab", ["foo", ""])
def test_settings_invalid_tab_param_opens_general_tab(client, db, tab):
    page = _get(client, db, f"/settings?tab={tab}")
    _assert_general_tab(page)


# ---------------- 5. タブのリンク先


@pytest.mark.parametrize("path", ["/settings", "/settings?tab=ai"])
def test_settings_tab_links_point_to_tab_queries(client, db, path):
    page = _get(client, db, path)
    tabs = _tabs(page)
    assert set(tabs) == {"一般", "AI", "システム"}, (
        f"タブは「一般」「AI」「システム」の3つであること: {sorted(tabs)!r}"
    )
    assert tabs["一般"][0] in ("/settings?tab=general", "?tab=general"), (
        "「一般」タブのリンクが ?tab=general を指していません: "
        f"{tabs['一般'][0]!r}"
    )
    assert tabs["AI"][0] in ("/settings?tab=ai", "?tab=ai"), (
        "「AI」タブのリンクが ?tab=ai を指していません: "
        f"{tabs['AI'][0]!r}"
    )
    assert tabs["システム"][0] in (
        "/settings?tab=system", "?tab=system"
    ), (
        "「システム」タブのリンクが ?tab=system を指していません: "
        f"{tabs['システム'][0]!r}"
    )


# ---------------- 6. 銘柄詳細のAI未登録案内はAIタブへ案内する


def test_stock_detail_ai_setup_guide_links_to_ai_tab(client, db):
    """接続・スキル未登録の案内2件は、登録先の節があるAIタブを開く。

    クエリなしの /settings は一般タブを開き、AIモデル接続／
    AIスキルの節はHTMLに含まれないため、案内先に到達できない。
    """
    seed_settings(db)
    seed_stock_holding(db)
    response = client.get("/stocks/9999")
    assert response.status_code == 200, response.status_code
    # 節の見出しから取る（サイドメニューは「AIスクリーニング」、#677）
    section = response.text[response.text.index("<h2>AI相談</h2>"):]
    assert section.count('href="/settings?tab=ai"') == 2, (
        "未登録案内2件（モデル接続・スキル）のリンクが "
        "/settings?tab=ai を指していません"
    )
    assert 'href="/settings"' not in section, (
        "未登録案内にクエリなしの /settings へのリンクが残っています"
        "（一般タブに着地し、案内先の節がありません）"
    )
