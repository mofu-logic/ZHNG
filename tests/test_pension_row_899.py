"""Issue #899: 年金資産を案Bの列幅にし公的年金の文言を1行に整理する。

- 項目名欄170px・金額欄110px・掛け金欄90px（資産・費用で共有する
  入力欄クラス。全分類で同じ幅）。
- 公的年金の単位は「円／月」だけ。
- 補助文は「65歳時点の受給見込額：年額換算 ○○円／年
  （○○万円／年）（小計に含めません）」の1行にまとめ、項目名の
  下の補助文と「65歳時点の年額換算」の重複をなくす。年額換算の
  金額表示は残し、この行は折り返しを許す（nowrapにしない）。
"""
import re
from pathlib import Path

from bs4 import BeautifulSoup

REPO_ROOT = Path(__file__).resolve().parent.parent
CSS = (REPO_ROOT / "web" / "app" / "static" / "app.css").read_text(
    encoding="utf-8")


def _rule(selector):
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert m, f"app.css must define {selector}"
    return m.group(1)


def test_input_widths_plan_b():
    assert "width: 170px" in _rule(".asset-name, .expense-name")
    assert "width: 110px" in _rule(".asset-amount, .expense-amount")
    assert "width: 90px" in _rule(".contrib-amount")


def test_annual_conv_line_may_wrap():
    rule = _rule(".asset-annual-conv")
    assert "nowrap" not in rule


def test_public_pension_wording_one_line(client):
    r = client.get("/assets")
    assert r.status_code == 200, r.text
    soup = BeautifulSoup(r.text, "html.parser")
    row = soup.select_one("tr[data-kind='public_pension']")
    assert row is not None
    # 項目名の下の補助文は無くす（年額換算の行へ統合）
    assert row.select_one(".asset-item-sub") is None
    # 単位は「円／月」だけ
    units = [s.get_text(strip=True) for s in row.select(".asset-unit")]
    assert units == ["円／月"]
    # 補助文は1行にまとめ、重複する「65歳時点」は1回だけ
    annual = row.select_one("[data-pension-annual]")
    assert annual is not None
    text = " ".join(annual.get_text().split())
    assert text.startswith("65歳時点の受給見込額：年額換算 ")
    assert text.endswith("円／年（0万円／年）（小計に含めません）") \
        or "円／年（" in text
    assert text.count("65歳時点") == 1
    assert text.count("（小計に含めません）") == 1
    assert "65歳時点の年額換算" not in row.get_text()
    # 読み上げ名は従来どおり意味が分かる形を保つ
    assert row.select_one(
        'input[aria-label="公的年金の65歳時点の受給見込額（円／月）"]'
    ) is not None
