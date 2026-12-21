"""優待の権利確定月・公式優待ページURLの手入力（Issue #579）。

仕様:
- 優待の権利確定月（複数月可）と公式優待ページURLを、配当・優待
  マスタで手入力できる。手入力の正は benefits テーブル。
- 入力UI: 権利確定月は12か月のチェックボックス2段（6個×2段）。
- 銘柄詳細「配当・優待の事実」の項目順は
  1株配当（会社予想）・配当予想の開示日・配当利回り（現在値）・
  優待の状態・権利確定月・公式URL・優待の内容・優待体感額・
  優待込み利回り（現在値）。
- 銘柄詳細ではその場編集の入力欄で出す（Issue #608）: 権利確定月は
  保存済みの月がチェックされた12か月チェックボックス、公式URLは
  URL入力欄の値。未入力はチェックなし・空欄。

APIのフィールド名は benefit_record_months（1〜12の整数の配列）と
benefit_official_url（文字列または null）とする。未入力は
benefit_record_months=[]、benefit_official_url=None で返す。
月の並びは昇順に正規化し、重複は取り除く（チェックボックス入力
では重複・順序は生じないため、保存側で正規形にそろえる）。
公式URLは http／https のみ受け付け、それ以外は422で何も保存
しない。空文字と null は未入力へのクリアとして扱う（他の優待
項目の null クリアと同じ）。
"""
import html as html_lib
import json
import re

import pytest

from conftest import seed_settings, seed_stock_holding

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


def _seed(client, db):
    seed_settings(db)
    seed_stock_holding(db)


def _put(client, payload):
    return client.put(API, json=payload)


def _get(client):
    r = client.get(API)
    assert r.status_code == 200, r.text
    return r.json()


def _stored(db):
    row = db.execute(
        "SELECT benefit_record_months, benefit_official_url"
        " FROM benefits WHERE code = %s",
        (CODE,),
    ).fetchone()
    assert row is not None, "benefits 行がありません"
    months = row["benefit_record_months"]
    if isinstance(months, str):
        months = json.loads(months) if months else []
    return list(months or []), row["benefit_official_url"]


def _text(raw_html):
    stripped = re.sub(r"<[^>]+>", " ", raw_html)
    return re.sub(r"\s+", " ", html_lib.unescape(stripped)).strip()


def _facts_rows(page):
    """「配当・優待の事実」節の (項目名, 値HTML) の並び。"""
    matches = list(re.finditer(r"<h2[^>]*>(.*?)</h2>", page, re.S))
    section = None
    for i, m in enumerate(matches):
        if "配当・優待の事実" in _text(m.group(1)):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(page)
            section = page[m.start():end]
            break
    assert section is not None, "配当・優待の事実の節がありません"
    return [
        (_text(m.group(1)), m.group(2))
        for m in re.finditer(
            r"<tr[^>]*>\s*<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>",
            section, re.S)
    ]


def _fact(page, label):
    for name, value_html in _facts_rows(page):
        if name == label:
            return value_html
    raise AssertionError(f"項目「{label}」がありません: "
                         f"{[n for n, _ in _facts_rows(page)]}")


# ------------------------------------------------------------ API往復

def test_put_and_get_record_months_and_official_url(client, db):
    _seed(client, db)
    r = _put(client, {
        "benefit_record_months": [9, 3],
        "benefit_official_url": OFFICIAL_URL,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    # 昇順に正規化して返す
    assert body["benefit_record_months"] == [3, 9], body
    assert body["benefit_official_url"] == OFFICIAL_URL, body
    got = _get(client)
    assert got["benefit_record_months"] == [3, 9], got
    assert got["benefit_official_url"] == OFFICIAL_URL, got
    # 正は benefits テーブル
    assert _stored(db) == ([3, 9], OFFICIAL_URL)


def test_list_includes_record_months_and_official_url(client, db):
    _seed(client, db)
    _put(client, {
        "benefit_record_months": [3, 9],
        "benefit_official_url": OFFICIAL_URL,
    })
    r = client.get("/api/v1/dividend-benefits")
    assert r.status_code == 200, r.text
    rows = {row["code"]: row for row in r.json()}
    assert rows[CODE]["benefit_record_months"] == [3, 9], rows[CODE]
    assert rows[CODE]["benefit_official_url"] == OFFICIAL_URL, rows[CODE]


def test_unset_defaults_are_empty_months_and_null_url(client, db):
    _seed(client, db)
    got = _get(client)
    assert got["benefit_record_months"] == [], got
    assert got["benefit_official_url"] is None, got


def test_duplicate_months_are_deduplicated_and_sorted(client, db):
    _seed(client, db)
    r = _put(client, {"benefit_record_months": [9, 3, 9, 3]})
    assert r.status_code == 200, r.text
    assert r.json()["benefit_record_months"] == [3, 9]
    assert _stored(db)[0] == [3, 9]


def test_all_twelve_months_accepted(client, db):
    _seed(client, db)
    r = _put(client, {"benefit_record_months": list(range(12, 0, -1))})
    assert r.status_code == 200, r.text
    assert r.json()["benefit_record_months"] == list(range(1, 13))


def test_partial_update_keeps_other_benefit_fields(client, db):
    _seed(client, db)  # benefit_value=5000, benefit_status=あり
    r = _put(client, {"benefit_record_months": [12]})
    assert r.status_code == 200, r.text
    got = _get(client)
    assert got["benefit_record_months"] == [12], got
    assert got["benefit_value"] == 5000.0, got
    assert got["benefit_status"] == "あり", got
    # 月・URLを指定しない更新では月・URLが消えない
    _put(client, {"benefit_official_url": OFFICIAL_URL})
    _put(client, {"benefit_desc": "食事券"})
    got = _get(client)
    assert got["benefit_record_months"] == [12], got
    assert got["benefit_official_url"] == OFFICIAL_URL, got
    assert got["benefit_desc"] == "食事券", got


def test_clear_months_and_url(client, db):
    _seed(client, db)
    _put(client, {
        "benefit_record_months": [3, 9],
        "benefit_official_url": OFFICIAL_URL,
    })
    r = _put(client, {
        "benefit_record_months": [],
        "benefit_official_url": None,
    })
    assert r.status_code == 200, r.text
    got = _get(client)
    assert got["benefit_record_months"] == [], got
    assert got["benefit_official_url"] is None, got
    assert _stored(db) == ([], None)


def test_empty_url_string_clears_to_null(client, db):
    _seed(client, db)
    _put(client, {"benefit_official_url": OFFICIAL_URL})
    r = _put(client, {"benefit_official_url": ""})
    assert r.status_code == 200, r.text
    assert _get(client)["benefit_official_url"] is None


# ------------------------------------------------------------ API検証

@pytest.mark.parametrize("bad_months", [
    [0], [13], [-1], [3, 13], ["3"], [3.5], [None], "3", 3,
])
def test_invalid_record_months_rejected_and_not_stored(
        client, db, bad_months):
    _seed(client, db)
    _put(client, {"benefit_record_months": [3, 9]})
    r = _put(client, {"benefit_record_months": bad_months})
    assert r.status_code == 422, (bad_months, r.text)
    # 拒否された更新は何も保存しない
    assert _get(client)["benefit_record_months"] == [3, 9]
    assert _stored(db)[0] == [3, 9]


@pytest.mark.parametrize("bad_url", [
    "javascript:alert(1)",
    "ftp://example.co.jp/benefit",
    "example.co.jp/benefit",
    "//example.co.jp/benefit",
    "https://exa mple.co.jp/benefit",
    "公式ページ",
])
def test_invalid_official_url_rejected_and_not_stored(client, db, bad_url):
    _seed(client, db)
    _put(client, {"benefit_official_url": OFFICIAL_URL})
    r = _put(client, {"benefit_official_url": bad_url})
    assert r.status_code == 422, (bad_url, r.text)
    assert _get(client)["benefit_official_url"] == OFFICIAL_URL
    assert _stored(db)[1] == OFFICIAL_URL


@pytest.mark.parametrize("url", [
    "http://example.co.jp/benefit",
    "https://example.co.jp/ir/yutai?lang=ja#top",
])
def test_http_and_https_official_url_accepted(client, db, url):
    _seed(client, db)
    r = _put(client, {"benefit_official_url": url})
    assert r.status_code == 200, r.text
    assert _get(client)["benefit_official_url"] == url


# ------------------------------------------------------------ 銘柄詳細

def test_detail_facts_order(client, db):
    _seed(client, db)
    _put(client, {
        "benefit_record_months": [3, 9],
        "benefit_official_url": OFFICIAL_URL,
        "benefit_desc": "食事券",
    })
    page = client.get(f"/stocks/{CODE}").text
    labels = [name for name, _ in _facts_rows(page)]
    assert labels == FACT_LABELS, labels


def _checked_months(page):
    months_html = _fact(page, "権利確定月")
    return sorted(
        int(m) for m in re.findall(
            r'name="benefit_record_months" value="(\d+)"[^>]*checked',
            months_html))


def test_detail_record_months_and_url_display(client, db):
    _seed(client, db)
    _put(client, {
        "benefit_record_months": [9, 3],
        "benefit_official_url": OFFICIAL_URL,
    })
    page = client.get(f"/stocks/{CODE}").text
    # その場編集（Issue #608）: 保存済みの月だけがチェックされる
    assert _checked_months(page) == [3, 9]
    url_html = _fact(page, "公式URL")
    # URL入力欄の値として公式URLが見える
    assert 'name="benefit_official_url"' in url_html, url_html
    assert f'value="{OFFICIAL_URL}"' in url_html, url_html


def test_detail_single_record_month_display(client, db):
    _seed(client, db)
    _put(client, {"benefit_record_months": [12]})
    page = client.get(f"/stocks/{CODE}").text
    assert _checked_months(page) == [12]


def test_detail_unset_months_and_url_show_dash(client, db):
    _seed(client, db)
    page = client.get(f"/stocks/{CODE}").text
    # 未入力はチェックなし・URL入力欄は空（Issue #608 の入力欄化）
    assert _checked_months(page) == []
    url_html = _fact(page, "公式URL")
    assert 'name="benefit_official_url" value=""' in url_html, url_html
    assert "<a " not in url_html, url_html


# ------------------------------------------------------------ マスタ入力UI

def _editor_script(page):
    """マスタ画面の編集ダイアログ（openBenefitEditor）のJS部分。"""
    start = page.find("openBenefitEditor")
    assert start != -1, "編集ダイアログ（openBenefitEditor）がありません"
    return page[start:]


def test_master_editor_has_record_month_checkboxes(client, db):
    _seed(client, db)
    page = client.get("/master").text
    script = _editor_script(page)
    assert "権利確定月" in script
    # 12か月分のチェックボックスを作る（type=checkbox の生成と
    # 「N月」ラベルの生成、または1月〜12月のリテラル列挙）
    assert "checkbox" in script
    generated = bool(re.search(r"['\"`]\s*月|月['\"`]|\+ *'月'|\$\{[^}]+\}月",
                               script))
    literal = all(f"{m}月" in script for m in range(1, 13))
    assert generated or literal, "1月〜12月のラベルが見当たりません"
    # 6個×2段の並び（6列グリッド、6個で区切る生成、2つの行要素の
    # いずれかで表す）
    two_rows = bool(re.search(
        r"repeat\(\s*6|slice\(\s*0\s*,\s*6\s*\)|%\s*6|6\s*個|"
        r"gridTemplateColumns[^;]*6|columns[^;]*6",
        script))
    assert two_rows, "チェックボックスを6個×2段に並べる指定がありません"


def test_master_editor_has_official_url_input(client, db):
    _seed(client, db)
    page = client.get("/master").text
    script = _editor_script(page)
    assert re.search(r"公式[^'\"]*URL", script), \
        "公式優待ページURLの入力ラベルがありません"
    assert re.search(r"type\s*=\s*['\"]url['\"]|type:\s*['\"]url['\"]",
                     script), "URL入力（type=url）がありません"


def test_master_editor_initial_values_and_save_payload(client, db):
    _seed(client, db)
    _put(client, {
        "benefit_record_months": [3, 9],
        "benefit_official_url": OFFICIAL_URL,
    })
    page = client.get("/master").text
    # 編集ダイアログの初期値（EDITOR）に保存済みの月・URLが入る
    assert '"benefit_record_months": [3, 9]' in page or \
        '"benefit_record_months":[3,9]' in page, page
    assert OFFICIAL_URL in page
    script = _editor_script(page)
    # 保存ペイロードに月・URLが含まれ、初期チェックは保存値から決まる
    assert "benefit_record_months" in script
    assert "benefit_official_url" in script
    assert re.search(
        r"benefit_record_months[^;]{0,120}(includes|indexOf|has\()|"
        r"(includes|indexOf|has\()[^;]{0,120}benefit_record_months",
        script, re.S), "保存済みの月をチェック済みにする処理がありません"
    assert "checked" in script
