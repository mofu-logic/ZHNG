"""Issue #788 束1-1（基盤の型）: 部品目録の基準・変種の扱いと、
インラインエラーの新設、リンク／フィルタ／見出しの定義の明記。

ルールの変更が目的の Issue として、DESIGN.md 第6節「部品目録」と
部品見本（/component-catalog）を正典化する最初の PR の仕様:

1. 「目録に書く基準」を見直す。書くのは複数画面で使う型・
   複合パターン・再利用見込みのあるもの・次に作る人が迷う
   振る舞い・仕様として固定すべき値。1画面だけの細部や文言
   そのものは書かない。
2. 変種の扱いを明記する。既存項目の変種は個別項目として足さず、
   共通部品として1つ定義し違いはパラメータで分岐する
   （共通の骨格＋パラメータ表）。意味・振る舞い・状態の寿命・
   アクセシビリティ上の意味が違うもの、パラメータの無効な
   組み合わせが増えるものは分け、切り分け理由を残す。
3. 新規項目「インラインエラー」を目録と見本の同じ位置・名称で
   追加する（「フォームのヒント」の次、「銘柄コードの入力」の前。
   入力欄に付く文の型としてヒントと並べる）。型は案B
   「枠＋薄赤地」（赤文字＋1px赤枠＋薄赤背景＋角丸＋余白）で、
   既存トークン（danger／negative、impact-high-bg 相当の薄赤地、
   rounded.md、余白の段）を使う。置き場所（対象の入力欄の直下か
   節の先頭）、消える条件（再入力・成功時）、ダイアログ／
   トースト／アラートとの使い分け、文面は理由と対処が分かる形、
   を定義する。実装クラスは .inline-error とし、見本に実物で
   描画する。既存画面のエラー表示の寄せは束4で、この PR では
   既存画面を変更しない。
4. リンク項目をパラメータ化して明記する。一般／銘柄コード外部
   （code_link）／銘柄名（銘柄詳細画面へ別タブ、rel="noopener"）。
   見本のリンク節にも銘柄名リンクの見本を足す。
5. フィルタ項目に「フィルタをクリアは主アクションの型
   （navy背景・白文字）とする。用途の違いから目立たせる。
   ソートをクリア（副アクション）とは型が違う」を明記し、
   見本のフィルタ節の説明も追随させる。
6. 見出し項目に「AI回答本文の見出しは画面見出しと意味の定義を
   分けるが、サイズは変更しない（18px）」を明記する。
"""
import re
from pathlib import Path

from bs4 import BeautifulSoup

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")
CSS = (REPO_ROOT / "web" / "app" / "static" / "app.css").read_text(
    encoding="utf-8")

ITEM = "インラインエラー"


def _section6():
    return DESIGN.split("## 6. 部品目録", 1)[1].split("\n## 7.", 1)[0]


def _catalog_items():
    return re.findall(r"^- \*\*(.+?)\*\*", _section6(), re.M)


def _preamble():
    # 目録の項目一覧より前の前文。「目録に書く基準」と変種の扱いは
    # 目録全体にかかる決まりなので、ここに置く。
    return _section6().split("\n- **ヘッダ**", 1)[0]


def _entry(item):
    section6 = _section6()
    assert f"- **{item}**" in section6, f"部品目録に「{item}」がありません"
    return section6.split(f"- **{item}**", 1)[1].split("\n- **", 1)[0]


def _catalog_section(page, heading):
    soup = BeautifulSoup(page, "html.parser")
    for h2 in soup.find_all("h2"):
        if h2.get_text(strip=True) == heading:
            body = h2.find_next_sibling("div", class_="section-body")
            assert body is not None, f"「{heading}」節の中身がありません"
            return soup, body
    raise AssertionError(f"部品見本に「{heading}」節がありません")


# ------------------------------------------------- 1. 目録に書く基準

def test_catalog_criteria_covers_composite_patterns_and_reuse():
    preamble = _preamble()
    assert "目録に書く基準" in preamble
    for phrase in (
        "複数画面で使う型",
        "複合パターン",
        "再利用見込み",
        "次に作る人が迷う振る舞い",
        "仕様として固定すべき値",
        "1画面だけの細部",
        "文言そのものは書かない",
    ):
        assert phrase in preamble, (
            f"「目録に書く基準」に「{phrase}」がありません")


# ------------------------------------------------- 2. 変種の扱い

def test_catalog_variant_rule_is_stated():
    preamble = _preamble()
    for phrase in (
        "変種は個別項目として足さず",
        "共通部品として1つ定義",
        "違いはパラメータで分岐",
        "共通の骨格",
        "パラメータ表",
        "意味・振る舞い",
        "状態の寿命",
        "アクセシビリティ上の意味",
        "無効な組み合わせ",
        "切り分け理由",
    ):
        assert phrase in preamble, f"変種の扱いに「{phrase}」がありません"


# ------------------------------------------------- 3. インラインエラー

def test_design_catalog_has_inline_error_item():
    items = _catalog_items()
    assert ITEM in items, f"部品目録に「{ITEM}」がありません: {items}"
    assert items.index(ITEM) == items.index("フォームのヒント") + 1
    assert items.index(ITEM) == items.index("銘柄コードの入力") - 1

    entry = _entry(ITEM)
    # 型は案B「枠＋薄赤地」。既存トークンで組み、実装クラスを書く。
    assert ".inline-error" in entry
    assert "1px" in entry, "1pxの赤枠であることが書かれていません"
    assert "danger" in entry or "negative" in entry, (
        "赤文字・赤枠のトークン（danger／negative）が書かれていません")
    assert "impact-high-bg" in entry, (
        "薄赤地のトークン（impact-high-bg）が書かれていません")
    assert "rounded.md" in entry, "角丸 rounded.md が書かれていません"
    # 置き場所と消える条件。
    assert "入力欄の直下" in entry
    assert "節の先頭" in entry
    assert "再入力" in entry
    assert "成功時" in entry
    # ダイアログ／トースト／アラートとの使い分け。
    for other in ("ダイアログ", "トースト", "アラート"):
        assert other in entry, f"{other}との使い分けが書かれていません"
    # 文面は理由と対処が分かる形（良いメッセージの条件）。
    assert "理由" in entry and "対処" in entry


def test_component_catalog_shows_inline_error_sample(client):
    page = client.get("/component-catalog").text
    assert "部品目録の50項目" in page

    soup, body = _catalog_section(page, ITEM)
    headings = [h.get_text(strip=True) for h in soup.find_all("h2")]
    assert headings.index(ITEM) == headings.index("フォームのヒント") + 1
    assert headings.index(ITEM) == headings.index("銘柄コードの入力") - 1

    spec = body.find("p", class_="note").get_text()
    assert "用途：" in spec and "パラメータ：" in spec

    sample = body.find(class_="inline-error")
    assert sample is not None, (
        "インラインエラーの実物（.inline-error）が見本にありません")
    assert sample.get_text(strip=True), "見本のエラー文面が空です"


def test_catalog_sections_match_design_items(client):
    # 目録と見本は節立て・並び・名称を一致させる（カラー／
    # タイポグラフィは第2節・第3節の節で、目録の項目ではない）。
    page = client.get("/component-catalog").text
    soup = BeautifulSoup(page, "html.parser")
    headings = [h.get_text(strip=True) for h in soup.find_all("h2")]
    assert headings[:2] == ["カラー", "タイポグラフィ"]
    assert headings[2:] == _catalog_items(), (
        f"見本の節と目録の項目が一致しません: {headings[2:]}")
    assert len(_catalog_items()) == 50


def test_css_defines_inline_error_with_existing_tokens():
    m = re.search(r"\.inline-error\s*\{([^}]*)\}", CSS)
    assert m, "app.css に .inline-error の定義がありません"
    rule = m.group(1)
    # 赤文字＋1px赤枠＋薄赤背景＋角丸 rounded.md（--radius-md）。
    assert re.search(
        r"color:\s*var\(--color-(danger|negative)\)", rule), rule
    assert re.search(
        r"border:\s*1px solid var\(--color-(danger|negative)\)",
        rule), rule
    assert "background: var(--color-impact-high-bg)" in rule, rule
    assert "border-radius: var(--radius-md)" in rule, rule
    # 余白は段（2・6・8・10・12・14・20px）の値だけを使う。
    padding = re.search(r"padding:\s*([^;]+);", rule)
    assert padding, f".inline-error に余白（padding）がありません: {rule}"
    values = re.findall(r"(\d+)px", padding.group(1))
    assert values and all(
        int(v) in (2, 6, 8, 10, 12, 14, 20) for v in values), (
        f"padding が余白の段の外です: {padding.group(1)}")


# ------------------------------------------------- 4. リンク

def test_design_link_item_is_parameterized():
    entry = _entry("リンク")
    # 一般／銘柄コード外部（code_link）／銘柄名の3種を分けて書く。
    assert "一般" in entry
    assert "code_link" in entry
    assert "銘柄名" in entry
    assert "銘柄詳細" in entry
    assert "別タブ" in entry
    assert 'rel="noopener"' in entry, (
        '銘柄名リンクの rel="noopener" が書かれていません')


def test_component_catalog_shows_stock_name_link_sample(client):
    page = client.get("/component-catalog").text
    _soup, body = _catalog_section(page, "リンク")
    anchors = body.find_all("a")
    # 一般のテキストリンクと銘柄コードの外部リンクは従来どおり。
    assert any(a.get("href") == "/summary" for a in anchors), anchors
    assert any(
        (a.get("href") or "").startswith("https://finance.yahoo.co.jp/")
        and a.get("target") == "_blank" for a in anchors), anchors
    # 銘柄名リンク: 銘柄詳細画面（/stocks/<コード>）へ別タブで開く。
    name_links = [
        a for a in anchors
        if re.fullmatch(r"/stocks/[^/]+", a.get("href") or "")]
    assert len(name_links) == 1, (
        f"銘柄名リンクの見本がありません: "
        f"{[a.get('href') for a in anchors]}")
    link = name_links[0]
    assert link.get("target") == "_blank", "銘柄名リンクは別タブで開きます"
    assert link.get("rel") == ["noopener"], link.get("rel")
    assert link.get_text(strip=True), "銘柄名リンクの文言が空です"


# ------------------------------------------------- 5. フィルタ

def test_design_filter_clear_is_primary_action():
    entry = _entry("フィルタ")
    assert "フィルタをクリア" in entry
    assert "主アクション" in entry, (
        "フィルタをクリアが主アクションの型であることが"
        "書かれていません")
    assert "目立たせる" in entry
    # ソートをクリア（副アクション）とは型が違うことも明記する。
    assert "ソートをクリア" in entry
    assert "副アクション" in entry
    assert "型が違う" in entry


def test_component_catalog_filter_section_follows_clear_type(client):
    page = client.get("/component-catalog").text
    _soup, body = _catalog_section(page, "フィルタ")
    text = body.get_text()
    assert "フィルタをクリア" in text
    assert "主アクション" in text, (
        "見本のフィルタ節の説明が主アクションの型に追随していません")
    assert "目立たせる" in text


# ------------------------------------------------- 6. 見出し

def test_design_heading_item_separates_ai_answer_heading():
    entry = _entry("見出し")
    assert "AI回答本文の見出し" in entry
    assert "意味の定義を分ける" in entry
    assert "サイズは変更しない" in entry
    assert "18px" in entry
