"""Issue #391: AI相談の回答の LaTeX 数式を KaTeX で組版表示する。

仕様（Issue #391、確定済み）:
1. KaTeX の安定版を固定し、JS／CSS／フォントを web/app/static/ に
   同梱して /static/ から配信する（Chart.js の chart.umd.min.js と
   同じ置き方）。外部 CDN には依存しない。
2. 適用対象は相談ページ（consultation.html）の回答描画のみ。
   ai_markdown.py の出力に対して KaTeX auto-render を適用する。
3. 対象デリミタは \\[ \\]（ディスプレイ）、\\( \\)（インライン）、
   $$ $$（ディスプレイ）。単一の $ は対象外。
4. 描画できない数式は原文表示（throwOnError: false 相当）。
   trust は有効化しない。

検証の方針:
- KaTeX の実レンダリング（ブラウザ実行）は対象外とし、同梱資産の
  存在・/static/ 経由の取得可否、相談ページ／テンプレート内の
  参照、auto-render 初期化のデリミタとオプションで担保する。
  実時刻・実ネットワークには依存しない。
- 回答 HTML の描画自体（ai_markdown.py の出力）は既存テスト
  （test_ai_markdown_fence_384.py、test_ai_consultation_exec.py の
  相談ページ系）がカバー済みのため、本ファイルでは追加しない。

Red の確認（想定）: 現行コードには KaTeX 資産も参照も初期化も
無いため、資産不在・参照不在・初期化不在のアサーションで失敗する。
セットアップ由来のエラー（DB 接続等）では失敗しないこと
（DB 依存のページ系は DB 不在時にスキップされる既存の流儀に従う）。
"""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main
from conftest import seed_settings
from test_ai_consultation_exec import (
    FakeAI,
    _clean_consultations,
    _seed_rich_stock,
    _start_and_wait,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "web" / "app" / "static"
TEMPLATE_PATH = (
    REPO_ROOT / "web" / "app" / "templates" / "consultation.html"
)

REF_RE = re.compile(r"""(?:href|src)\s*=\s*["']([^"']+)["']""")


# ------------------------------------------------------------ helpers

def _static_refs(html):
    return [r for r in REF_RE.findall(html) if r.startswith("/static/")]


def _katex_refs(html):
    return [r for r in _static_refs(html) if "katex" in r.lower()]


def _css_refs(html):
    return [r for r in _katex_refs(html) if r.split("?")[0].endswith(".css")]


def _js_refs(html):
    return [r for r in _katex_refs(html) if r.split("?")[0].endswith(".js")]


def _auto_render_refs(html):
    return [
        r for r in _static_refs(html)
        if "auto-render" in r.lower() or "auto_render" in r.lower()
    ]


def _template_html():
    return TEMPLATE_PATH.read_text(encoding="utf-8")


def _init_block(text):
    """renderMathInElement の呼び出しを含む断片を返す（無ければ空）。"""
    idx = text.find("renderMathInElement")
    if idx < 0:
        return ""
    return text[idx:idx + 3000]


def _normalized(block):
    # JS ソース中の "\\["（バックスラッシュのエスケープ表記）を
    # 実際のデリミタ表記 "\[" に寄せてから判定する。
    return block.replace("\\\\", "\\")


def _delimiter_values(block, side):
    norm = _normalized(block)
    return re.findall(
        side + r"""\s*:\s*["']([^"']+)["']""", norm)


def _assert_katex_refs(html):
    css = _css_refs(html)
    assert css, (
        "KaTeX の CSS への参照（/static/ 配下）がありません: "
        f"static refs={_static_refs(html)}")
    js = _js_refs(html)
    assert js, (
        "KaTeX の JS への参照（/static/ 配下）がありません: "
        f"static refs={_static_refs(html)}")
    auto = _auto_render_refs(html)
    assert auto, (
        "KaTeX auto-render の JS への参照（/static/ 配下）がありません: "
        f"static refs={_static_refs(html)}")
    for ref in css + js + auto:
        assert "://" not in ref and not ref.startswith("//"), (
            f"KaTeX 資産が外部 CDN を指しています: {ref}")


def _assert_init_options(text):
    block = _init_block(text)
    assert block, (
        "renderMathInElement による auto-render の初期化がありません")
    norm = _normalized(block)
    for delim in (r"\[", r"\]", r"\(", r"\)", "$$"):
        assert delim in norm, (
            f"auto-render のデリミタに {delim} が含まれていません: "
            f"{block[:500]}")
    assert re.search(r"throwOnError\s*:\s*false", block), (
        "auto-render の初期化に throwOnError: false がありません")
    assert not re.search(r"trust\s*:\s*true", block), (
        "auto-render の初期化で trust が有効化されています")
    assert not re.search(r"""trust\s*:\s*["']strict["']""", block), (
        "auto-render の初期化で trust が有効化されています")
    lefts = _delimiter_values(block, "left")
    rights = _delimiter_values(block, "right")
    if lefts or rights:
        assert "$" not in lefts and "$" not in rights, (
            "単一の $ がデリミタに含まれています "
            f"(left={lefts}, right={rights})")
        assert "$$" in lefts or "$$" in norm, (
            "$$ デリミタが left/right の形で確認できません")
    else:
        assert not re.search(
            r"""["']\$(?!\$)["']""", norm), (
            "単一の $ がデリミタに含まれている疑いがあります")


def _static_files():
    if not STATIC_DIR.is_dir():
        return []
    return [p for p in STATIC_DIR.rglob("*") if p.is_file()]


def _find_static(pred):
    return [p for p in _static_files() if pred(p)]


def _is_katex_css(p):
    return "katex" in p.name.lower() and p.suffix == ".css"


def _is_katex_js(p):
    return "katex" in p.name.lower() and p.suffix == ".js"


def _is_auto_render_js(p):
    name = p.name.lower()
    return ("auto-render" in name or "auto_render" in name) \
        and p.suffix == ".js"


def _static_url(path):
    return "/static/" + path.relative_to(STATIC_DIR).as_posix()


@pytest.fixture()
def static_client():
    # 静的配信は DB に触れないため、DB 付き client は使わない
    # （test_static_cache_100.py と同じ流儀）。
    return TestClient(main.app)


# ------------------------------------------- 1. テンプレート内の参照

def test_template_references_bundled_katex_css_and_js():
    _assert_katex_refs(_template_html())


def test_template_references_bundled_auto_render_js():
    html = _template_html()
    assert _auto_render_refs(html), (
        "consultation.html に auto-render への /static/ 参照が"
        f"ありません: static refs={_static_refs(html)}")


# --------------------------------- 2. auto-render 初期化の内容

def test_template_auto_render_init_has_delimiters_and_options():
    _assert_init_options(_template_html())


def test_template_auto_render_init_no_single_dollar_no_trust():
    block = _init_block(_template_html())
    assert block, (
        "renderMathInElement による auto-render の初期化がありません")
    assert not re.search(r"trust\s*:\s*true", block)
    lefts = _delimiter_values(block, "left")
    rights = _delimiter_values(block, "right")
    if lefts or rights:
        assert "$" not in lefts, f"単一 $ が left にあります: {lefts}"
        assert "$" not in rights, f"単一 $ が right にあります: {rights}"


# --------------------------------- 3. 同梱資産の存在と /static/ 取得

def test_bundled_katex_css_exists_in_static():
    found = _find_static(_is_katex_css)
    assert found, "web/app/static/ に KaTeX の CSS が同梱されていません"
    assert all(p.stat().st_size > 0 for p in found)


def test_bundled_katex_js_exists_in_static():
    found = _find_static(_is_katex_js)
    assert found, "web/app/static/ に KaTeX の JS が同梱されていません"
    assert all(p.stat().st_size > 0 for p in found)


def test_bundled_auto_render_js_exists_in_static():
    found = _find_static(_is_auto_render_js)
    assert found, (
        "web/app/static/ に KaTeX auto-render の JS が"
        "同梱されていません")
    assert all(p.stat().st_size > 0 for p in found)


def test_bundled_katex_assets_served_via_static(static_client):
    targets = (
        _find_static(_is_katex_css)
        + _find_static(_is_katex_js)
        + _find_static(_is_auto_render_js)
    )
    assert targets, "同梱された KaTeX 資産（CSS／JS）がありません"
    for path in targets:
        url = _static_url(path)
        r = static_client.get(url)
        assert r.status_code == 200, f"{url} -> {r.status_code}"
        assert len(r.content) > 0, f"{url} が空です"


def _css_font_urls(css_path):
    text = css_path.read_text(encoding="utf-8", errors="ignore")
    urls = []
    for raw in re.findall(r"url\(\s*([^)]+?)\s*\)", text):
        url = raw.strip().strip("\"'")
        if not url or url.startswith(("data:", "http:", "https:", "//")):
            continue
        urls.append(url.split("#")[0].split("?")[0])
    return urls


def test_bundled_katex_css_font_files_exist_and_served(static_client):
    css_files = _find_static(_is_katex_css)
    assert css_files, "web/app/static/ に KaTeX の CSS がありません"
    font_urls = []
    for css in css_files:
        for url in _css_font_urls(css):
            if Path(url).suffix.lower() in (".woff2", ".woff", ".ttf"):
                font_urls.append((css, url))
    assert font_urls, (
        "KaTeX の CSS がフォントファイル（woff2 等）を参照して"
        "いません。同梱漏れの疑いがあります")
    for css, url in font_urls:
        resolved = (css.parent / url).resolve()
        assert resolved.is_file(), (
            f"CSS {css.name} が参照するフォント {url} が"
            "リポジトリ内に存在しません（同梱漏れ）")
        assert resolved.stat().st_size > 0, (
            f"フォント {url} が空です")
        rel = resolved.relative_to(STATIC_DIR.resolve())
        r = static_client.get("/static/" + rel.as_posix())
        assert r.status_code == 200, (
            f"/static/{rel.as_posix()} -> {r.status_code}")
        assert len(r.content) > 0


# --------------------------------- 相談ページ（DB 依存・既存流儀）

@pytest.fixture()
def fake_ai(monkeypatch):
    return FakeAI().install(monkeypatch)


@pytest.fixture()
def consult_client(client, db):
    _clean_consultations(db)
    yield client
    _clean_consultations(db)


@pytest.fixture()
def consultation_page(consult_client, db, fake_ai):
    _seed_rich_stock(db)
    seed_settings(db)
    cid, done, _created = _start_and_wait(consult_client, db, fake_ai)
    r = consult_client.get(f"/consultations/{cid}")
    assert r.status_code == 200, r.status_code
    return r.text


def test_consultation_page_references_bundled_katex_assets(
        consultation_page):
    _assert_katex_refs(consultation_page)


def test_consultation_page_auto_render_init_options(consultation_page):
    _assert_init_options(consultation_page)
