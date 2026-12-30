"""Issue #818: 実行中表示の経過起点の決め方（ルール変更）。

利用者の操作で始まる非同期処理は、押した時点を経過の起点とし、
サーバ応答・再読み込みを待たずその場で実行中表示を出す。
押した時点を持っていない表示（再読み込み・別タブ）はサーバ受付
時刻を起点とし、銘柄ごとに順に実行する処理は各銘柄の開始時点を
起点とする。画面ごとに起点がぶれないよう型に明記する。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def _design_section():
    design = _read("DESIGN.md")
    start = design.index("- **実行中表示**")
    return design[start:design.index("- **フォーム用ダイアログ**", start)]


def test_design_version_bumped_to_05():
    design = _read("DESIGN.md")
    assert "version: 0.8" in design.split("---")[1]


def test_design_defines_elapsed_origin():
    section = _design_section()
    # 押した時点を起点にし、その場で表示する
    assert "押した時点" in section
    assert "その場で" in section
    assert "再読み込みを待たず" in section
    # 段階が変わっても起点を戻さない
    assert "後ろへ戻さない" in section
    # 押した時点が無い表示はサーバ受付時刻が起点
    assert "サーバが受け付けた時刻" in section
    # 銘柄ごとに順に実行する処理は各銘柄の開始時点が起点
    assert "銘柄ごと" in section


def test_catalog_spec_describes_elapsed_origin():
    catalog = _read("web", "app", "templates", "component_catalog.html")
    start = catalog.index("<h2>実行中表示</h2>")
    section = catalog[start:catalog.index("<h2>フォーム用ダイアログ</h2>",
                                          start)]
    assert "押した時点" in section
    assert "その場で" in section
