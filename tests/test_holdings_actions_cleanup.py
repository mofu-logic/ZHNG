"""保有銘柄一覧の操作整理と銘柄詳細の方針表示の整理（2026-12-08 決定）。

仕様（変更後の正しい姿）:
1. 保有銘柄一覧の表の行には、行の操作ボタン・リンクを一切置かない。
   「判断の編集」ボタン、「実績に合わせる」ボタン、「銘柄詳細」
   リンクはいずれも存在しない。代わりに銘柄名が銘柄詳細画面への
   リンクになっており、href は /stocks/{銘柄コード}、別タブで開く
   （target="_blank"、rel="noopener"）。
2. 保有銘柄一覧の画面（dashboard.html）には、判断の編集ダイアログと
   実績に合わせるダイアログのマークアップ、およびそれらを開く配線
   （data-edit-judgment / data-holding-align のハンドラ等）が無い。
3. 銘柄詳細画面（/stocks/{コード}）の「保有の判断」と「購入候補の
   判断」の方針行には、保存済みの方針文字列をそのまま表示する要素
   （方針チェックボックス群の後ろの <span class="note">…</span>）が
   無い。方針チェックボックス群自体と、保存済み方針がチェック状態
   に反映される挙動は従来どおり残る。
4. 判断の保存や実績に合わせる等の API は銘柄詳細画面が使うため
   存続する（既存の API テストで担保。本ファイルでは新規に足さない）。

実装に先立って書く失敗するテストであり、現行実装では 1〜3 が
「ボタン・リンク・ダイアログ・span がまだ存在する／銘柄名が
リンクになっていない」という理由で失敗する（赤）のが正しい状態。
サマリー画面の銘柄名リンクは変更対象外のため、ここでは触れない。
"""
import re
from pathlib import Path

from bs4 import BeautifulSoup

from conftest import seed_settings, seed_stock_holding

TEMPLATES = Path(__file__).resolve().parent.parent / "web" / "app" / "templates"

HELD_CODE = "9999"
HELD_NAME = "テスト銘柄"
OTHER_CODE = "1111"
OTHER_NAME = "別銘柄"
DETAIL_CODE = "1111"
JUDGMENT_POLICY = "配当・優待"
CANDIDATE_POLICY = "値上がり"


# ---------------------------------------------------------------- helpers

def _soup(html):
    return BeautifulSoup(html, "html.parser")


def _row_for(html, code):
    for row in _soup(html).find_all("tr"):
        if code in str(row):
            return row
    raise AssertionError(f"銘柄コード {code} の行がありません")


def _seed_two_holdings(db):
    seed_settings(db)
    seed_stock_holding(db, code=HELD_CODE, name=HELD_NAME)
    seed_stock_holding(db, code=OTHER_CODE, name=OTHER_NAME)


def _seed_detail(db):
    """銘柄詳細用: 保有＋保有の判断（配当・優待）＋購入候補（値上がり）。"""
    seed_settings(db)
    seed_stock_holding(db, code=DETAIL_CODE, name="詳細対象銘柄")
    db.execute(
        "INSERT INTO stock_judgments(code, judgment_on, judgment_note,"
        " policy, funding_target) VALUES (%s, '2026-11-15', 'メモ', %s, false)",
        (DETAIL_CODE, JUDGMENT_POLICY),
    )
    db.execute(
        "INSERT INTO candidates(code, policy, memo, priority)"
        " VALUES (%s, %s, '候補メモ', 'B')",
        (DETAIL_CODE, CANDIDATE_POLICY),
    )
    db.commit()


def _section(page_html, heading):
    soup = _soup(page_html)
    for h in soup.find_all("h2"):
        if h.get_text(strip=True) == heading:
            parts = [str(h)]
            for sib in h.next_siblings:
                if getattr(sib, "name", None) == "h2":
                    break
                parts.append(str(sib))
            return _soup("".join(parts))
    raise AssertionError(f"見出しが見つかりません: {heading}")


def _policy_cell(section_soup):
    """方針行（th が「方針」）の td を返す。"""
    for th in section_soup.find_all("th"):
        if th.get_text(strip=True) == "方針":
            td = th.find_next_sibling("td")
            assert td is not None, "方針行に td がありません"
            return td
    raise AssertionError("方針行がありません")


def _checked_values(td, input_name):
    return {
        inp.get("value")
        for inp in td.find_all("input", attrs={"name": input_name})
        if inp.has_attr("checked")
    }


# --------------------------------------- 1. 行に操作類が無く銘柄名がリンク

def test_holdings_row_has_no_action_buttons_or_links(client, db):
    _seed_two_holdings(db)
    for fragment in (client.get("/holdings/rows").text, client.get("/").text):
        row = _row_for(fragment, HELD_CODE)
        buttons = row.find_all("button")
        assert buttons == [], (
            "行に操作ボタンが残っています: "
            f"{[b.get_text(strip=True) for b in buttons]}"
        )
        assert "data-edit-judgment" not in str(row), "行に判断の編集ボタンが残っています"
        assert "data-holding-align" not in str(row), "行に実績に合わせるボタンが残っています"
        texts = [a.get_text(strip=True) for a in row.find_all("a")]
        assert "銘柄詳細" not in texts, "行に「銘柄詳細」リンクが残っています"
        assert "判断の編集" not in str(row)
        assert "実績に合わせる" not in str(row)


def test_holdings_row_name_is_detail_link_in_new_tab(client, db):
    _seed_two_holdings(db)
    rows_html = client.get("/holdings/rows").text
    page_html = client.get("/").text
    for code, name in ((HELD_CODE, HELD_NAME), (OTHER_CODE, OTHER_NAME)):
        for fragment in (rows_html, page_html):
            row = _row_for(fragment, code)
            links = [a for a in row.find_all("a") if a.get_text(strip=True) == name]
            assert links, f"{code} の銘柄名がリンクになっていません"
            link = links[0]
            assert link.get("href") == f"/stocks/{code}", link
            assert link.get("target") == "_blank", link
            assert "noopener" in (link.get("rel") or []), link


def test_holdings_row_name_link_uses_own_code(client, db):
    _seed_two_holdings(db)
    row = _row_for(client.get("/holdings/rows").text, OTHER_CODE)
    links = [a for a in row.find_all("a") if a.get_text(strip=True) == OTHER_NAME]
    assert links and links[0].get("href") == f"/stocks/{OTHER_CODE}"
    assert not [a for a in row.find_all("a") if a.get("href") == f"/stocks/{HELD_CODE}"]


def test_dashboard_rows_template_has_no_action_markup():
    src = (TEMPLATES / "dashboard_rows.html").read_text(encoding="utf-8")
    for marker in ("data-edit-judgment", "data-holding-align", "判断の編集",
                   "実績に合わせる", "銘柄詳細", "<button"):
        assert marker not in src, f"dashboard_rows.html に {marker} が残っています"


# --------------------------------------- 2. dashboard.html のダイアログと配線

DASHBOARD_FORBIDDEN = (
    "holding-align-overlay", "holding-align-form", "holding-align-save",
    "holding-align-target", "data-holding-align", "data-edit-judgment",
    "openJudgmentEditor", "const JUDGMENTS", "判断の編集", "実績に合わせる",
)


def test_dashboard_template_has_no_judgment_or_align_dialogs():
    src = (TEMPLATES / "dashboard.html").read_text(encoding="utf-8")
    for marker in DASHBOARD_FORBIDDEN:
        assert marker not in src, f"dashboard.html に {marker} が残っています"


def test_dashboard_page_has_no_judgment_or_align_dialogs(client, db):
    _seed_two_holdings(db)
    page = client.get("/").text
    for marker in DASHBOARD_FORBIDDEN:
        assert marker not in page, f"保有銘柄一覧の画面に {marker} が残っています"


# --------------------------------------- 3. 銘柄詳細の方針行の文字列 span

def test_stock_detail_judgment_policy_row_has_no_policy_string_span(client, db):
    _seed_detail(db)
    section = _section(client.get(f"/stocks/{DETAIL_CODE}").text, "保有の判断")
    td = _policy_cell(section)
    boxes = td.find_all("input", attrs={"name": "policy_part"})
    assert len(boxes) == 3, "方針チェックボックス群がありません"
    assert _checked_values(td, "policy_part") == {"配当", "優待"}, (
        "保存済み方針がチェック状態に反映されていません"
    )
    spans = td.find_all("span", class_="note")
    assert spans == [], (
        "方針行に保存済み方針文字列を表示する span.note が残っています: "
        f"{[s.get_text(strip=True) for s in spans]}"
    )
    assert JUDGMENT_POLICY not in td.get_text(), "方針行に方針文字列そのものが表示されています"


def test_stock_detail_candidate_policy_row_has_no_policy_string_span(client, db):
    _seed_detail(db)
    section = _section(client.get(f"/stocks/{DETAIL_CODE}").text, "購入候補の判断")
    td = _policy_cell(section)
    boxes = td.find_all("input", attrs={"name": "c_policy_part"})
    assert len(boxes) == 3, "購入候補の方針チェックボックス群がありません"
    assert _checked_values(td, "c_policy_part") == {"値上がり"}, (
        "保存済み方針がチェック状態に反映されていません"
    )
    spans = td.find_all("span", class_="note")
    assert spans == [], (
        "購入候補の方針行に span.note が残っています: "
        f"{[s.get_text(strip=True) for s in spans]}"
    )


def test_stock_detail_template_has_no_policy_string_span():
    src = (TEMPLATES / "stock_detail.html").read_text(encoding="utf-8")
    assert not re.search(r'<span class="note">\{\{\s*judgment\.policy\s*\}\}</span>', src), (
        "stock_detail.html に保有の判断の方針文字列 span が残っています"
    )
    assert not re.search(r'<span class="note">\{\{\s*candidate\.policy\s*\}\}</span>', src), (
        "stock_detail.html に購入候補の判断の方針文字列 span が残っています"
    )
