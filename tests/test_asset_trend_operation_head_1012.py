"""Issue #1012: 資産推移グラフ前提欄の運用見出しを2行にまたがらせる。

運用は1行目（1年目の年齢・利回り2種・維持する現金枠）と
2行目（配当の上昇率・分配金の上昇率）の2行あるが、属性見出しは
「運用」1つで両行にまたがり、空の見出しは置かない。他の属性行
（組み合わせ／使う保存／費用／年金）は従来どおりとする。
"""
import re


def test_operation_head_spans_both_lines(client):
    r = client.get("/asset-trend-graph")
    assert r.status_code == 200, r.text
    html = r.text
    heads = re.findall(r'class="attr-head"[^>]*>([^<]*)</div>', html)
    assert heads == ["組み合わせ", "使う保存", "運用", "費用", "年金"]
    # 運用の属性行の中に1行目と2行目の全項目が入る。
    operation = html.split('class="attr-head">運用</div>', 1)[1]
    operation = operation.split('class="attr-head">費用</div>', 1)[0]
    for field_id in ("edit-start-age", "edit-yield-main",
                     "edit-yield-pension", "edit-cash-reserve",
                     "edit-dividend-growth",
                     "edit-distribution-growth"):
        assert f'id="{field_id}"' in operation, field_id
