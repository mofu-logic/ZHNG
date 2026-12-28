"""Issue #749: AIスクリーニング画面の重複した見出しを消す。

「？」付きの見出し「AIスクリーニング」（h1＋ヘルプ）と、
「？」なしの同じ文言の見出し（h2）が並んでいたため、
「？」なしの方（h2）を消し、「？」付きの方だけを残す。
フォーム・表・実行の振る舞いは変えない。
"""

PAGE = "/ai-screening"


def test_page_has_only_help_heading(client, db):
    html = client.get(PAGE).text
    # 「？」付きの見出し（h1＋ヘルプ）は残る
    assert "<h1>AIスクリーニング</h1>" in html
    assert "点数の尺度はスクリーニング内容で指定できます。" in html
    # 「？」なしの同じ文言の見出し（h2）は無い
    assert "<h2>AIスクリーニング</h2>" not in html
    # フォームと表は従来どおり
    assert 'id="screening-form"' in html
    assert 'id="ai-screening-table"' in html
