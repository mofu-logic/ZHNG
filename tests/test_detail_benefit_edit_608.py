"""銘柄詳細「配当・優待の事実」のその場編集（Issue #608、Red）。

合意済み仕様:
- 銘柄詳細「配当・優待の事実」節で、編集ボタンやダイアログは
  作らず、「判断」節と同様にその場で入力されたら保存する
  （change 契機の即時保存。保存ボタンも置かない）。
- 表の9項目の並びはそのまま（1株配当（会社予想）／配当予想の
  開示日／配当利回り（現在値）／優待の状態／権利確定月／公式URL／
  優待の内容／優待体感額／優待込み利回り（現在値））。
- 表の下の注記「配当・優待の編集は配当・優待マスタで行います。」
  は削除する。
- 編集対象は優待の状態・権利確定月（12か月チェックボックス
  6個×2段、マスタ画面と揃える）・公式URL・優待の内容・
  優待体感額。保存先は benefits。優待「あり」にしたらマスタ行
  （dividend_benefits）も作る（既存の中央入口）。
- 合意済みの見え方以外は変えない（配当・開示日・利回りは
  参照表示のまま）。

実装の契約（このテストで固定する最小限の形。判断節とマスタ画面の
既存の形に揃える）:
- 編集フォームは id="benefit-facts-form"（data-code 付き）で節内に
  置き、入力欄の name はマスタ画面の保存ペイロードと同じ
  benefit_status（select）／benefit_record_months（checkbox）／
  benefit_official_url（input type=url）／benefit_desc（テキスト
  入力）／benefit_value（input type=number、min=0）とする。
  権利確定月の各チェックボックスは「N月」ラベルで包む
  （マスタ画面の buildLabeledCheckbox と同じ形）。
- 保存は判断節と同じく change で既存 API
  PUT /api/v1/dividend-benefits/{code} へ5項目を送る。成功は
  トースト、失敗は節内の id="benefit-save-error" にサーバの理由を
  残す（判断節の saveByApi と同じ伝え方）。
- 優待の状態の選択肢は遷移制約で選べる値だけを出す（マスタ画面の
  編集ダイアログと同じ: 現在「あり」「廃止」は あり／廃止、
  それ以外は 未設定／なし／あり）。
- マスタ行が無い銘柄（購入候補のみ等）でも詳細から編集できる。
  そのため PUT は、銘柄が存在する（stocks 等に居る）限り
  マスタ行が無くても受け付ける: 「あり」なら中央入口でマスタ行を
  作り、「なし」「未設定」なら benefits だけに保存してマスタ行は
  作らない。存在しない銘柄コードは従来どおり 404 で何も作らない。
  遷移違反・入力不正は 422 で、他の項目も含め何も保存しない
  （マスタ行も作らない）。

Red の確認（想定）: 現行は参照表示のみで入力欄が無く、注記が
残り、マスタ行が無い銘柄への PUT は 404 のため、新規の期待は
AssertionError で失敗する。参照行に入力欄が無いこと、存在しない
コードの 404、不正URLの 422 の原子性は現行でも合格する回帰ピン。
"""
import json
import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from conftest import seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
DETAIL_HTML = TEMPLATES_DIR / "stock_detail.html"
APP_CSS = REPO_ROOT / "web" / "app" / "static" / "app.css"

CODE = "9999"
API = f"/api/v1/dividend-benefits/{CODE}"
OFFICIAL_URL = "https://example.co.jp/ir/benefit/"

FACT_LABELS = [
    "1株配当（会社予想）",
    "配当予想の開示日",
    "配当利回り（現在値）",
    "優待の状態",
    "権利確定月",
    "公式URL",
    "優待の内容",
    "優待体感額",
    "優待込み利回り（現在値）",
]
EDITABLE_LABELS = ["優待の状態", "権利確定月", "公式URL",
                   "優待の内容", "優待体感額"]
STATIC_LABELS = ["1株配当（会社予想）", "配当予想の開示日",
                 "配当利回り（現在値）", "優待込み利回り（現在値）"]
ALLOWED_OPTIONS = {
    "あり": {"あり", "廃止"},
    "廃止": {"あり", "廃止"},
    "なし": {"未設定", "なし", "あり"},
    "未設定": {"未設定", "なし", "あり"},
}


# ---------------------------------------------------------------- seeds

def _seed_stock(db, code=CODE, name="詳細優待テスト銘柄", price=2000):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
        (code, name),
    )
    if price is not None:
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price)"
            " VALUES (%s, '2026-01-05', %s)",
            (code, price),
        )


def _seed_benefits(db, code=CODE, status="あり", months=(3, 9),
                   url=OFFICIAL_URL, desc="食事券", value=3000):
    db.execute(
        "INSERT INTO benefits(code, benefit_status,"
        " benefit_record_months, benefit_official_url, benefit_desc,"
        " benefit_value) VALUES (%s, %s, %s, %s, %s, %s)",
        (code, status, list(months), url, desc, value),
    )


def _seed_held_with_master(db):
    """保有あり・マスタあり・優待「あり」の基準銘柄。"""
    seed_settings(db)
    _seed_stock(db)
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, '特定', 1500, 100)",
        (CODE,),
    )
    db.execute("INSERT INTO dividend_benefits(code) VALUES (%s)", (CODE,))
    _seed_benefits(db)
    db.commit()


def _seed_candidate_without_master(db, status="未設定", benefits=True):
    """購入候補のみ（マスタ行なし）の銘柄。

    #605 以降、候補銘柄は benefits 行を持つ。benefits=False は
    行がまだ無い旧データ相当で、編集で作られることを見る。
    """
    seed_settings(db)
    _seed_stock(db)
    db.execute(
        "INSERT INTO candidates(code, memo, target_price, priority)"
        " VALUES (%s, '候補メモ', 1800, 'B')",
        (CODE,),
    )
    if benefits:
        _seed_benefits(db, status=status, months=(), url=None,
                       desc=None, value=None)
    db.commit()


# ------------------------------------------------------------ page helpers

def _detail_page(client, code=CODE):
    r = client.get(f"/stocks/{code}")
    assert r.status_code == 200, r.text
    return r.text


def _facts_section(page):
    soup = BeautifulSoup(page, "html.parser")
    for h2 in soup.find_all("h2"):
        if "配当・優待の事実" in h2.get_text():
            parts = [h2]
            for sibling in h2.find_next_siblings():
                if sibling.name == "h2":
                    break
                parts.append(sibling)
            return soup, parts
    raise AssertionError("「配当・優待の事実」節がありません")


def _facts_rows(page):
    """節内の表の (項目名, 値セル) の並び。"""
    _soup, parts = _facts_section(page)
    rows = []
    for part in parts:
        for tr in part.find_all("tr"):
            th = tr.find("th")
            td = tr.find("td")
            if th is not None and td is not None:
                rows.append((th.get_text(" ", strip=True), td))
    return rows


def _fact_cell(page, label):
    for name, td in _facts_rows(page):
        if name == label:
            return td
    raise AssertionError(
        f"項目「{label}」がありません: {[n for n, _ in _facts_rows(page)]}")


def _control(page, label, name):
    td = _fact_cell(page, label)
    el = td.find(attrs={"name": name})
    assert el is not None, (
        f"「{label}」に name={name} の入力欄がありません"
        f"（その場で編集できる形にすること）: {td}")
    return el


def _status_select(page):
    return _control(page, "優待の状態", "benefit_status")


def _selected_status(page):
    select = _status_select(page)
    for option in select.find_all("option"):
        if option.has_attr("selected"):
            return option.get("value") or option.get_text(strip=True)
    raise AssertionError(f"優待の状態で選択済みの値がありません: {select}")


def _month_checkboxes(page):
    td = _fact_cell(page, "権利確定月")
    boxes = td.find_all("input", attrs={"name": "benefit_record_months"})
    assert boxes, f"権利確定月にチェックボックスがありません: {td}"
    return boxes


def _checked_months(page):
    return sorted(
        int(box["value"]) for box in _month_checkboxes(page)
        if box.has_attr("checked"))


def _input_value(page, label, name):
    el = _control(page, label, name)
    if el.name == "textarea":
        return el.get_text().strip()
    return el.get("value") or ""


def _has_programmatic_label(el, soup):
    if (el.get("aria-label") or "").strip():
        return True
    refs = (el.get("aria-labelledby") or "").split()
    if any((soup.find(id=ref) is not None
            and soup.find(id=ref).get_text(" ", strip=True))
           for ref in refs):
        return True
    el_id = el.get("id")
    if el_id and any(
            lab.get_text(" ", strip=True)
            for lab in soup.find_all("label", attrs={"for": el_id})):
        return True
    wrapper = el.find_parent("label")
    return bool(wrapper and wrapper.get_text(" ", strip=True))


def _stored(db, code=CODE):
    row = db.execute(
        "SELECT benefit_status, benefit_record_months,"
        " benefit_official_url, benefit_desc, benefit_value"
        " FROM benefits WHERE code = %s",
        (code,),
    ).fetchone()
    if row is None:
        return None
    months = row["benefit_record_months"]
    if isinstance(months, str):
        months = json.loads(months) if months else []
    return dict(
        benefit_status=row["benefit_status"],
        benefit_record_months=list(months or []),
        benefit_official_url=row["benefit_official_url"],
        benefit_desc=row["benefit_desc"],
        benefit_value=(float(row["benefit_value"])
                       if row["benefit_value"] is not None else None),
    )


def _master_exists(db, code=CODE):
    return db.execute(
        "SELECT 1 FROM dividend_benefits WHERE code = %s", (code,)
    ).fetchone() is not None


# ------------------------------------------------------------ 節の形

def test_facts_labels_order_unchanged_and_note_removed(client, db):
    _seed_held_with_master(db)
    page = _detail_page(client)
    labels = [name for name, _td in _facts_rows(page)]
    assert labels == FACT_LABELS, labels
    # 注記はリンクを挟むため、タグを落としたテキストで見る。
    text = BeautifulSoup(page, "html.parser").get_text("", strip=True)
    assert "配当・優待の編集は配当・優待マスタで行います" not in text, (
        "表の下の注記が残っています（詳細で編集できるため削除すること）")


def test_facts_section_has_form_without_button_or_dialog(client, db):
    _seed_held_with_master(db)
    page = _detail_page(client)
    soup, parts = _facts_section(page)
    form = None
    for part in parts:
        form = part if part.name == "form" and \
            part.get("id") == "benefit-facts-form" else \
            part.find("form", id="benefit-facts-form")
        if form is not None:
            break
    assert form is not None, (
        "「配当・優待の事実」節に id=benefit-facts-form の"
        "編集フォームがありません（判断節と同じその場編集にすること）")
    assert form.get("data-code") == CODE, form
    section_html = "".join(str(part) for part in parts)
    assert "<button" not in section_html, (
        "節内にボタンがあります（編集ボタン・保存ボタンは作らない）")
    assert "<dialog" not in section_html
    assert "data-edit-benefit" not in section_html
    # 失敗表示の置き場（判断節の judgment-save-error と同じ形）
    assert soup.find(id="benefit-save-error") is not None, (
        "保存失敗の表示先 id=benefit-save-error がありません")


def test_static_rows_have_no_inputs(client, db):
    _seed_held_with_master(db)
    page = _detail_page(client)
    for label in STATIC_LABELS:
        td = _fact_cell(page, label)
        assert td.find(["input", "select", "textarea"]) is None, (
            f"参照表示の「{label}」に入力欄があります: {td}")


# ------------------------------------------------------------ 入力欄と初期値

def test_editable_controls_show_stored_values(client, db):
    _seed_held_with_master(db)
    page = _detail_page(client)
    soup, _parts = _facts_section(page)

    select = _status_select(page)
    assert select.name == "select", select
    assert _selected_status(page) == "あり"
    assert not select.has_attr("disabled")

    assert _checked_months(page) == [3, 9]

    url_input = _control(page, "公式URL", "benefit_official_url")
    assert url_input.name == "input" and url_input.get("type") == "url", \
        url_input
    assert url_input.get("value") == OFFICIAL_URL

    assert _input_value(page, "優待の内容", "benefit_desc") == "食事券"

    value_input = _control(page, "優待体感額", "benefit_value")
    assert value_input.name == "input" \
        and value_input.get("type") == "number", value_input
    assert value_input.get("min") == "0", value_input
    assert float(value_input.get("value")) == 3000

    for label, name in [
            ("優待の状態", "benefit_status"),
            ("公式URL", "benefit_official_url"),
            ("優待の内容", "benefit_desc"),
            ("優待体感額", "benefit_value")]:
        el = _control(page, label, name)
        assert not el.has_attr("disabled"), f"「{label}」が編集不可です"
        assert _has_programmatic_label(el, soup), (
            f"「{label}」の入力欄にプログラムから辿れるラベルが"
            "ありません（既存入力欄の a11y の形に揃えること）")


def test_record_months_are_twelve_checkboxes_six_by_two(client, db):
    _seed_held_with_master(db)
    page = _detail_page(client)
    boxes = _month_checkboxes(page)
    assert len(boxes) == 12, boxes
    assert [int(box["value"]) for box in boxes] == list(range(1, 13))
    for box in boxes:
        assert box.get("type") == "checkbox", box
        assert not box.has_attr("disabled"), box
        label = box.find_parent("label")
        text = label.get_text(" ", strip=True) if label else ""
        assert text == f"{box['value']}月", (
            f"権利確定月のラベルが「{box['value']}月」ではありません: "
            f"{box}")
    # 6個×2段（マスタ画面と同じ6列グリッド指定が節内か CSS にある）
    _soup, parts = _facts_section(page)
    section_html = "".join(str(part) for part in parts)
    css = APP_CSS.read_text(encoding="utf-8") if APP_CSS.exists() else ""
    assert re.search(r"repeat\(\s*6\b", section_html + css), (
        "権利確定月を6個×2段に並べる6列グリッド指定がありません"
        "（マスタ画面と揃えること）")


@pytest.mark.parametrize("status", ["あり", "廃止", "なし", "未設定"])
def test_status_options_are_transition_allowed_only(client, db, status):
    seed_settings(db)
    _seed_stock(db)
    if status in ("あり", "廃止"):
        db.execute(
            "INSERT INTO dividend_benefits(code) VALUES (%s)", (CODE,))
    _seed_benefits(db, status=status)
    db.commit()
    page = _detail_page(client)
    select = _status_select(page)
    options = {
        option.get("value") or option.get_text(strip=True)
        for option in select.find_all("option")
    }
    assert options == ALLOWED_OPTIONS[status], (
        f"現在の状態「{status}」で選べる値が遷移制約と違います: "
        f"{options}（マスタ画面の編集ダイアログと揃えること）")
    assert _selected_status(page) == status


def test_editable_when_candidate_only_without_master(client, db):
    _seed_candidate_without_master(db, status="なし")
    page = _detail_page(client)
    assert _selected_status(page) == "なし"
    assert _checked_months(page) == []
    assert _input_value(page, "公式URL", "benefit_official_url") == ""
    assert _input_value(page, "優待の内容", "benefit_desc") == ""
    assert _input_value(page, "優待体感額", "benefit_value") == ""
    for label in EDITABLE_LABELS:
        td = _fact_cell(page, label)
        for el in td.find_all(["input", "select", "textarea"]):
            assert not el.has_attr("disabled"), (
                f"購入候補のみの銘柄で「{label}」が編集不可です: {el}")


def test_unset_without_benefits_row_shows_unset(client, db):
    _seed_candidate_without_master(db, benefits=False)
    page = _detail_page(client)
    assert _selected_status(page) == "未設定"
    assert _checked_months(page) == []


# ------------------------------------------------------------ 即時保存の配線

def test_change_saves_via_existing_api_with_all_fields():
    src = DETAIL_HTML.read_text(encoding="utf-8")
    script = src[src.index("<script"):]
    assert "benefit-facts-form" in script, (
        "詳細テンプレートのスクリプトに benefit-facts-form の"
        "配線がありません")
    form_script = script[script.index("benefit-facts-form"):]
    assert re.search(r"addEventListener\(\s*['\"]change['\"]",
                     form_script), (
        "入力されたら保存する change 契機の配線がありません"
        "（判断節と同じ即時保存にすること）")
    assert "/api/v1/dividend-benefits/" in form_script, (
        "保存先が既存 API PUT /api/v1/dividend-benefits/{code} "
        "ではありません")
    for field in ("benefit_status", "benefit_record_months",
                  "benefit_official_url", "benefit_desc",
                  "benefit_value"):
        assert field in form_script, (
            f"保存ペイロードに {field} がありません")
    assert "benefit-save-error" in form_script, (
        "保存失敗を benefit-save-error へ出す配線がありません")
    assert "saveByApi" in form_script or "showToast" in form_script, (
        "保存成功のトースト（判断節と同じ伝え方）がありません")


# ------------------------------------------------------------ 保存（API）

def test_put_ari_without_master_creates_master_and_saves(client, db):
    """候補のみ銘柄で「あり」にしたらマスタ行も作られ、全項目が
    benefits に保存されて詳細・マスタの両方に反映される。"""
    _seed_candidate_without_master(db, status="未設定")
    assert not _master_exists(db)
    r = client.put(API, json={
        "benefit_status": "あり",
        "benefit_record_months": [9, 3],
        "benefit_official_url": OFFICIAL_URL,
        "benefit_desc": "食事券",
        "benefit_value": 3000,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["benefit_status"] == "あり", body
    assert body["benefit_record_months"] == [3, 9], body
    assert body["benefit_official_url"] == OFFICIAL_URL, body
    assert body["benefit_desc"] == "食事券", body
    assert body["benefit_value"] == 3000, body
    assert _stored(db) == {
        "benefit_status": "あり",
        "benefit_record_months": [3, 9],
        "benefit_official_url": OFFICIAL_URL,
        "benefit_desc": "食事券",
        "benefit_value": 3000.0,
    }
    assert _master_exists(db), (
        "優待「あり」にしてもマスタ行（dividend_benefits）が"
        "作られていません（既存の中央入口で作ること）")
    got = client.get(API)
    assert got.status_code == 200, got.text
    assert got.json()["benefit_status"] == "あり"
    page = _detail_page(client)
    assert _selected_status(page) == "あり"
    assert _checked_months(page) == [3, 9]
    assert _input_value(page, "優待の内容", "benefit_desc") == "食事券"


@pytest.mark.parametrize("status", ["なし", "未設定"])
def test_put_non_ari_without_master_saves_benefits_only(
        client, db, status):
    """「なし」「未設定」の編集は benefits にだけ保存し、
    マスタ行は作らない（優待の無い銘柄でマスタを汚さない）。"""
    _seed_candidate_without_master(db, status="未設定")
    r = client.put(API, json={
        "benefit_status": status,
        "benefit_record_months": [3],
        "benefit_official_url": OFFICIAL_URL,
        "benefit_desc": "確認中",
        "benefit_value": 1000,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["benefit_status"] == status, body
    assert body["benefit_record_months"] == [3], body
    assert body["benefit_desc"] == "確認中", body
    assert _stored(db)["benefit_status"] == status
    assert _stored(db)["benefit_desc"] == "確認中"
    assert not _master_exists(db), (
        f"優待「{status}」でマスタ行が作られています")
    page = _detail_page(client)
    assert _selected_status(page) == status
    assert _checked_months(page) == [3]


def test_put_without_benefits_row_creates_it(client, db):
    _seed_candidate_without_master(db, benefits=False)
    r = client.put(API, json={
        "benefit_status": "なし",
        "benefit_record_months": [],
        "benefit_official_url": None,
        "benefit_desc": "優待なしを確認",
        "benefit_value": None,
    })
    assert r.status_code == 200, r.text
    assert _stored(db) is not None, "benefits 行が作られていません"
    assert _stored(db)["benefit_status"] == "なし"
    assert _stored(db)["benefit_desc"] == "優待なしを確認"
    assert not _master_exists(db)


def test_put_rejected_transition_without_master_saves_nothing(
        client, db):
    """未設定→廃止は遷移違反。422 で、同時に送った他の項目も
    保存されず、マスタ行も作られない。"""
    _seed_candidate_without_master(db, status="未設定")
    r = client.put(API, json={
        "benefit_status": "廃止",
        "benefit_record_months": [3, 9],
        "benefit_official_url": OFFICIAL_URL,
        "benefit_desc": "保存されてはいけない内容",
        "benefit_value": 3000,
    })
    assert r.status_code == 422, r.text
    stored = _stored(db)
    assert stored["benefit_status"] == "未設定", stored
    assert stored["benefit_desc"] is None, stored
    assert stored["benefit_record_months"] == [], stored
    assert not _master_exists(db)


def test_put_invalid_url_with_ari_creates_nothing(client, db):
    """入力不正（公式URL）のときは「あり」でも何も保存せず、
    マスタ行も作らない（検証を保存より先に行う）。"""
    _seed_candidate_without_master(db, status="未設定")
    r = client.put(API, json={
        "benefit_status": "あり",
        "benefit_record_months": [3],
        "benefit_official_url": "javascript:alert(1)",
        "benefit_desc": "食事券",
        "benefit_value": 3000,
    })
    assert r.status_code == 422, r.text
    stored = _stored(db)
    assert stored["benefit_status"] == "未設定", stored
    assert stored["benefit_desc"] is None, stored
    assert not _master_exists(db)


def test_put_unknown_code_is_404_and_creates_nothing(client, db):
    seed_settings(db)
    db.commit()
    r = client.put("/api/v1/dividend-benefits/9998", json={
        "benefit_status": "あり",
        "benefit_desc": "食事券",
        "benefit_value": 3000,
    })
    assert r.status_code == 404, r.text
    assert _stored(db, "9998") is None
    assert not _master_exists(db, "9998")


def test_clearing_fields_reflected_on_detail(client, db):
    """その場編集で空にした項目（月・URL・内容・体感額）は
    クリアとして保存され、詳細の入力欄も空になる。"""
    _seed_held_with_master(db)
    r = client.put(API, json={
        "benefit_status": "あり",
        "benefit_record_months": [],
        "benefit_official_url": None,
        "benefit_desc": None,
        "benefit_value": None,
    })
    assert r.status_code == 200, r.text
    stored = _stored(db)
    assert stored["benefit_record_months"] == [], stored
    assert stored["benefit_official_url"] is None, stored
    assert stored["benefit_desc"] is None, stored
    assert stored["benefit_value"] is None, stored
    page = _detail_page(client)
    assert _selected_status(page) == "あり"
    assert _checked_months(page) == []
    assert _input_value(page, "公式URL", "benefit_official_url") == ""
    assert _input_value(page, "優待の内容", "benefit_desc") == ""
    assert _input_value(page, "優待体感額", "benefit_value") == ""


@pytest.mark.parametrize("value", [1234567, 12345.67])
def test_large_benefit_value_not_rounded_on_unrelated_edit(
        client, db, value):
    """体感額の描画で精度を落とさない（レビュー要対応）。

    保存は5項目一括送信のため、入力欄の描画が丸められていると、
    体感額に触れていない編集でも丸めた値が送られて保存値が
    無言で上書きされる。大きな整数・小数を含む値で、内容だけを
    編集しても体感額が変わらないことを見る。
    """
    _seed_held_with_master(db)
    db.execute(
        "UPDATE benefits SET benefit_value = %s WHERE code = %s",
        (value, CODE),
    )
    db.commit()
    page = _detail_page(client)
    rendered = _input_value(page, "優待体感額", "benefit_value")
    # JS と同じ5項目一括送信。体感額は入力欄の値をそのまま送り、
    # 変更するのは内容だけ。
    r = client.put(API, json={
        "benefit_status": _selected_status(page),
        "benefit_record_months": _checked_months(page),
        "benefit_official_url": _input_value(
            page, "公式URL", "benefit_official_url") or None,
        "benefit_desc": "新しい内容",
        "benefit_value": float(rendered),
    })
    assert r.status_code == 200, r.text
    stored = _stored(db)
    assert stored["benefit_desc"] == "新しい内容", stored
    assert stored["benefit_value"] == value, (
        f"体感額に触れていない編集で保存値が変わりました: "
        f"{value} -> {stored['benefit_value']}"
        f"（描画された入力欄の値: {rendered!r}）")
