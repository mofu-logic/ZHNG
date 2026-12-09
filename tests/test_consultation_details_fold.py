"""AI相談ページ（/consultations/{id}）「相談の詳細」の折りたたみ仕様。

確定済みモックでは「相談の詳細」節の「スキル本文」と「文脈」は
<details>＋<summary> の折りたたみで表示され、既定は閉じた状態
（open 属性なし）と決まっている。現行実装は見出し＋常時展開に
なっており、この仕様から外れている。本ファイルは是正後の
振る舞いを失敗するテスト（Red）で固定する。

固定する契約:
1. <summary> に「スキル本文」を含む <details> があり、その内側に
   スキル本文のテキストが含まれる。
2. <summary> に「文脈」を含む <details> があり、その内側に
   文脈のテキストが含まれる。
3. 両 <details> とも open 属性が付いておらず、既定で閉じている。
4. スキル本文・文脈のテキスト自体は従来どおりページ内に表示
   される（折りたたみに移しても内容が失われていない）。

土台は既存の相談ページテスト（test_ai_consultation_exec）の
フィクスチャ・ヘルパー・フェイククライアントを再利用する。
"""

from html.parser import HTMLParser

import pytest

from conftest import seed_settings
from test_ai_consultation_exec import (
    SKILL_BODY_MARKER,
    FakeAI,
    _clean_consultations,
    _seed_rich_stock,
    _start_and_wait,
)

# 文脈の控えにだけ現れるはずのマーカー（既存テストで文脈／プロンプトに
# 保有の判断が含まれることが固定されている）。
CONTEXT_MARKER = "保有判断メモマーカー"


@pytest.fixture()
def fake_ai(monkeypatch):
    return FakeAI().install(monkeypatch)


@pytest.fixture()
def consult_client(client, db):
    _clean_consultations(db)
    yield client
    _clean_consultations(db)


class _DetailsParser(HTMLParser):
    """ページ内の <details> を {attrs, summary, text} の一覧にする。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks = []
        self._stack = []

    def handle_starttag(self, tag, attrs):
        if tag == "details":
            self._stack.append(
                {"attrs": dict(attrs), "summary": [], "text": [],
                 "in_summary": False})
        elif tag == "summary" and self._stack:
            self._stack[-1]["in_summary"] = True

    def handle_endtag(self, tag):
        if tag == "summary" and self._stack:
            self._stack[-1]["in_summary"] = False
        elif tag == "details" and self._stack:
            frame = self._stack.pop()
            self.blocks.append({
                "attrs": frame["attrs"],
                "summary": "".join(frame["summary"]),
                "text": "".join(frame["text"]),
            })

    def handle_data(self, data):
        for frame in self._stack:
            frame["text"].append(data)
            if frame["in_summary"]:
                frame["summary"].append(data)


def _details_blocks(html):
    parser = _DetailsParser()
    parser.feed(html)
    return parser.blocks


def _find_details(html, summary_text):
    for block in _details_blocks(html):
        if summary_text in block["summary"]:
            return block
    return None


@pytest.fixture()
def consultation_page(consult_client, db, fake_ai):
    """相談を1件完了させ、その相談ページのHTMLを返す。"""
    _seed_rich_stock(db)
    seed_settings(db)
    cid, done, _created = _start_and_wait(consult_client, db, fake_ai)
    r = consult_client.get(f"/consultations/{cid}")
    assert r.status_code == 200, r.status_code
    return r.text


def test_skill_body_is_inside_details_with_summary(consultation_page):
    block = _find_details(consultation_page, "スキル本文")
    assert block is not None, (
        "「スキル本文」を <summary> に含む <details> がありません")
    assert SKILL_BODY_MARKER in block["text"], (
        "スキル本文の <details> 内にスキル本文のテキストがありません")


def test_context_is_inside_details_with_summary(consultation_page):
    block = _find_details(consultation_page, "文脈")
    assert block is not None, (
        "「文脈」を <summary> に含む <details> がありません")
    assert CONTEXT_MARKER in block["text"], (
        "文脈の <details> 内に文脈のテキストがありません")


def test_skill_and_context_details_are_closed_by_default(consultation_page):
    for label in ("スキル本文", "文脈"):
        block = _find_details(consultation_page, label)
        assert block is not None, (
            f"「{label}」を <summary> に含む <details> がありません")
        assert "open" not in block["attrs"], (
            f"「{label}」の <details> に open 属性が付いており、"
            "既定で開いた状態になっています")


def test_skill_body_and_context_text_still_rendered(consultation_page):
    # 折りたたみに移しても、内容そのものがページから失われていないこと。
    assert SKILL_BODY_MARKER in consultation_page
    assert CONTEXT_MARKER in consultation_page
