"""Issue #1023 表示の揃え2件。

- サマリー（/summary）の最上段に、節見出し「KPIカード」（h2）が
  カード群の上に出る。形は既存の節と同じ h2＋.section-body。
- 銘柄一覧の購入候補モードにも、他モードと同じ現在値の時点表示
  （「現在値：…時点（株式相場表の終値／配当予想の反映は
  夜間バッチ 01:00 JST）」）が、他モードと同じ位置（タブの上）に
  同じ日時で出る。価格が無ければ「現在値：未取得」。
"""
import re

from bs4 import BeautifulSoup

from conftest import seed_settings, seed_stock_holding

_NOTE_RE = re.compile(
    r"現在値：(?:\d{4}/\d{2}/\d{2} \d{2}:\d{2} 時点|未取得)"
    r"（株式相場表の終値／配当予想の反映は夜間バッチ 01:00 JST）")


def test_summary_kpi_cards_have_heading_label(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/summary").text
    soup = BeautifulSoup(page, "html.parser")
    headings = [h.get_text(strip=True) for h in soup.find_all("h2")]
    assert headings[0] == "KPIカード"
    assert headings.count("KPIカード") == 1
    heading = soup.find("h2", string="KPIカード")
    body = heading.find_next_sibling("div", class_="section-body")
    assert body is not None
    assert body.get("id") == "summary-kpis"
    assert body.select_one(".kpis.kpis-configured .kpi") is not None
    # 見出しとカード群は最初の節（株式相場表の取り込み）より上。
    assert page.index("<h2>KPIカード</h2>") < \
        page.index('class="kpis kpis-configured"') < \
        page.index("<h2>株式相場表の取り込み</h2>")


def test_candidates_mode_shows_price_at_note_like_other_modes(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    notes = {}
    for path in ("/stocks/holdings", "/stocks/benefits",
                 "/stocks/candidates", "/stocks/all"):
        page = client.get(path).text
        found = _NOTE_RE.findall(page)
        assert len(found) == 1, (path, found)
        notes[path] = found[0]
        # 位置も他モードと同じくタブの上。
        assert page.index(found[0]) < \
            page.index('<div class="tabs">'), path
    # 日時はモードによらず同一（保有行の現在値取得時刻の最大）。
    assert len(set(notes.values())) == 1, notes
    assert notes["/stocks/candidates"].startswith(
        "現在値：2026/01/05 15:30 時点")


def test_candidates_mode_price_at_unfetched_without_prices(client, db):
    seed_settings(db)
    seed_stock_holding(db, price=None, dividend=None)
    page = client.get("/stocks/candidates").text
    assert _NOTE_RE.findall(page) == [
        "現在値：未取得"
        "（株式相場表の終値／配当予想の反映は夜間バッチ 01:00 JST）"]
