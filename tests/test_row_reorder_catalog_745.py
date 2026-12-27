"""Issue #745: 行の並び替え操作（↑／↓）の部品目録・部品見本への追加。

証券会社（#741）・AIモデル接続（#763）・KPIカード（#780）の3つの
実例で揃っている形を、DESIGN.md 第6節「部品目録」と部品見本
（/component-catalog）に型として固定する。目録と見本は節立て・
並び・名称を一致させる決まりのため、どちらも「ボタン」の次、
「入力欄」の前に置く。
"""
import re
from pathlib import Path

from bs4 import BeautifulSoup

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")
ITEM = "行の並び替え操作（↑／↓）"


def _design_section6_items():
    section6 = DESIGN.split("## 6. 部品目録", 1)[1].split("\n## 7.", 1)[0]
    return re.findall(r"^- \*\*(.+?)\*\*", section6, re.M), section6


def test_design_catalog_has_row_reorder_item_after_button():
    items, section6 = _design_section6_items()
    assert ITEM in items, f"部品目録に「{ITEM}」がありません: {items}"
    assert items.index(ITEM) == items.index("ボタン") + 1
    assert items.index(ITEM) == items.index("入力欄") - 1

    entry = section6.split(f"- **{ITEM}**", 1)[1].split("\n- **", 1)[0]
    # 配置: 右端の操作列（見出しは空）の最後に、他の行内操作より
    # 右へ ↑、↓ の順で置く。間隔は余白の段の6px。
    for phrase in (
        "右端の操作列",
        "見出しは空",
        "他の行内操作",
        "↑、↓の順",
        "間隔は6px",
        ".rowbtn",
        "「◯◯を上へ」",
        "「◯◯を下へ」",
        "先頭行の↑と末尾行の↓",
        "隠さずに無効化",
        "1行だけ",
        "フォーカス",
    ):
        assert phrase in entry, f"目録の定義に「{phrase}」がありません"


def _catalog_section(page, heading):
    soup = BeautifulSoup(page, "html.parser")
    for h2 in soup.find_all("h2"):
        if h2.get_text(strip=True) == heading:
            body = h2.find_next_sibling("div", class_="section-body")
            assert body is not None, f"「{heading}」節の中身がありません"
            return soup, body
    raise AssertionError(f"部品見本に「{heading}」節がありません")


def test_component_catalog_shows_row_reorder_sample(client):
    page = client.get("/component-catalog").text
    assert "部品目録の38項目" in page  # #788 でインラインエラーが増えた

    soup, body = _catalog_section(page, ITEM)
    headings = [h.get_text(strip=True) for h in soup.find_all("h2")]
    assert headings.index(ITEM) == headings.index("ボタン") + 1
    assert headings.index(ITEM) == headings.index("入力欄") - 1

    spec = body.find("p", class_="note").get_text()
    assert "用途：" in spec and "パラメータ：" in spec

    rows = body.select("table tbody tr")
    assert len(rows) == 3, "見本は無効化の状態が見える3行であるべきです"
    expected_disabled = [(True, False), (False, False), (False, True)]
    for i, (row, disabled) in enumerate(zip(rows, expected_disabled), 1):
        name = f"見本の項目{i}"
        assert name in row.get_text()
        buttons = row.find_all("button")
        assert [b.get_text(strip=True) for b in buttons] == [
            "編集", "削除", "↑", "↓",
        ], "操作列は編集／削除／↑／↓の順であるべきです"
        assert "rowbtn" in buttons[0].get("class", [])
        assert "delbtn" in buttons[1].get("class", [])
        up, down = buttons[2], buttons[3]
        assert "rowbtn" in up.get("class", [])
        assert "rowbtn" in down.get("class", [])
        assert up.get("aria-label") == f"{name}を上へ"
        assert down.get("aria-label") == f"{name}を下へ"
        assert up.has_attr("disabled") is disabled[0]
        assert down.has_attr("disabled") is disabled[1]
        assert up.get("data-move-direction") == "up"
        assert down.get("data-move-direction") == "down"
