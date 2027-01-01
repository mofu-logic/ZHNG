"""Issue #960: SonarQube新規指摘16件の是正を固定する。

- Web:S6843: グラフ canvas（対話要素）に非対話ロール role="img" を
  付けない。要約の読み上げ（role="img" と aria-label）は外側の div が
  担う。canvas はフォーカス可能要素のため aria-hidden は付けない
  （Web:S6825。role="img" の子は読み上げ上は提示扱いになる）。
  数値表への案内文は aria-label に残す。
- Web:S5256: 資産推移グラフの年次推移表は、静的 HTML の時点で
  固定3列の <th scope="col"> を持ち、JS 生成側の <th> にも
  scope="col" が付く。
- javascript:S7773: parseFloat / isFinite / parseInt は
  Number.parseFloat / Number.isFinite / Number.parseInt と書く
  （同じ書き方が残る注文画面・銘柄詳細画面も含む）。
- python:S8786: ai_prompt の見出し判定は等価なまま簡略化する。
  見出し下げ・コードフェンス・スキル境界・タイトル抽出の振る舞いが
  変わらないことを build_messages 経由で固定する。

既存3件（tabindex 2件、自動エスケープ無効化1件）は現行維持で
対象外。サマリーの業種グラフは role/aria-label 自体が無いため
今回の対象に含めない（提案として報告に残す）。
"""
import re
from pathlib import Path

from bs4 import BeautifulSoup

from app.core.ai_prompt import build_messages

TEMPLATES = Path(__file__).resolve().parent.parent / "web" / "app" / "templates"


def _soup(name):
    return BeautifulSoup(
        (TEMPLATES / name).read_text(encoding="utf-8"), "html.parser")


def _assert_canvas_label_on_wrapper(canvas):
    assert canvas.get("role") is None, canvas
    assert canvas.get("aria-label") is None, canvas
    assert canvas.get("aria-hidden") is None, canvas
    wrapper = canvas.parent
    assert wrapper.name == "div", canvas
    assert wrapper.get("role") == "img", canvas
    label = wrapper.get("aria-label") or ""
    assert "数値は" in label and "表" in label, label


def test_annual_trend_canvases_have_label_on_wrapper():
    soup = _soup("_annual_trend_section.html")
    canvases = soup.find_all("canvas")
    assert len(canvases) == 10
    for canvas in canvases:
        _assert_canvas_label_on_wrapper(canvas)


def test_asset_trend_canvas_has_label_on_wrapper():
    soup = _soup("asset_trend_graph.html")
    canvas = soup.find("canvas", id="trend-chart")
    assert canvas is not None
    _assert_canvas_label_on_wrapper(canvas)


def test_yearly_table_static_header_has_scope():
    soup = _soup("asset_trend_graph.html")
    table = soup.find("table", id="yearly-table")
    assert table is not None
    heads = table.find("thead").find_all("th")
    assert [th.get_text(strip=True) for th in heads] == [
        "年齢（年目）", "年間出費", "公的年金収入", "年間収入"]
    assert all(th.get("scope") == "col" for th in heads)


def test_yearly_table_generated_header_has_scope():
    text = (TEMPLATES / "asset_trend_graph.html").read_text(
        encoding="utf-8")
    generated = re.findall(r"'<th[^']*>'", text)
    assert generated, "JS生成の th が見つかりません"
    for th in generated:
        assert 'scope="col"' in th, th


def test_number_globals_use_number_namespace():
    bare = re.compile(r"(?<![\w.])(?:parseFloat|parseInt|isFinite)\s*\(")
    for name in ("asset_trend_graph.html", "orders.html",
                 "stock_detail.html"):
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        assert not bare.search(text), name
    trend = (TEMPLATES / "asset_trend_graph.html").read_text(
        encoding="utf-8")
    assert "Number.parseFloat(" in trend
    assert "Number.isFinite(" in trend
    for name in ("orders.html", "stock_detail.html"):
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        assert "Number.parseInt(" in text, name


def _user(skill, context="文脈", request=""):
    return build_messages(skill, context, request)[1]["content"]


def test_heading_demotion_unchanged():
    # スキル本文の見出しは2段下がり、6段で頭打ちになる。
    user = _user("# 題名\n# 一\n## 二\n###### 六\n####### 七\n#見出しでない")
    assert "## スキル：題名" in user
    assert "\n### 一\n" in user
    assert "\n#### 二\n" in user
    assert "\n###### 六\n" in user
    assert "\n####### 七\n" in user
    assert "\n#見出しでない" in user


def test_heading_with_extra_spaces_unchanged():
    # 空白が複数あっても見出しとして下げ、空白はそのまま残る。
    user = _user("本文\n\n#   空白多め\n##\tタブ")
    assert "###   空白多め" in user
    assert "####\tタブ" in user


def test_code_fence_headings_unchanged():
    skill = "# 題名\n\n```\n# コード内\n```\n\n# 外\n~~~\n## コード内2\n~~~"
    user = _user(skill)
    assert "\n# コード内\n" in user
    assert "\n## コード内2\n" in user
    assert "\n### 外\n" in user


def test_skill_title_and_boundary_unchanged():
    # タイトル前後の空白は除去される。
    assert _user("#   題名  \n本文").startswith("## スキル：題名")
    # 既に境目がある文面は二重に下げない。
    body = "## スキル：既存\n\n# そのまま"
    assert _user(body).startswith(body)
    # タイトルが無いスキルは ## スキル の下に見出しを下げて置く。
    assert _user("導入\n# 見出し").startswith(
        "## スキル\n\n導入\n### 見出し")
