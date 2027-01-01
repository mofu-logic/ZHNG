"""Issue #1023: 購入候補モードの現在値の時点表示の操作スモーク。

購入候補モードにも他モードと同じ現在値の時点表示が、タブの上に
同じ文言で出ることを実ブラウザで固定する（表示のみの変更）。
KPIカードの見出しは test_kpi_summary_1021.py が持つ。
"""
import re

from playwright.sync_api import expect

MODES = ["/stocks/holdings", "/stocks/benefits",
         "/stocks/candidates", "/stocks/all"]
_NOTE_RE = re.compile(
    r"現在値：\d{4}/\d{2}/\d{2} \d{2}:\d{2} 時点"
    r"（株式相場表の終値／配当予想の反映は夜間バッチ 01:00 JST）")


def test_price_at_note_aligned_across_modes(page, app_server):
    notes = {}
    for path in MODES:
        page.goto(app_server + path)
        note = page.locator("main .note", has_text="現在値：")
        expect(note).to_have_count(1)
        expect(note).to_be_visible()
        text = note.inner_text().strip()
        assert _NOTE_RE.fullmatch(text), (path, text)
        notes[path] = text
        # タブより上にある。
        note_box = note.bounding_box()
        tabs_box = page.locator("main .tabs").bounding_box()
        assert note_box["y"] < tabs_box["y"], path
    assert len(set(notes.values())) == 1, notes
