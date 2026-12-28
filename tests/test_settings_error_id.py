"""設定画面のエラー表示 id 重複の手当て。

一般タブとシステムタブで同じ id="settings-save-error" が
テンプレートに2か所あり、getElementById の出先が曖昧だった。
タブごとに id を分け（-general / -system）、保存スクリプトは
表示中のタブの要素へ、KPIカードのスクリプトは一般タブの要素へ
出す。
"""
import re
from pathlib import Path

TEMPLATE = (Path(__file__).resolve().parent.parent
            / "web" / "app" / "templates" / "settings.html")


def test_error_ids_are_unique_per_tab():
    text = TEMPLATE.read_text(encoding="utf-8")
    ids = re.findall(r'id="(settings-save-error[^"]*)"', text)
    assert sorted(ids) == [
        "settings-save-error-general",
        "settings-save-error-system",
    ], ids


def test_each_tab_renders_its_own_error_area(client, db):
    general = client.get("/settings?tab=general").text
    assert 'id="settings-save-error-general"' in general
    assert 'id="settings-save-error-system"' not in general
    system = client.get("/settings?tab=system").text
    assert 'id="settings-save-error-system"' in system
    assert 'id="settings-save-error-general"' not in system
