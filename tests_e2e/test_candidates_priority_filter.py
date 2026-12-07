"""購入候補画面の是正（優先度・登録フォームの銘柄コード入力の型）: E2E。

仕様（docs/screens/candidates.md、タスク指示）:

1. 登録フォームの銘柄コード入力は名前解決に
   GET /api/v1/stocks/resolve/{code} を使う。引けないコードの
   ときは登録ボタン（候補に登録）を押せない。解決できたときは
   銘柄名を表示し、ボタンを押せる。
2. 一覧表に優先度列が方針の隣に出て、行にランク（A／B／C）が
   表示される。

シード（tests_e2e/conftest.py）: 銘柄マスタに 1111 テスト電気・
2222 サンプル食品・3333 モデル銀行・4444 ノート工業がある。
名前解決はマスタにあるコードで完結させ、外部アクセスは発生
させない（run-e2e-tests スキルの流儀）。引けないコードの例は
形式が不正なコード（解決リクエスト自体が発生しない形）で固定
する（test_master_corrections.py の追加フォームの実例と同じ）。
"""
import psycopg
from playwright.sync_api import expect

KNOWN_CANDIDATE_COLUMNS = {
    "code", "added_at", "policy", "memo", "target_price",
    "judgment_updated_on",
}


def _priority_column(conn):
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = 'candidates'"
    ).fetchall()
    extra = [r[0] for r in rows if r[0] not in KNOWN_CANDIDATE_COLUMNS]
    assert len(extra) == 1, (
        "candidates に優先度の追加カラムがちょうど1つ必要です"
        f"（既知カラム以外: {extra}）"
    )
    return extra[0]


def test_candidate_register_form_resolve_gates_submit(
    page, app_server, db_url
):
    page.goto(app_server + "/candidates")
    submit = page.locator("#candidate-submit")
    # 初期状態（コード未入力）では登録ボタンを押せない。
    expect(submit).to_be_disabled()

    code_input = page.locator("#candidate-code")
    # 形式が引けないコードでは押せないまま。
    code_input.fill("12")
    expect(submit).to_be_disabled()

    # マスタにあるコードは名前解決でき、銘柄名が出て押せる。
    code_input.fill("1111")
    expect(page.locator("#candidate-preview")).to_contain_text(
        "テスト電気")
    expect(submit).to_be_enabled()

    # コードを消すと再び押せなくなる。
    code_input.fill("")
    expect(submit).to_be_disabled()


def test_candidates_page_shows_priority_column(page, app_server, db_url):
    with psycopg.connect(db_url) as conn:
        column = _priority_column(conn)
        conn.execute(
            "INSERT INTO candidates(code) VALUES ('1111')"
            " ON CONFLICT(code) DO NOTHING"
        )
        conn.execute(
            f'UPDATE candidates SET "{column}" = %s WHERE code = %s',
            ("A", "1111"),
        )
        conn.commit()

    page.goto(app_server + "/candidates")
    headers = page.locator("#candidates thead th")
    texts = [headers.nth(i).inner_text().strip()
             for i in range(headers.count())]
    assert "優先度" in texts, texts
    assert texts.index("優先度") == texts.index("方針") + 1, texts

    row = page.locator("#candidates tbody tr").filter(has_text="1111")
    cells = row.locator("td")
    cell_texts = [cells.nth(i).inner_text().strip()
                  for i in range(cells.count())]
    assert "A" in cell_texts, cell_texts
