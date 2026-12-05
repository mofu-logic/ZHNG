"""保有イベント参照画面（GET /holding-events）。

Issue #134 で作った参照画面を、Issue #258 で保有株一覧・配当・
優待マスタと同じクライアント側の即時絞り込みに変える。

新仕様（Issue #258）:

- サーバは保有イベントを全件描画する（全銘柄・全キーの行が
  HTML に含まれる）。クエリパラメタ（code／account_type／broker）
  によるサーバ側の絞り込みはしない。
- 各行は、クライアント側で銘柄・証券会社・口座区分を判定できる
  情報（data 属性等）を <tr> に持つ。証券会社が NULL のキーの行は
  証券会社の値が空で、表の証券会社列には「―」と表示される。
- フィルタの並びは銘柄・証券会社・口座区分。選択肢の文言は
  銘柄の先頭が「選択してください」、証券会社・口座区分の先頭が
  「（指定しない）」。
- フィルタはフォーム送信を使わない（フィルタの select を
  <form> で包まない、変更でフォーム送信を起こさない）。
- 表の列と列順は「発生日／記録日時／証券会社／口座区分／種別／
  発生源／内容／適用後の保有／状態」（#254 の現行仕様のまま）。
  行の並びは発生日順（#254 の現行仕様のまま）。
- 銘柄未選択の初期状態では「銘柄を選択してください。」の案内が
  出て行は表示されない（見える振る舞いは現行のまま。行が HTML
  に含まれるかどうかは変わるため、表示の確認は e2e 側で行う）。
- 証券会社・口座区分の未指定は条件に含めない。
- 件数表示は他の画面の流儀（.fcount の「N 件表示」）に揃え、
  フィルタに連動する。
- 種別・発生源の表示名、void／absorbed の状態表示、適用後の保有が
  導出の値であること、参照のみ（編集・訂正・削除の操作を置か
  ない）ことは #134／#254 の現行仕様のまま。

Red の確認（想定）: 現行実装はフォーム送信によるサーバ側の
絞り込みのため、全件描画・data 属性・件数表示・フォーム送信が
無いことを固定するテストは、画面が無い等のセットアップ由来
ではなく新仕様との差分という期待した理由で失敗する想定。
"""
import datetime
import re

from conftest import seed_settings

BROKER_A = "テスト証券"
BROKER_B = "他証券"

HEADERS = ["発生日", "記録日時", "証券会社", "口座区分", "種別",
           "発生源", "内容", "適用後の保有", "状態"]


def _seed_stock(db, code, name="テスト銘柄"):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT(code) DO NOTHING",
        (code, name),
    )
    db.commit()


def _seed_event(db, code="9999", account_type="特定", broker=BROKER_A,
                kind="baseline", source_type="manual",
                on=datetime.date(2026, 1, 10), **fields):
    """holding_events にイベントを直接置く。戻り値はイベント id。"""
    _seed_stock(db, code)
    values = {
        "code": code,
        "account_type": account_type,
        "broker": broker,
        "kind": kind,
        "source_type": source_type,
        "source_id": None,
        "event_date": on,
        "delta_shares": None,
        "price": None,
        "abs_shares": None,
        "abs_avg_price": None,
        "shares_before": None,
        "shares_after": None,
        "avg_price_before": None,
        "avg_price_after": None,
        "corrects_event_id": None,
        "voided_at": None,
        "not_in_baseline": False,
        "ratio": None,
    }
    values.update(fields)
    cols = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    row = db.execute(
        f"INSERT INTO holding_events ({cols}) VALUES ({marks})"
        " RETURNING id",
        tuple(values.values()),
    ).fetchone()
    db.commit()
    return row["id"]


def _seed_baseline(db, **kw):
    kw.setdefault("abs_shares", 100)
    kw.setdefault("abs_avg_price", 800)
    return _seed_event(db, kind="baseline", **kw)


def _data_rows(html):
    """本文中のデータ行を (tr の属性 dict, セルの文字列リスト) で返す。"""
    rows = []
    for attrs, row_html in re.findall(
            r"<tr([^>]*)>(.*?)</tr>", html, re.S):
        cells = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip()
            for c in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.S)
        ]
        if cells:
            data = dict(re.findall(r'data-([\w-]+)="([^"]*)"', attrs))
            rows.append((data, cells))
    return rows


def _table_html(html):
    at = html.index("適用後の保有")
    return html[at:]


# ------------------------------------------------------------ 画面とサイドバー


def test_holding_events_page_returns_200(client, db):
    seed_settings(db)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code


def test_sidebar_has_holding_events_right_after_history(client, db):
    seed_settings(db)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    body = r.text
    assert 'href="/holding-events"' in body
    history_at = body.index("取引履歴")
    events_at = body.index("保有イベント")
    master_at = body.index("配当・優待マスタ")
    assert history_at < events_at < master_at, (
        "サイドバーの「保有イベント」は「取引履歴」の次に置く"
    )


# ------------------------------------------------------------ フィルタの形


def test_filter_controls_order_and_first_options(client, db):
    seed_settings(db)
    _seed_baseline(db, code="9999")
    _seed_baseline(db, code="8888", broker=BROKER_B)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    selects = re.findall(
        r'<select[^>]*name="(\w+)"[^>]*>(.*?)</select>', r.text, re.S)
    names = [name for name, _ in selects]
    assert names == ["code", "broker", "account_type"], (
        f"フィルタの並びは銘柄・証券会社・口座区分: {names}")
    first_options = {}
    for name, inner in selects:
        m = re.search(r'<option[^>]*value="([^"]*)"[^>]*>([^<]*)</option>',
                      inner)
        assert m, f"{name} の先頭の選択肢がありません"
        first_options[name] = (m.group(1), m.group(2).strip())
    assert first_options["code"] == ("", "選択してください"), first_options
    assert first_options["broker"] == ("", "（指定しない）"), first_options
    assert first_options["account_type"] == ("", "（指定しない）"), (
        first_options)


def test_filter_options_include_codes_brokers_and_account_types(client, db):
    seed_settings(db)
    _seed_baseline(db, code="9999")
    _seed_baseline(db, code="8888", broker=BROKER_B)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    assert "9999" in r.text
    assert "8888" in r.text
    selects = dict(re.findall(
        r'<select[^>]*name="(\w+)"[^>]*>(.*?)</select>', r.text, re.S))
    assert BROKER_A in selects["broker"]
    assert BROKER_B in selects["broker"]
    for account_type in ("特定", "NISA", "普通"):
        assert account_type in selects["account_type"]


def test_filter_does_not_submit_a_form(client, db):
    # フィルタ変更でフォーム送信・ページ再読み込みが起きないこと。
    # 静的な HTML で固定できる範囲として、送信を起こす仕掛け
    # （this.form.submit()）が無く、フィルタの select が <form> に
    # 包まれていないことを確認する。再読み込みが実際に起きない
    # こと自体は e2e（tests_e2e）で確認する。
    seed_settings(db)
    _seed_baseline(db)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    assert "this.form.submit()" not in r.text
    form_spans = [m.span() for m in re.finditer(
        r"<form\b.*?</form>", r.text, re.S)]
    for m in re.finditer(r'<select[^>]*name="(code|broker|account_type)"',
                         r.text):
        assert not any(s <= m.start() < e for s, e in form_spans), (
            "フィルタの select をフォーム送信の <form> で包まない")


def test_count_display_element_present(client, db):
    # 件数表示は他の画面の流儀（.fcount）に揃える。表示する件数は
    # JavaScript がフィルタに連動して埋めるため、ここでは要素の
    # 存在だけを固定し、連動自体は e2e で確認する。
    seed_settings(db)
    _seed_baseline(db)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    assert re.search(r'class="[^"]*\bfcount\b', r.text), (
        "フィルタに連動する件数表示（.fcount）がありません")


# ------------------------------------------------------------ 全件描画


def test_no_selection_prompts_and_still_renders_all_rows(client, db):
    # 銘柄未選択の初期状態でも、サーバは全件を描画する（行の
    # 非表示はクライアント側の仕事）。案内文は現行どおり出す。
    seed_settings(db)
    _seed_baseline(db)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    assert "銘柄を選択してください。" in r.text, (
        "銘柄未選択では選択を促す案内を出す")
    rows = _data_rows(r.text)
    assert rows, "銘柄未選択でもイベントの行は HTML に含まれる"
    assert "適用後の保有" in r.text


def test_all_codes_and_keys_rendered_without_params(client, db):
    seed_settings(db)
    _seed_baseline(db, code="9999", broker=BROKER_A, abs_shares=100)
    _seed_baseline(db, code="9999", broker=BROKER_B, abs_shares=234)
    _seed_baseline(db, code="8888", broker=BROKER_B, abs_shares=345)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    table = _table_html(r.text)
    for shares in ("100", "234", "345"):
        assert shares in table, f"全件描画に {shares}株の行がありません"
    rows = _data_rows(r.text)
    assert len(rows) == 3, rows


def test_query_params_do_not_filter_on_server(client, db):
    # クエリパラメタでキーを指定しても、サーバ側では絞り込まず
    # 全件が描画される（絞り込みはクライアント側だけの仕事）。
    seed_settings(db)
    _seed_baseline(db, code="9999", broker=BROKER_A, abs_shares=100)
    _seed_baseline(db, code="8888", broker=BROKER_B, abs_shares=234)
    r = client.get("/holding-events", params={
        "code": "9999", "account_type": "特定", "broker": BROKER_A})
    assert r.status_code == 200, r.status_code
    table = _table_html(r.text)
    assert "100" in table
    assert "234" in table, (
        "クエリパラメタでサーバ側の絞り込みをしてはいけない")


def test_rows_carry_data_attributes_for_filtering(client, db):
    # 各行は銘柄・証券会社・口座区分を data 属性等で判定できる。
    # 属性名は固定せず、行の <tr> の data-* の値として3つの値が
    # そろうことを確認する。証券会社が NULL の行は証券会社の値が
    # 空（data-* のいずれかが空文字列）になる。
    seed_settings(db)
    _seed_baseline(db, code="9999", broker=BROKER_A, abs_shares=100)
    _seed_baseline(db, code="9999", broker=None, abs_shares=234)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    rows = _data_rows(r.text)
    assert len(rows) == 2, rows
    by_content = {}
    for data, cells in rows:
        by_content[cells[6]] = data
    with_broker = next(d for c, d in by_content.items() if "100株" in c)
    assert "9999" in with_broker.values(), with_broker
    assert BROKER_A in with_broker.values(), with_broker
    assert "特定" in with_broker.values(), with_broker
    null_broker = next(d for c, d in by_content.items() if "234株" in c)
    assert "9999" in null_broker.values(), null_broker
    assert "特定" in null_broker.values(), null_broker
    assert "" in null_broker.values(), (
        f"証券会社が NULL の行は証券会社の data 値が空のはず: {null_broker}")
    assert BROKER_A not in null_broker.values(), null_broker


def test_table_columns_in_order(client, db):
    seed_settings(db)
    _seed_baseline(db)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    m = re.search(r"<thead>(.*?)</thead>", r.text, re.S)
    assert m, "表の見出し行がありません"
    headers = [
        re.sub(r"<[^>]+>", "", h).strip()
        for h in re.findall(r"<th[^>]*>(.*?)</th>", m.group(1), re.S)
    ]
    assert headers == HEADERS, headers


def test_null_broker_key_row_shows_dash_broker(client, db):
    # 証券会社が NULL のキーの行は、証券会社列に「―」と表示される
    # （#254 の現行仕様）。全件描画でも同じ。
    seed_settings(db)
    _seed_baseline(db, code="9999", broker=None, abs_shares=100)
    _seed_baseline(db, code="9999", broker=BROKER_A, abs_shares=234)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    rows = _data_rows(r.text)
    assert len(rows) == 2, rows
    null_rows = [c for _, c in rows if "100株" in c[6]]
    broker_rows = [c for _, c in rows if "234株" in c[6]]
    assert null_rows and broker_rows, rows
    assert null_rows[0][2] == "―", null_rows[0]
    assert broker_rows[0][2] == BROKER_A, broker_rows[0]


# ------------------------------------------------------------ 表示名と状態


def test_kind_and_source_labels_match_existing_labels(client, db):
    seed_settings(db)
    _seed_baseline(db, on=datetime.date(2026, 1, 10))
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 11),
                delta_shares=50, price=1000)
    _seed_event(db, kind="ratio", source_type="manual",
                on=datetime.date(2026, 1, 12), ratio=2)
    _seed_event(db, kind="transfer", source_type="transfer",
                on=datetime.date(2026, 1, 13), delta_shares=-10)
    _seed_event(db, kind="other_acquisition", source_type="manual",
                on=datetime.date(2026, 1, 14),
                delta_shares=10, price=1000)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    for label in ("保有状態", "分割・併合", "移管・移動", "その他の取得",
                  "買い履歴", "手動"):
        assert label in r.text, f"表示名「{label}」がありません"


def test_voided_event_row_shows_user_deleted(client, db):
    seed_settings(db)
    _seed_baseline(db, on=datetime.date(2026, 1, 10))
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 11),
                delta_shares=50, price=1000,
                voided_at=datetime.datetime(
                    2026, 1, 12, tzinfo=datetime.timezone.utc))
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    assert "ユーザー削除済み" in r.text


def test_absorbed_delta_row_shows_reflected(client, db):
    seed_settings(db)
    # 基点より前の差分は基点に吸収される（導出では効かない）。
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 5),
                delta_shares=50, price=1000)
    _seed_baseline(db, on=datetime.date(2026, 1, 10))
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    assert "一覧に反映済み" in r.text


# ------------------------------------------------------------ 適用後の保有


def test_applied_state_comes_from_derivation_not_recorded_columns(
        client, db):
    seed_settings(db)
    # 記録時の shares_after／avg_price_after には導出結果と食い違う
    # 値を入れておく。画面の「適用後の保有」は導出の値（100株）を
    # 出し、記録列の値（777／333）は出さない。
    _seed_event(db, code="1111", kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 5),
                delta_shares=100, price=1000,
                shares_before=0, shares_after=777,
                avg_price_before=None, avg_price_after=333)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    table = _table_html(r.text)
    assert "777" not in table
    assert "333" not in table
    assert "100" in table


def test_applied_state_accumulates_across_rows(client, db):
    seed_settings(db)
    _seed_baseline(db, on=datetime.date(2026, 1, 10),
                   abs_shares=100, abs_avg_price=500)
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 11),
                delta_shares=100, price=1500)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    table = _table_html(r.text)
    # 基点 100株@500 の後に +100株@1500 → 200株（加重平均 1000）。
    assert "200" in table
    assert ("1,000" in table) or ("1000" in table)


# ------------------------------------------------------------ 参照のみ


def test_page_has_no_edit_controls(client, db):
    seed_settings(db)
    _seed_baseline(db)
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 11),
                delta_shares=50, price=1000)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    assert "編集" not in r.text
    assert not re.search(
        r"<button[^>]*>[^<]*(訂正|削除)", r.text), (
        "参照画面に訂正・削除の操作は置かない"
    )
    assert not re.search(
        r"<form[^>]*method=\"?post", r.text, re.IGNORECASE), (
        "参照画面に送信フォームは置かない"
    )


# ------------------------------------------------------------ 表示順


def test_rows_sorted_by_event_date_across_keys(client, db):
    # #254 の現行仕様: 複数キーのイベントを表示したとき、行は
    # キー単位の塊順ではなく発生日昇順に並ぶ。全件描画でも同じ。
    seed_settings(db)
    _seed_baseline(db, code="9999", account_type="特定", broker=BROKER_A,
                   on=datetime.date(2026, 1, 10), abs_shares=100)
    _seed_baseline(db, code="9999", account_type="NISA", broker=BROKER_B,
                   on=datetime.date(2026, 1, 20), abs_shares=234)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    rows = _data_rows(r.text)
    assert len(rows) == 2, rows
    dates = [c[0] for _, c in rows]
    assert dates == ["2026-01-10", "2026-01-20"], (
        f"発生日昇順に表示する: {dates}")
    brokers = [c[2] for _, c in rows]
    assert brokers == [BROKER_A, BROKER_B], brokers
