"""アクセシビリティ: 入力コントロールへのラベル付け（Sonar 是正）。

SonarQube の Web:InputWithoutLabelCheck 等の指摘への是正を固定する
テスト。期待する振る舞い（仕様）:

1. 設定画面（/settings）の全ての入力コントロール（KPI 6項目・
   優待期限アラート日数（一般タブ）・動作ログ
   保存期間・OTel スイッチ・OTel エンドポイント・Swagger スイッチ
   （システムタブ、#567）の11件）に、
   プログラムから辿れるラベルが付いていること。
2. 銘柄詳細画面（/stocks/{code}）の対象入力（判断の判断メモ、
   判断の希望購入価格とメモ、保有状態の訂正の表の
   発生日・株数・平均取得単価、実績に合わせる表の株数・
   平均取得単価と優待 select）にラベルが付いていること。
3. 部品見本画面（/component-catalog）の対象入力（タイポグラフィ節の
   テキスト入力、入力欄節のテキスト入力・select・textarea、
   メモ入力欄の textarea、スイッチ節の2つのスイッチ、
   分類節と項目行の金額入力欄）にラベルが付いていること。
   金額入力欄の名前は実物の費用画面（「項目名の金額（単位）」）に
   そろえること（Issue #803）。
4. 注文と株式イベント画面（/orders-and-stock-events）の買い注文
   ダイアログの「方針」チェックボックス群に、グループとしての
   アクセシブルな名前（「方針」）が付いていること
   （Web:S6853 対応。現行は label 要素がコントロールを含まず
   for も無い形）。

ラベルの付け方（label 要素の for/id、label での包み込み、
aria-label、aria-labelledby）は実装担当の裁量とするため、本テストは
いずれかの方式で「プログラムから辿れるラベルが紐付いている」こと
だけを検証する。placeholder や隣接セルの見出しテキストだけでは
ラベルとはみなさない。

対象外（本ファイルに書かないもの）:
- help_tip マクロの tabindex（Web:S6845）と、テンプレート内 JS の
  parseInt/parseFloat 表記（javascript:S7773）は静的解析上の指摘で
  あり、安いテスト経路が無いため対象外とする（正典 pr-pipeline の
  留保として結果ファイルに記録する）。

流儀は tests/test_settings_data_section_body_295.py 等の
BeautifulSoup による描画済み HTML の構造確認に合わせる。
"""
from bs4 import BeautifulSoup, Tag

from conftest import seed_settings

# ------------------------------------------------------------ helpers


def _soup(page_html):
    return BeautifulSoup(page_html, "html.parser")


def _labelledby_text(el, soup):
    """aria-labelledby が指す要素群のテキスト（連結）を返す。"""
    refs = (el.get("aria-labelledby") or "").split()
    texts = []
    for ref in refs:
        target = soup.find(id=ref)
        if target is not None:
            texts.append(target.get_text(" ", strip=True))
    return " ".join(t for t in texts if t)


def _has_programmatic_label(el, soup):
    """いずれかの方式でプログラムから辿れるラベルが付いているか。

    許容する方式（実装担当の裁量）:
    - aria-label 属性（空でないこと）
    - aria-labelledby（参照先に空でないテキストがあること）
    - label 要素の for=id（ラベルに空でないテキストがあること）
    - label 要素での包み込み（ラベルに空でないテキストがあること）
    """
    if (el.get("aria-label") or "").strip():
        return True
    if _labelledby_text(el, soup):
        return True
    el_id = el.get("id")
    if el_id:
        for lab in soup.find_all("label", attrs={"for": el_id}):
            if lab.get_text(" ", strip=True):
                return True
    wrapper = el.find_parent("label")
    if wrapper is not None and wrapper.get_text(" ", strip=True):
        return True
    return False


def _describe(el):
    """失敗メッセージ用のコントロールの識別子。"""
    bits = [el.name]
    if el.get("name"):
        bits.append(f"name={el['name']}")
    if el.get("id"):
        bits.append(f"id={el['id']}")
    if el.name == "input" and el.get("type"):
        bits.append(f"type={el['type']}")
    return " ".join(bits)


def _unlabeled(controls, soup):
    return [_describe(el) for el in controls
            if not _has_programmatic_label(el, soup)]


def _form_controls(scope):
    """入力コントロール（input/select/textarea。非表示・ボタン系を除く）。"""
    controls = []
    for el in scope.find_all(["input", "select", "textarea"]):
        if el.name == "input" and (
            el.get("type") or "text"
        ) in ("hidden", "submit", "button", "reset", "image"):
            continue
        controls.append(el)
    return controls


def _section_body(soup, heading):
    """h2 見出しの節の中身（次の要素兄弟）を返す。"""
    for h in soup.find_all("h2"):
        if h.get_text(strip=True) != heading:
            continue
        for sib in h.next_siblings:
            if isinstance(sib, Tag):
                return sib
        break
    raise AssertionError(f"節「{heading}」が見当たりません")


# ------------------------------------------------------- 1. 設定画面

# 設定フォーム内の対象12件（name 属性）。
SETTINGS_FIELDS = [
    "tax_rate_pct",                # KPI: 源泉徴収税率
    "target_dividend_total",       # KPI: 目標・年間配当予想（税引き前）
    "target_dividend_after_tax",   # KPI: 目標・年間配当予想（税引き後）
    "target_monthly_dividend",     # KPI: 目標・月あたり配当（税引き後）
    "target_yield_buy_pct",        # KPI: 平均取得利回り
    "target_yield_now_pct",        # KPI: 平均配当利回り
    "target_yield_portfolio_pct",  # KPI: 配当利回り
    "benefit_deadline_alert_days",  # 優待期限アラート日数
    "log_retention_days",          # 動作ログの保存期間
    "otel_enabled",                # OTel スイッチ
    "otel_endpoint",               # OTel エンドポイント
    "swagger_enabled",             # Swagger スイッチ
]


def test_settings_all_inputs_have_labels(client, db):
    seed_settings(db)
    # 設定フォームは一般／システムの2タブに分かれる（#567）。
    tab_soups = []
    for path in ("/settings", "/settings?tab=system"):
        r = client.get(path)
        assert r.status_code == 200, r.status_code
        soup = _soup(r.text)
        form = soup.find("form", id="settings-form")
        assert form is not None, (
            "設定フォーム（id=settings-form）がありません")
        tab_soups.append((soup, form))

    missing = []
    for name in SETTINGS_FIELDS:
        found = [
            (soup, form.find(attrs={"name": name}))
            for soup, form in tab_soups
        ]
        found = [(soup, el) for soup, el in found if el is not None]
        assert found, f"設定項目 {name} の入力がありません"
        soup, el = found[0]
        if not _has_programmatic_label(el, soup):
            missing.append(name)
    assert not missing, (
        "設定画面でラベルが紐付いていない入力があります: "
        f"{missing}（label の for/id、label での包み込み、aria-label、"
        "aria-labelledby のいずれかでラベルを付けること）"
    )

    # 対象12件以外も含め、両タブのフォーム内の全入力に
    # ラベルがあること。
    unlabeled = [
        name
        for soup, form in tab_soups
        for name in _unlabeled(_form_controls(form), soup)
    ]
    assert not unlabeled, (
        f"設定フォーム内にラベルの無い入力があります: {unlabeled}"
    )


# ------------------------------------------------- 2. 銘柄詳細画面

DETAIL_CODE = "1111"
DETAIL_BROKER = "テスト証券"


def _seed_detail_stock(db):
    """保有あり・購入候補ありの銘柄を用意する。"""
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, '詳細テスト銘柄', '東証')",
        (DETAIL_CODE,),
    )
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING",
        (DETAIL_BROKER,),
    )
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s, '特定', %s, 800, 100)",
        (DETAIL_CODE, DETAIL_BROKER),
    )
    db.execute(
        "INSERT INTO candidates(code, priority) VALUES (%s, 'B')",
        (DETAIL_CODE,),
    )
    db.execute(
        "INSERT INTO stock_judgments(code, policy, memo, target_price)"
        " VALUES (%s, '優待', '下がったら買う', 950)"
        " ON CONFLICT(code) DO UPDATE SET policy = EXCLUDED.policy",
        (DETAIL_CODE,),
    )
    db.commit()


def _detail_soup(client, db):
    _seed_detail_stock(db)
    r = client.get(f"/stocks/{DETAIL_CODE}")
    assert r.status_code == 200, r.status_code
    return _soup(r.text)


def test_stock_detail_judgment_note_has_label(client, db):
    soup = _detail_soup(client, db)
    form = soup.find("form", id="judgment-form")
    assert form is not None, "判断のフォームがありません"
    el = form.find("textarea", attrs={"name": "judgment_note"})
    assert el is not None, "判断メモの textarea がありません"
    assert _has_programmatic_label(el, soup), (
        "判断の判断メモ（textarea[name=judgment_note]）に"
        "ラベルが紐付いていません"
    )


def test_stock_detail_candidate_inputs_have_labels(client, db):
    soup = _detail_soup(client, db)
    form = soup.find("form", id="judgment-form")
    assert form is not None, "判断のフォームがありません"
    targets = {
        "c_target_price": form.find(
            "input", attrs={"name": "c_target_price"}),
        "c_memo": form.find("textarea", attrs={"name": "c_memo"}),
    }
    for name, el in targets.items():
        assert el is not None, f"判断の入力 {name} がありません"
    unlabeled = _unlabeled(list(targets.values()), soup)
    assert not unlabeled, (
        "判断でラベルが紐付いていない入力があります: "
        f"{unlabeled}（希望購入価格・メモ）"
    )


def test_stock_detail_correction_inputs_have_labels(client, db):
    soup = _detail_soup(client, db)
    table = soup.find("table", id="stock-corrections")
    assert table is not None, "保有状態の訂正の表がありません"
    controls = _form_controls(table)
    names = {el.get("name") for el in controls}
    assert {"event_date", "shares", "avg_price"} <= names, (
        f"訂正の表の入力が揃っていません: {sorted(n for n in names if n)}"
    )
    unlabeled = _unlabeled(controls, soup)
    assert not unlabeled, (
        "保有状態の訂正の表でラベルが紐付いていない入力があります: "
        f"{unlabeled}（発生日・株数・平均取得単価）"
    )


def test_stock_detail_adjustment_inputs_have_labels(client, db):
    soup = _detail_soup(client, db)
    table = soup.find("table", id="stock-adjustments")
    assert table is not None, "実績に合わせる表がありません"
    controls = _form_controls(table)
    names = {el.get("name") for el in controls}
    assert {"shares", "avg_price", "benefit_status"} <= names, (
        f"実績に合わせる表の入力が揃っていません: "
        f"{sorted(n for n in names if n)}"
    )
    unlabeled = _unlabeled(controls, soup)
    assert not unlabeled, (
        "実績に合わせる表でラベルが紐付いていない入力があります: "
        f"{unlabeled}（株数・平均取得単価・優待 select）"
    )


# ------------------------------------------------- 3. 部品見本画面


def _catalog_soup(client, db):
    r = client.get("/component-catalog")
    assert r.status_code == 200, r.status_code
    return _soup(r.text)


def test_catalog_typography_input_has_label(client, db):
    soup = _catalog_soup(client, db)
    section = _section_body(soup, "タイポグラフィ")
    controls = _form_controls(section)
    assert controls, "タイポグラフィ節に入力欄がありません"
    unlabeled = _unlabeled(controls, soup)
    assert not unlabeled, (
        "タイポグラフィ節でラベルが紐付いていない入力があります: "
        f"{unlabeled}"
    )


def test_catalog_input_section_controls_have_labels(client, db):
    soup = _catalog_soup(client, db)
    section = _section_body(soup, "入力欄")
    controls = _form_controls(section)
    kinds = {el.name for el in controls}
    assert {"input", "select", "textarea"} <= kinds, (
        f"入力欄節のコントロールが揃っていません: {sorted(kinds)}"
    )
    unlabeled = _unlabeled(controls, soup)
    assert not unlabeled, (
        "入力欄節でラベルが紐付いていない入力があります: "
        f"{unlabeled}（テキスト入力・select・textarea）"
    )


def test_catalog_memo_textarea_has_label(client, db):
    soup = _catalog_soup(client, db)
    section = _section_body(soup, "メモ入力欄")
    el = section.find("textarea", id="catalog-memo")
    assert el is not None, "メモ入力欄節の textarea がありません"
    assert _has_programmatic_label(el, soup), (
        "メモ入力欄の textarea（id=catalog-memo）にラベルが"
        "紐付いていません"
    )


def test_catalog_switches_have_labels(client, db):
    soup = _catalog_soup(client, db)
    section = _section_body(soup, "スイッチ")
    switches = [
        section.find("input", attrs={"name": "catalog_switch_on"}),
        section.find("input", attrs={"name": "catalog_switch_off"}),
    ]
    assert all(el is not None for el in switches), (
        "スイッチ節のスイッチ（catalog_switch_on/off）が揃っていません"
    )
    unlabeled = _unlabeled(switches, soup)
    assert not unlabeled, (
        f"スイッチ節でラベルが紐付いていないスイッチがあります: {unlabeled}"
    )


def test_catalog_expense_amount_has_label(client, db):
    soup = _catalog_soup(client, db)
    section = _section_body(soup, "分類節と項目行")
    el = section.find("input", class_="expense-amount")
    assert el is not None, "分類節と項目行の金額入力欄がありません"
    assert _has_programmatic_label(el, soup), (
        "分類節と項目行の金額入力欄にラベルが紐付いていません"
    )
    # 実物の費用画面は「項目名の金額（単位）」という名前を付ける。
    assert el.get("aria-label") == "見本の項目の金額（円／月）", (
        "金額入力欄の名前が実物の費用画面の形"
        "（「項目名の金額（単位）」）と違います: "
        f"{el.get('aria-label')!r}"
    )


# ------------------------------------- 4. 注文ダイアログの方針グループ


def _group_accessible_name_is_policy(el, soup):
    """el 自身か祖先が「方針」というアクセシブルな名前のグループか。

    許容する方式:
    - fieldset で包み、legend のテキストが「方針」を含む
    - role="group" の要素に aria-label / aria-labelledby で
      「方針」という名前が付いている
    """
    node = el
    while node is not None and isinstance(node, Tag):
        if node.name == "fieldset":
            legend = node.find("legend")
            if legend is not None and "方針" in legend.get_text(
                " ", strip=True
            ):
                return True
        if (node.get("role") or "") == "group":
            if "方針" in (node.get("aria-label") or ""):
                return True
            if "方針" in _labelledby_text(node, soup):
                return True
        node = node.parent
    return False


def test_orders_buy_dialog_policy_group_has_accessible_name(client, db):
    r = client.get("/orders-and-stock-events")
    assert r.status_code == 200, r.status_code
    soup = _soup(r.text)
    box = soup.find(id="buy-policy-checks")
    assert box is not None, (
        "買い注文ダイアログの方針チェックボックスの置き場"
        "（id=buy-policy-checks）がありません"
    )
    assert _group_accessible_name_is_policy(box, soup), (
        "買い注文ダイアログの「方針」チェックボックス群に、グループ"
        "としてのアクセシブルな名前（「方針」）が付いていません"
        "（fieldset+legend、または role=\"group\" と aria-label / "
        "aria-labelledby でグループ名を付けること。コントロールを"
        "含まない label 要素だけでは名前にならない）"
    )
