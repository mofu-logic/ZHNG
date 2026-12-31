"""Issue #920 操作結果のダイアログを表示しない設定。

- 設定画面の一般タブ冒頭「操作」節にスイッチ（既定OFF）と
  説明文を置く。保存は既存の設定APIに乗る。
- 共通スクリプト（base.html）は結果ダイアログに種類（kind）を
  持たせ、設定ONのときだけ成功結果を対象名入りのトーストに
  置き換える。確認・エラー・インポート結果には種類を付けない。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "web" / "app" / "templates"

KPI_PAYLOAD = dict(
    tax_rate_pct=20.315, target_dividend_total=1200000,
    target_yield_buy_pct=3.0, target_yield_now_pct=3.5,
    target_yield_portfolio_pct=4.0,
)


def _template(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


def test_setting_defaults_off_and_roundtrips(client, db):
    body = client.get("/api/v1/settings").json()
    assert body["hide_result_dialog"] is False
    r = client.put(
        "/api/v1/settings",
        json={**KPI_PAYLOAD, "hide_result_dialog": True})
    assert r.status_code == 200
    assert r.json()["hide_result_dialog"] is True
    assert client.get(
        "/api/v1/settings").json()["hide_result_dialog"] is True
    # 省略時は既定（OFF）に戻る（他の真偽設定と同じ扱い）。
    r = client.put("/api/v1/settings", json=KPI_PAYLOAD)
    assert r.json()["hide_result_dialog"] is False


def test_settings_page_has_switch_in_operation_section(client, db):
    page = client.get("/settings?tab=general").text
    assert "<h2>操作</h2>" in page
    # 一般タブ冒頭（KPI節より前）に置く。
    assert page.index("<h2>操作</h2>") < page.index("<h2>KPI</h2>")
    assert "操作結果のダイアログを表示しない" in page
    assert ("追加・削除などの成功を知らせるダイアログを省略して"
            "トーストを表示します。確認とエラーのダイアログは"
            "表示されます。") in page
    m = re.search(
        r'<input[^>]*name="hide_result_dialog"[^>]*>', page)
    assert m, "hide_result_dialog のスイッチがありません"
    assert 'class="switch"' in m.group(0)
    assert "checked" not in m.group(0)  # 既定OFF
    # 保存ペイロードに含め、他タブからの保存で上書きしない。
    assert "'hide_result_dialog'" in page
    assert "hide_result_dialog: bool(" in page


def test_base_embeds_setting_flag_on_every_page(client, db):
    page = client.get("/").text
    assert "hideResultDialog = false" in page
    client.put(
        "/api/v1/settings",
        json={**KPI_PAYLOAD, "hide_result_dialog": True})
    page = client.get("/").text
    assert "hideResultDialog = true" in page
    # 設定画面ではスイッチがONで描画される。
    settings = client.get("/settings?tab=general").text
    m = re.search(
        r'<input[^>]*name="hide_result_dialog"[^>]*>', settings)
    assert m and "checked" in m.group(0)


def test_show_dialog_replaces_only_result_kind_with_toast():
    base = _template("base.html")
    assert "kind === 'result'" in base
    assert "hideResultDialog" in base
    # トースト文面は対象名入りの message（または toastMessage）。
    assert "showToast(toastMessage || message)" in base
    # 削除・取消フロー（runDeleteFlow）の結果は種類=結果。
    flow = base[base.index("async function runDeleteFlow"):]
    flow = flow[:flow.index("\n  }")]
    assert "kind: 'result'" in flow


def test_success_dialogs_are_tagged_result():
    # 直接 showDialog する成功結果はすべて種類=結果を持つ。
    for name in ("candidates.html", "dashboard.html", "_benefit_editor.html",
                 "orders.html", "settings.html", "stock_detail.html",
                 "component_catalog.html"):
        text = _template(name)
        for m in re.finditer(
                r"title: '(?:追加しました|登録しました|訂正しました"
                r"|完了しました)'", text):
            region = text[m.start():m.start() + 400]
            assert "kind: 'result'" in region, (
                f"{name} の成功ダイアログに kind: 'result' が"
                "ありません")
    stock = _template("stock_detail.html")
    assert "AI相談を開始しました" in stock
    region = stock[stock.index("AI相談を開始しました") - 200:]
    assert "kind: 'result'" in region[:600]


def test_import_and_error_dialogs_are_not_tagged():
    # インポート結果・エラー・確認は設定によらず表示する。
    for name in ("dashboard.html", "_investment_trusts_section.html"):
        text = _template(name)
        for m in re.finditer(r"インポート結果", text):
            region = text[m.start() - 100:m.start() + 200]
            assert "kind:" not in region, (
                f"{name} のインポート結果に kind が付いています")
    base = _template("base.html")
    # apiJson のエラーダイアログに種類を付けない。
    api_region = base[base.index("async function apiJson"):]
    api_region = api_region[:api_region.index("\n  }")]
    assert "kind:" not in api_region
