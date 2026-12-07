"""Component catalogue unification (Issue #95 decisions).

Owner decisions recorded 2026-11-29, implemented after these tests:

- .sub and .foot merge into .note (font-size 14px, ink-sub colour).
  The inline font-size overrides on the summary updated-at line
  (15px) and the data page run status (14px) go away with it.
- The attention colour amber #d99a2b becomes a CSS token (a
  --color-* name, e.g. --color-attention) and the key points of
  the benefit-deadline alerts (the remaining-days cell on /summary
  and /benefit-memos) use it.
- h3 gets a rule in app.css at 18px, the same size as h2.
- Section bodies stop using inline padding-left:16px; a dedicated
  class carries the 16px indent. The class name is the
  implementer's choice: these tests pin only that some class with
  padding-left:16px exists in app.css and is used on the summary
  page, and that no template keeps an inline padding-left.
- Empty states wear .note, including the in-table empty row of
  the logs page. The holdings / history / master pages gain an
  empty-state message ("...まだありません。" / "...がありません。")
  when they have no data.
- button:disabled is a shared app.css rule (opacity .5, cursor
  not-allowed); the data page drops its inline disabled styling
  in both the server-rendered button and the polling script.
- _macros.html gains a Jinja macro for the external stock-code
  link (next to memo_tip), and every screen's stock code becomes
  a Yahoo quote link with rel="noopener noreferrer".
- app.css defines a base rule for plain text links (a).
- button.sub takes the border-input token for its border.
- The settings switch inset (.switch-cell padding-right) becomes
  16px (was 53px). NOTE for the implementation side: the existing
  tests/test_switch_alignment.py expectation (53px) and
  tests_e2e/test_rendering.py EXPECTED_SWITCH_INSET_PX (= 53)
  pin the old value and must be updated together with this change.
"""
import re
from pathlib import Path

import pytest

from conftest import seed_settings, seed_stock_holding

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
TEMPLATE_NAMES = sorted(p.name for p in TEMPLATES_DIR.glob("*.html"))

YAHOO_LINK = (
    r'<a href="https://finance\.yahoo\.co\.jp/quote/{code}[^"]*"'
    r'[^>]*rel="noopener noreferrer"[^>]*>{code}</a>'
)


@pytest.fixture()
def rules(client):
    # Same CSS parsing as test_button_system.py / test_switch_ui.py.
    css_text = client.get("/static/app.css").text
    pairs = []
    for selector, body in re.findall(r"([^{}]+)\{([^}]*)\}", css_text):
        sel = " ".join(selector.split()).replace('"', "")
        pairs.append((sel, body))
    return pairs


@pytest.fixture()
def css(client):
    return client.get("/static/app.css").text


def _declarations(body):
    decls = {}
    for chunk in body.split(";"):
        if ":" in chunk:
            name, value = chunk.split(":", 1)
            decls[name.strip()] = " ".join(value.split())
    return decls


def _rule(rules, *selectors):
    wanted = set(selectors)
    for sel, body in rules:
        parts = [part.strip() for part in sel.split(",")]
        if any(part in wanted for part in parts):
            return body
    raise AssertionError(f"app.css has no rule for any of {sorted(wanted)}")


def _root_vars(css_text):
    m = re.search(r":root\s*\{([^}]*)\}", css_text)
    assert m, "app.css must define the design tokens in a :root block"
    return {
        name: value.strip().lower()
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", m.group(1))
    }


def _template(name):
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def _class_tokens(text):
    tokens = set()
    for attr in re.findall(r'class="([^"]*)"', text):
        tokens.update(attr.split())
    return tokens


# ------------------------------------------------------------ .note merge


def test_note_rule_is_14px_ink_sub(rules):
    decls = _declarations(_rule(rules, ".note"))
    assert decls.get("font-size") == "14px", decls
    assert "var(--color-ink-sub)" in decls.get("color", ""), decls


def test_sub_and_foot_classes_are_gone_from_css(rules):
    # Standalone .sub / .foot selectors must be gone (merged into
    # .note). A compound selector such as button.sub -- the
    # sub-action button type, pinned separately by
    # test_button_sub_border_uses_border_input -- is a different
    # hook and does not count here.
    standalone = set()
    for sel, _body in rules:
        for part in sel.split(","):
            standalone.update(
                re.findall(r"^\.([a-zA-Z][\w-]*)$", part.strip())
            )
    assert "sub" not in standalone, ".sub must be merged into .note"
    assert "foot" not in standalone, ".foot must be merged into .note"


def _class_tokens_with_tag(text):
    """Yield (tag name, class tokens) for every element with a class."""
    for m in re.finditer(
        r'<([a-zA-Z][\w-]*)\b[^>]*\bclass="([^"]*)"', text
    ):
        yield m.group(1).lower(), m.group(2).split()


@pytest.mark.parametrize("template_name", TEMPLATE_NAMES)
def test_template_does_not_use_sub_or_foot_class(template_name):
    # The abolished classes are the standalone note/foot classes
    # .sub / .foot (merged into .note). button.sub -- the sub-action
    # button type, pinned separately by
    # test_button_sub_border_uses_border_input -- is a different,
    # legitimate hook, so only the sub token on a button element is
    # exempt here. foot has no legitimate button type, so it is
    # forbidden on every element (including <button class="foot">),
    # and sub is still forbidden on any other element (e.g. a note
    # written as <p class="sub"> or <div class="foot">).
    for tag, tokens in _class_tokens_with_tag(_template(template_name)):
        assert "foot" not in tokens, (
            f"{template_name} still uses class 'foot' on <{tag}>"
        )
        if tag == "button":
            continue
        assert "sub" not in tokens, (
            f"{template_name} still uses class 'sub' on <{tag}>"
        )


def test_summary_updated_at_uses_note_without_size_override():
    text = _template("summary.html")
    m = re.search(r"<div[^>]*>更新日時", text)
    assert m, "summary.html lost its updated-at line"
    tag = m.group(0)
    assert "note" in _class_tokens(tag), tag
    assert "font-size" not in tag, (
        "the updated-at line must take its size from .note, "
        "not from an inline font-size override"
    )


def test_data_run_status_uses_note_without_size_override():
    text = _template("data.html")
    m = re.search(r"<div[^>]*id=\"run-status\"[^>]*>", text)
    assert m, "data.html lost its run-status element"
    tag = m.group(0)
    assert "note" in _class_tokens(tag), tag
    assert "font-size" not in tag, (
        "the run status must take its size from .note, "
        "not from an inline font-size override"
    )


# ------------------------------------------------------- attention colour


def _attention_token(css_text):
    for name, value in _root_vars(css_text).items():
        if value == "#d99a2b":
            return name
    raise AssertionError(
        "app.css :root must define the attention colour #d99a2b "
        "as a --color-* token (e.g. --color-attention)"
    )


def test_attention_token_defined_as_amber(css):
    name = _attention_token(css)
    assert name.startswith("--color-"), name


@pytest.mark.parametrize("template_name", ["summary.html", "benefit_memos.html"])
def test_alert_remaining_days_uses_attention_token(rules, css, template_name):
    token = _attention_token(css)
    text = _template(template_name)
    # The cell that renders the remaining-days wording.
    m = re.search(r"<td[^>]*>\{% if [^%]*remaining_days", text)
    assert m, f"{template_name} lost its remaining-days cell"
    tag = m.group(0)
    if f"var({token})" in tag:
        return
    for cls in _class_tokens(tag):
        try:
            body = _rule(rules, "." + cls)
        except AssertionError:
            continue
        if f"var({token})" in body:
            return
    raise AssertionError(
        f"the remaining-days cell in {template_name} must be "
        f"styled with the attention token var({token}) "
        "(directly or through a class)"
    )


# --------------------------------------------------------------------- h3


def test_h3_rule_is_18px(rules):
    decls = _declarations(_rule(rules, "h3"))
    assert decls.get("font-size") == "18px", decls


# --------------------------------------------------------- section indent


def test_no_template_uses_inline_padding_left():
    offenders = [
        name for name in TEMPLATE_NAMES if "padding-left" in _template(name)
    ]
    assert not offenders, (
        "section indent must be a dedicated class, not an inline "
        f"padding-left: {offenders}"
    )


def test_indent_class_exists_and_is_used_on_summary(rules):
    indent_classes = set()
    for sel, body in rules:
        decls = _declarations(body)
        if decls.get("padding-left") == "16px":
            indent_classes.update(re.findall(r"\.([a-zA-Z][\w-]*)", sel))
    assert indent_classes, (
        "app.css must define a class carrying the section indent "
        "(padding-left: 16px)"
    )
    used = _class_tokens(_template("summary.html"))
    assert indent_classes & used, (
        f"one of the indent classes {sorted(indent_classes)} must "
        "be used on the summary page"
    )


# ------------------------------------------------------------ empty states


def test_logs_empty_row_uses_note(client, db):
    seed_settings(db)
    page = client.get("/logs").text
    m = re.search(r"<td[^>]*>ログがありません。</td>", page)
    assert m, "the logs page lost its empty-state row"
    assert "note" in _class_tokens(m.group(0)), m.group(0)


EMPTY_PAGES = [
    ("/", "holdings"),
    ("/orders-and-stock-events", "history"),
    ("/master", "master"),
]


@pytest.mark.parametrize("path,_name", EMPTY_PAGES, ids=[n for _p, n in EMPTY_PAGES])
def test_empty_page_shows_note_empty_message(client, db, path, _name):
    seed_settings(db)
    page = client.get(path).text
    m = re.search(
        r'<[^>]*class="[^"]*\bnote\b[^"]*"[^>]*>[^<]*'
        r"(まだありません。|がありません。)",
        page,
    )
    assert m, (
        f"{path} with no data must show an empty-state message "
        "('...まだありません。' / '...がありません。') styled .note"
    )


# --------------------------------------------------------- disabled button


def test_button_disabled_rule(rules):
    decls = _declarations(_rule(rules, "button:disabled"))
    assert decls.get("opacity") in (".5", "0.5"), decls
    assert decls.get("cursor") == "not-allowed", decls


def test_data_page_has_no_inline_disabled_styling():
    text = _template("data.html")
    assert "opacity" not in text, (
        "the fetch button's disabled look must come from the "
        "button:disabled rule, not inline opacity (server or JS)"
    )
    assert "style.cursor" not in text and "cursor:not-allowed" not in text, (
        "the polling script must not set the cursor inline either"
    )
    # The disabled state itself stays: the button is still
    # rendered disabled while a fetch is running.
    assert "disabled" in text


# ------------------------------------------------------------- code macro


def test_macros_file_defines_code_link_macro():
    text = _template("_macros.html")
    macros = re.findall(r"\{%\s*macro\s+(\w+)\s*\([^)]*\)\s*%\}(.*?)\{%\s*endmacro", text, re.S)
    link_macros = [
        (name, body) for name, body in macros
        if name != "memo_tip" and "finance.yahoo.co.jp/quote/" in body
    ]
    assert link_macros, (
        "_macros.html must define a Jinja macro (next to memo_tip) "
        "that renders the external stock-code link"
    )
    _name, body = link_macros[0]
    assert 'rel="noopener noreferrer"' in body, body


# ------------------------------------------------------------- code links


def _assert_code_link(page, code="9999"):
    assert re.search(YAHOO_LINK.format(code=code), page), (
        f"page must link code {code} to its Yahoo quote page "
        'with rel="noopener noreferrer"'
    )


def test_dashboard_code_is_yahoo_link(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    _assert_code_link(client.get("/").text)


def test_candidates_code_is_yahoo_link(client, db):
    seed_settings(db)
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('9999', 'テスト銘柄', '東証')"
    )
    db.execute("INSERT INTO candidates(code) VALUES ('9999')")
    db.commit()
    _assert_code_link(client.get("/candidates").text)


def test_history_code_is_yahoo_link(client, db):
    seed_settings(db)
    r = client.post(
        "/api/v1/buys", json={"code": "9999", "name": "テスト銘柄"}
    )
    assert r.status_code == 201
    _assert_code_link(client.get("/orders-and-stock-events").text)


def test_master_code_is_yahoo_link(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    _assert_code_link(client.get("/master").text)


def test_data_code_is_yahoo_link(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    _assert_code_link(client.get("/data").text)


def _seed_deadline_alert(db, client):
    # A held stock with a benefit in the master and a memo whose
    # deadline is 5 days out (inside the default 30-day window).
    from datetime import datetime, timedelta

    from app.config import JST

    seed_stock_holding(db, code="9999")
    deadline = (datetime.now(JST).date() + timedelta(days=5)).isoformat()
    r = client.put(
        "/api/v1/benefit-memos/9999", json={"deadline_1": deadline}
    )
    assert r.status_code == 200


def test_summary_code_is_yahoo_link(client, db):
    seed_settings(db)
    _seed_deadline_alert(db, client)
    _assert_code_link(client.get("/summary").text)


def test_benefit_memos_code_is_yahoo_link(client, db):
    seed_settings(db)
    _seed_deadline_alert(db, client)
    _assert_code_link(client.get("/benefit-memos").text)


# -------------------------------------------------------------- plain link


def test_plain_anchor_rule_exists(rules):
    for sel, body in rules:
        parts = [part.strip() for part in sel.split(",")]
        if "a" in parts and _declarations(body):
            return
    raise AssertionError(
        "app.css must define a base rule for plain text links (a)"
    )


# --------------------------------------------------------------- button.sub


def test_button_sub_border_uses_border_input(rules):
    decls = _declarations(_rule(rules, "button.sub"))
    border = decls.get("border", "") + " " + decls.get("border-color", "")
    assert "var(--color-border-input)" in border, decls


# ------------------------------------------------------------- switch inset


def test_switch_cell_padding_right_is_16px(rules):
    body = _rule(rules, ".switch-cell", "td.switch-cell")
    decls = _declarations(body)
    assert decls.get("padding-right") == "16px", decls
