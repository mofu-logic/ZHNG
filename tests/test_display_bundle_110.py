"""Issue #110: 小さな表示修正の束（テスト作成担当・Red）。

対象は Issue #110 の本文とコメントに残っている項目のうち、
ソートクリア（#217 へ移管済み）を除く次の5件。文言・表示の期待する
状態を、既存の流儀（描画済みページの構造テスト＋テンプレート実物の
走査）で固定する。実装はこのファイルには含まない。

1. 設定画面の「/docs を開く（Swagger UI）」を通常のリンクから
   ボタンにする。
   - swagger_enabled の間だけ、ラベル「/docs を開く（Swagger UI）」の
     <button> が描画され、<a href="/docs"> のリンクは描画されない。
   - ボタンは /docs を新しいタブで開く。配線の契約は
     window.open('/docs', ...)（ボタンの onclick 属性でも、ボタンへの
     クリックリスナーでもよいが、ページ内に window.open と '/docs'
     の組み合わせが存在すること）とする。
   - swagger 無効時はボタンもリンクも出ない（現行でも真の回帰ピン）。
2. 設定画面に保存ボタンは無い（項目ごとの即時保存へ変更。
   docs/screens/settings.md「保存の形」）。「設定を保存」ボタンも
   旧ラベル「保存」の submit ボタンも設定フォームに残らない。
   即時保存そのものの定義は
   tests/test_settings_instant_save.py が担う。
   また既存の tests/test_api.py::test_swagger_ui_gate は
   'href="/docs"' の存在を固定しており、項目1と矛盾する。
   そちらも実装工程で本仕様に合わせて書き換えること。
3. 配当・優待マスタの編集ダイアログ（openBenefitEditor）で
   「売却候補」を独立した項目にする。
   - 他の項目（優待体感額・優待内容・判断日・判断メモ）と同じく、
     項目名のラベルは mkLabel('売却候補') で作る（項目として
     分かる形）。方針チェックボックスの並びに紛れる、チェック
     ボックス＋テキストだけの裸のラベル（createTextNode('売却候補')
     をチェックボックスと並べた label）は残さない。
   - チェックボックス自体の振る舞いは不変: 初期値は
     cur.funding_target、保存値は funding_target として送られる
     （現行でも真の回帰ピン）。
   - フォームへの追加順は方針の後（現行でも真の回帰ピン）。
4. 株式イベントの追加ダイアログで、「種別」を選ぶとその種別の
   使いどころが分かる補足説明が種別に連動して切り替わる。
   補足文言の字句そのものは固定しない（実装担当が既存の種別定義
   から起こす）。固定するのは仕組み:
   - 種別セレクトの補足は、id に 'hint' を含む専用の要素に表示
     される（他の項目の .hint と取り違えないよう識別できること）。
   - 補足は種別の値（ratio / transfer / reprice / code_change /
     other_acquisition）をキーとする対応表（JS のオブジェクト
     リテラル）で定義され、5種別すべてに互いに異なる空でない
     補足が割り当てられる。
   - 既存の toggleStockEventFields（種別の change で呼ばれる
     フィールド表示切替）が、その対応表から補足要素の
     textContent を更新する。
   - 初期表示の補足は、初期選択されている種別（ratio）の
     対応表の文言と一致する。
   - 種別セレクトの選択肢とラベルは現行どおり（回帰ピン）。
5. 利用者向け文言に内部用語「基点」が残っていないことの全体確認。
   利用者向けの呼称は「保有状態」（2026-11-30／2026-12-02 決定）。
   対象は利用者向けテンプレート群（web/app/templates/*.html。
   描画結果にはダイアログや結果表示を組み立てるスクリプトも
   含まれる）と、その描画ページ。内部のコード・仕様書・ADR は
   対象外。現行では orders.html の訂正プレビューの文言に
   「基点」が残っているため、この走査は失敗する想定。

Red の確認（想定）: 項目1・2・3・4・5 の新規の期待はいずれも
現行実装に無いため AssertionError で失敗する。回帰ピンとして
置いた数件だけが現行でも合格する想定。
"""
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from conftest import seed_settings, seed_stock_holding
from test_api import KPI_PAYLOAD

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
MASTER_HTML = TEMPLATES_DIR / "master.html"
HISTORY_HTML = TEMPLATES_DIR / "orders.html"

DOCS_LABEL = "/docs を開く（Swagger UI）"
STOCK_EVENT_KINDS = [
    "ratio",
    "transfer",
    "reprice",
    "code_change",
    "other_acquisition",
]


# ------------------------------------------------------------------ 補助


class _Elements(HTMLParser):
    """Collect buttons (id + text) and anchors (href + text)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.buttons = []  # (attrs dict, text)
        self.anchors = []  # (attrs dict, text)
        self._open = None  # (tag, attrs, chunks)

    def handle_starttag(self, tag, attrs):
        if tag in ("button", "a"):
            self._open = (tag, dict(attrs), [])

    def handle_data(self, data):
        if self._open is not None:
            self._open[2].append(data)

    def handle_endtag(self, tag):
        if self._open is not None and self._open[0] == tag:
            kind, attrs, chunks = self._open
            text = "".join(chunks).strip()
            if kind == "button":
                self.buttons.append((attrs, text))
            else:
                self.anchors.append((attrs, text))
            self._open = None


def _parse(page_text):
    parser = _Elements()
    parser.feed(page_text)
    return parser


def _enable_swagger(client):
    r = client.put(
        "/api/v1/settings",
        json={**KPI_PAYLOAD, "swagger_enabled": True},
    )
    assert r.status_code == 200
    assert r.json()["swagger_enabled"] is True


def _benefit_editor_source():
    # #114 以降、判断の編集ダイアログは保有株一覧（dashboard.html）の
    # openJudgmentEditor が担う（マスタの編集は優待のみ）。
    src = (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")
    start = src.index("function openJudgmentEditor")
    end = src.index("closest('[data-edit-judgment]')")
    return src[start:end]


def _stock_event_form(page_text):
    start = page_text.index('id="stock-event-form"')
    end = page_text.index('id="stock-event-delete-overlay"')
    return page_text[start:end]


def _kind_hint_mapping(page_text):
    """{kind: hint} from JS object-literal entries 'kind': '...'."""
    mapping = {}
    for kind in STOCK_EVENT_KINDS:
        m = re.search(
            rf"['\"]{kind}['\"]\s*:\s*'([^']+)'", page_text
        ) or re.search(
            rf"['\"]{kind}['\"]\s*:\s*\"([^\"]+)\"", page_text
        )
        if m:
            mapping[kind] = m.group(1)
    return mapping


# ------------------------------------------- 1. /docs はボタンにする


def test_settings_docs_is_a_button_not_a_link(client, db):
    seed_settings(db)
    _enable_swagger(client)
    page = client.get("/settings").text
    parsed = _parse(page)
    button_texts = [text for _attrs, text in parsed.buttons]
    assert DOCS_LABEL in button_texts, (
        "with swagger enabled, the /docs opener on /settings must "
        f"be a <button> labelled {DOCS_LABEL!r}; buttons found: "
        f"{button_texts!r}"
    )
    docs_links = [
        text for attrs, text in parsed.anchors
        if attrs.get("href") == "/docs"
    ]
    assert not docs_links, (
        "the /docs opener must no longer be a plain link; found "
        f"<a href=\"/docs\"> with texts {docs_links!r}"
    )
    assert 'href="/docs"' not in page


def test_settings_docs_button_opens_docs_in_new_tab(client, db):
    seed_settings(db)
    _enable_swagger(client)
    page = client.get("/settings").text
    assert re.search(r"window\.open\(\s*['\"]/docs['\"]", page), (
        "the /docs button must be wired to open /docs (window.open "
        "with '/docs', e.g. in an onclick attribute or a click "
        "listener); no such wiring exists on the settings page"
    )


def test_settings_docs_button_hidden_while_swagger_disabled(client, db):
    # Regression pin (already true today for the link): while the
    # swagger switch is off, no /docs opener of either form appears.
    seed_settings(db)
    page = client.get("/settings").text
    parsed = _parse(page)
    assert DOCS_LABEL not in [t for _a, t in parsed.buttons]
    assert DOCS_LABEL not in [t for _a, t in parsed.anchors]
    assert 'href="/docs"' not in page


# --------------------------------- 2. 保存ボタンは置かない（即時保存）


def test_settings_save_button_label_names_settings(client, db):
    # 関数名は履歴のため残すが、期待は新仕様（保存ボタン廃止）。
    seed_settings(db)
    page = client.get("/settings").text
    assert "設定を保存" not in page, (
        "the settings page must not have a save button: settings "
        "are saved per item, immediately (docs/screens/settings.md)"
    )
    start = page.index('id="settings-form"')
    form = page[start:page.index("</form>", start)]
    assert 'type="submit"' not in form, (
        "the settings form must not contain a submit button "
        "(bulk save is replaced by per-item instant save)"
    )


# ----------------------- 3. 売却候補は独立した項目（マスタ編集）


def test_master_editor_sell_candidate_uses_field_label():
    editor = _benefit_editor_source()
    assert "mkLabel('売却候補')" in editor, (
        "the sell-candidate field in the judgment editor must be "
        "built as its own field with mkLabel('売却候補'), like the "
        "other fields (判断日 / 判断メモ), "
        "so it reads as an item of its own instead of a fourth "
        "policy checkbox"
    )


def test_master_editor_sell_candidate_is_not_a_bare_checkbox_label():
    editor = _benefit_editor_source()
    assert "createTextNode('売却候補')" not in editor, (
        "the sell candidate must not be a bare label made of the "
        "checkbox plus a '売却候補' text node; that is what makes "
        "it look like a wrapped policy checkbox"
    )
    assert not re.search(
        r"append\(fundCheck,\s*document\.createTextNode", editor
    )


def test_master_editor_sell_candidate_checkbox_behaviour_kept():
    # Regression pins (already true today): the checkbox still
    # starts from cur.funding_target, is saved as funding_target,
    # and its field is appended after the policy field.
    editor = _benefit_editor_source()
    assert "fundCheck.type = 'checkbox'" in editor
    assert "fundCheck.checked = !!cur.funding_target" in editor
    assert "funding_target: fundCheck.checked" in editor
    append = re.search(r"form\.append\(([^)]*)\)", editor)
    assert append, "the judgment editor must append its fields to the form"
    order = append.group(1)
    assert "policyLabel" in order and "fundLabel" in order
    assert order.index("policyLabel") < order.index("fundLabel")


def test_master_page_renders_sell_candidate_field_label(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    # #114 以降、売却候補の編集は保有株一覧の判断エディタにある。
    page = client.get("/").text
    assert "mkLabel('売却候補')" in page
    assert "createTextNode('売却候補')" not in page


# ----------------- 4. 株式イベントの種別の補足が種別に連動する


def test_stock_event_kind_options_kept(client, db):
    # Regression pin: the kind select keeps its five options and
    # labels, with ratio selected initially.
    seed_settings(db)
    page = client.get("/orders-and-stock-events").text
    form = _stock_event_form(page)
    select = re.search(
        r'<select name="kind" id="stock-event-kind">(.*?)</select>',
        form, re.DOTALL,
    )
    assert select, "the stock-event kind select must exist"
    options = re.findall(
        r'<option value="([^"]+)"([^>]*)>([^<]*)</option>',
        select.group(1),
    )
    assert [(v, label.strip()) for v, _a, label in options] == [
        ("ratio", "分割・併合"),
        ("transfer", "移管"),
        ("reprice", "単価付け替え"),
        ("code_change", "銘柄変更"),
        ("other_acquisition", "その他の取得"),
    ]
    selected = [v for v, attrs, _l in options if "selected" in attrs]
    assert selected == ["ratio"]


def test_stock_event_kind_hint_has_dedicated_element(client, db):
    seed_settings(db)
    page = client.get("/orders-and-stock-events").text
    form = _stock_event_form(page)
    m = re.search(r'<[^>]*id="([^"]*hint[^"]*)"[^>]*>', form)
    assert m, (
        "the kind's supplementary explanation in the stock-event "
        "add dialog must live in a dedicated element whose id "
        "contains 'hint', so the kind change can address it; the "
        "kind label currently carries only an unaddressable "
        "<span class=\"hint\">"
    )


def test_stock_event_kind_hint_mapping_covers_all_kinds(client, db):
    seed_settings(db)
    page = client.get("/orders-and-stock-events").text
    mapping = _kind_hint_mapping(page)
    assert sorted(mapping) == sorted(STOCK_EVENT_KINDS), (
        "a per-kind hint mapping must define a hint for every "
        f"kind {STOCK_EVENT_KINDS!r}; found keys "
        f"{sorted(mapping)!r}"
    )
    hints = list(mapping.values())
    assert all(len(h.strip()) >= 4 for h in hints), (
        f"every kind's hint must be a real explanation, got {hints!r}"
    )
    assert len(set(hints)) == len(hints), (
        "each kind must have its own hint (the hints must differ "
        f"per kind); got {hints!r}"
    )


def test_stock_event_kind_change_updates_hint(client, db):
    seed_settings(db)
    page = client.get("/orders-and-stock-events").text
    m = re.search(
        r"function toggleStockEventFields\(\)\s*\{(.*?)\n  \}",
        page, re.DOTALL,
    )
    assert m, "toggleStockEventFields must exist on /orders-and-stock-events"
    body = m.group(1)
    assert "hint" in body, (
        "toggleStockEventFields (run on the kind select's change) "
        "must also update the kind hint element, not only toggle "
        "the field sections"
    )
    assert "textContent" in body, (
        "the kind hint must be updated by setting the hint "
        "element's textContent from the per-kind mapping"
    )


def test_stock_event_initial_hint_matches_selected_kind(client, db):
    seed_settings(db)
    page = client.get("/orders-and-stock-events").text
    form = _stock_event_form(page)
    mapping = _kind_hint_mapping(page)
    m = re.search(
        r'<[^>]*id="[^"]*hint[^"]*"[^>]*>([^<]*)<', form
    )
    assert m, "the kind hint element must carry its initial text"
    assert mapping.get("ratio"), "the mapping must define ratio's hint"
    assert m.group(1).strip() == mapping["ratio"].strip(), (
        "the initially shown hint must be the hint of the "
        "initially selected kind (ratio), taken from the same "
        "mapping the change handler uses"
    )


# --------------------- 5. 利用者向け文言に「基点」が残っていない


def test_no_template_contains_baseline_internal_term():
    offenders = []
    for path in sorted(TEMPLATES_DIR.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        if "基点" in text:
            offenders.append(path.name)
    assert not offenders, (
        "user-facing templates must not contain the internal term "
        "基点 (the user-facing name is 保有状態); found in: "
        + ", ".join(offenders)
    )


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/orders-and-stock-events",
        "/settings",
        "/master",
        "/candidates",
        "/benefit-memos",
        "/summary",
        "/data",
        "/logs",
        "/holding-events",
    ],
)
def test_rendered_page_has_no_baseline_internal_term(client, db, path):
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get(path).text
    assert "基点" not in page, (
        f"{path} renders the internal term 基点; user-facing "
        "wording must use 保有状態 instead"
    )


# ------------- 6. 種別補足は移管先で平均取得単価に混ざる旨を含む（R-1/S-1）


def test_stock_event_reprice_hint_describes_mixing_at_closing_price(client, db):
    seed_settings(db)
    page = client.get("/orders-and-stock-events").text
    mapping = _kind_hint_mapping(page)
    hint = mapping.get("reprice", "")
    assert "終値" in hint, (
        "reprice hint must say the incoming shares are priced at "
        f"the latest closing price; got {hint!r}"
    )
    assert "混" in hint, (
        "reprice hint must say the price is mixed into the "
        "destination's average acquisition price (it does not "
        f"simply replace it); got {hint!r}"
    )
    assert "付け替" not in hint, (
        "reprice hint must not claim the average acquisition price "
        "is replaced by the closing price, because when the "
        "destination already holds the stock the closing price is "
        f"weighted-averaged in; got {hint!r}"
    )


@pytest.mark.parametrize("kind", ["transfer", "reprice", "code_change"])
def test_stock_event_transfer_hints_describe_mixing_into_destination(
    client, db, kind
):
    seed_settings(db)
    page = client.get("/orders-and-stock-events").text
    mapping = _kind_hint_mapping(page)
    hint = mapping.get(kind, "")
    assert "混" in hint, (
        f"{kind} hint must mention that the incoming shares are "
        "mixed into the destination's average acquisition price "
        f"when the destination already holds the stock; got {hint!r}"
    )
    assert "移管先" in hint and "既存" in hint, (
        f"{kind} hint must mention the case where the destination "
        f"already has an existing holding; got {hint!r}"
    )
