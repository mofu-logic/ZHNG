"""Issue #1052 AIスクリーニングと銘柄詳細の高さの揃え漏れ。

実行条件の選択（テンプレート・使用するAI・スキル・モデル）は
標準段33px、公式URL入力欄と操作表の行内ボタンは小段24pxで
そろうことを、描画結果の高さで固定する（DESIGN.md
「操作要素の高さ」、#1043/#1044）。
"""
import psycopg


def _heights(page, selectors):
    return page.evaluate(
        """(selectors) => selectors.map((s) => {
          const el = [...document.querySelectorAll(s)]
            .find((e) => e.getBoundingClientRect().height > 0);
          return el ? Math.round(el.getBoundingClientRect().height) : null;
        })""",
        selectors,
    )


def _seed_ai(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute("DELETE FROM ai_consultations")
        conn.execute(
            "INSERT INTO ai_connections(name, endpoint, model)"
            " VALUES ('テスト接続', 'https://ai.example.test/v1', 'm1')")
        conn.execute(
            "INSERT INTO ai_skills(markdown) VALUES (%s)",
            ("---\nname: テストスキル\ndescription: 説明文\n---\n\n本文\n",))
        conn.execute(
            "INSERT INTO ai_screening_request_templates(name, body)"
            " VALUES ('テンプレート1', '内容')")
        conn.execute(
            "INSERT INTO ai_request_templates(name, body)"
            " VALUES ('定型1', '質問')")
        conn.commit()


def test_ai_screening_standard_tier(page, app_server, db_url):
    _seed_ai(db_url)
    page.goto(app_server + "/ai-screening")
    heights = _heights(page, [
        "#screening-template", "#screening-template-delete",
        "#screening-connection", "#screening-template-save",
        "#screening-run",
    ])
    assert heights == [33] * len(heights), heights
    # フィルタは既存の型のまま（外形56px・内側32px・数値22px）
    heights = _heights(page, ["#sf-clear", "#sf-category", "#sf-price-max"])
    assert heights == [56, 32, 22], heights


def test_stock_detail_tiers(page, app_server, db_url):
    _seed_ai(db_url)
    # シードの保有銘柄（1111）の詳細。AI相談の実行条件の選択は
    # 定型質問・挿入ボタンとそろって標準段。
    page.goto(app_server + "/stocks/1111")
    heights = _heights(page, [
        "#ai-consult-form select[name=skill_id]",
        "#ai-consult-form select[name=connection_id]",
        "#ai-req-template", "#ai-req-insert",
    ])
    assert heights == [33] * len(heights), heights
    # 公式URL入力欄は通常の入力欄と同じ小段。
    heights = _heights(page, [
        "#benefit-official-url", "#benefit-desc", "#benefit-status",
    ])
    assert heights == [24] * len(heights), heights
    # 操作表は行内の入力欄・選択欄・ボタンが小段でそろう。
    heights = _heights(page, [
        "#stock-corrections input[type=date]",
        "#stock-corrections input.corr-shares",
        "#stock-corrections button",
        "#stock-adjustments input.corr-shares",
        "#stock-adjustments select",
        "#stock-adjustments button",
    ])
    assert heights == [24] * len(heights), heights
    # 株価推移の期間タブは標準段のまま。
    heights = _heights(page, [".price-tabs .tab"])
    assert heights == [33], heights
