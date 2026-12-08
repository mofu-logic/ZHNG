"""買い注文の追加ダイアログの約定状態セレクトの並びの統一（テスト作成担当）。

合意済み仕様:
- 買い注文の追加ダイアログ（buy-form）の約定状態セレクト
  （select[name="status"]）の選択肢順を、売り注文の追加ダイアログ
  （sell-form）と統一して「注文中／一部約定／約定済」にする。
  注文を追加するときは約定していないのが通常であり、先頭が
  初期選択になるため、買いの初期状態も「注文中」になる。
- 売り側は既に「注文中／一部約定／約定済」で変更しない。
  回帰防止として売り側の順序と初期選択もここで固定する。
- 約定状態セレクトはこの2か所だけ（訂正ダイアログ・約定の追加
  ダイアログには無い）という棚卸し結果も、ページ全体の
  select[name="status"] の件数で固定する。
- 初期選択の定義: option に selected が付いていればその選択肢、
  無ければ先頭の選択肢（HTML の既定の振る舞い）。

動的な付随確認（初期表示の wireStatusExecuted の sync() で、
初期状態「注文中」のとき約定株数欄が入力不可になること）は
e2e 層（tests_e2e/test_orders_dialogs_fix.py の
test_buy_dialog_initial_status_is_pending_and_executed_disabled）
で固定する。

Red の確認（想定）: 現行の買い側は「約定済／注文中／一部約定」
のため、買い側の順序と初期選択のテストだけが失敗し、売り側と
件数のガードは現行でも合格する想定。セットアップ由来のエラー
（DB 接続・スキーマ）では失敗しないこと。
"""
import re

PAGE = "/orders-and-stock-events"

EXPECTED_ORDER = ["注文中", "一部約定", "約定済"]


def _strip_tags(fragment):
    return re.sub(r"<[^>]+>", "", fragment).strip()


def _page(client):
    r = client.get(PAGE)
    assert r.status_code == 200, r.text[:400]
    return r.text


def _form_block(page, form_id):
    m = re.search(
        rf'<form[^>]*id="{form_id}"[^>]*>(.*?)</form>', page, re.S
    )
    assert m, form_id
    return m.group(1)


def _status_options(page, form_id):
    """フォーム内の約定状態セレクトの [(ラベル, selected か)] を返す。"""
    block = _form_block(page, form_id)
    m = re.search(
        r'<select[^>]*name="status"[^>]*>(.*?)</select>', block, re.S
    )
    assert m, f'select name="status" not found in {form_id!r}'
    return [
        (_strip_tags(label), "selected" in attrs)
        for attrs, label in re.findall(
            r"<option([^>]*)>(.*?)</option>", m.group(1), re.S
        )
    ]


def _initial_option(options):
    """初期選択される選択肢（selected があればそれ、無ければ先頭）。"""
    for label, selected in options:
        if selected:
            return label
    return options[0][0]


# --------------------------------------- 買い注文の追加ダイアログ


def test_buy_add_dialog_status_options_order_matches_sale(client, db):
    options = _status_options(_page(client), "buy-form")
    labels = [label for label, _ in options]
    assert labels == EXPECTED_ORDER, (
        f"買い注文の追加ダイアログの約定状態の並びは売り側と統一して "
        f"{EXPECTED_ORDER} のはず（実際: {labels}）"
    )


def test_buy_add_dialog_status_initial_selection_is_pending(client, db):
    options = _status_options(_page(client), "buy-form")
    assert _initial_option(options) == "注文中", (
        f"買い注文の追加ダイアログの約定状態の初期選択は「注文中」の"
        f"はず（実際: {_initial_option(options)}、選択肢: {options}）"
    )


# --------------------------- 売り注文の追加ダイアログ（回帰防止）


def test_sale_add_dialog_status_options_order(client, db):
    options = _status_options(_page(client), "sell-form")
    labels = [label for label, _ in options]
    assert labels == EXPECTED_ORDER, (
        f"売り注文の追加ダイアログの約定状態の並びは "
        f"{EXPECTED_ORDER} のはず（実際: {labels}）"
    )


def test_sale_add_dialog_status_initial_selection_is_pending(client, db):
    options = _status_options(_page(client), "sell-form")
    assert _initial_option(options) == "注文中", (
        f"売り注文の追加ダイアログの約定状態の初期選択は「注文中」の"
        f"はず（実際: {_initial_option(options)}、選択肢: {options}）"
    )


# ------------------------------------------------- 棚卸しの固定


def test_status_select_exists_only_in_buy_and_sale_add_dialogs(client, db):
    page = _page(client)
    selects = re.findall(r'<select[^>]*name="status"[^>]*>', page)
    assert len(selects) == 2, (
        f"約定状態セレクト（select[name=\"status\"]）は買い・売りの"
        f"追加ダイアログの2か所だけのはず（実際: {len(selects)} か所）"
    )
