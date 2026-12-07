"""保有イベント参照画面（GET /holding-events）と、その行フラグメント
エンドポイント（GET /holding-events/rows）。

Issue #258 の仕様変更（2026-12-05、設計原則の定義に伴う変更）:

- 変更前: サーバが保有イベントを全件描画し、クライアント側で
  表示・非表示を出し分ける。
- 変更後: フィルタ条件でサーバ側（DB）を検索し、結果を API で
  取得して表部分だけを差し替える（ページ全体の再読み込みなし）。
  データの絞り込み・検索・並べ替えはサーバ側（DB）で行い、
  クライアントには表示する結果だけを渡す。

エンドポイントの形: .agents/skills/api-resources/SKILL.md は
/api/v1 のデータリソースの形を定めるが、画面内部用の
エンドポイントはその規約の対象外と明記されている
（/api/fetch-status の扱い）。本件は画面専用の部分更新なので、
画面のルート側に置く HTML フラグメント返却とする:
GET /holding-events/rows が条件（code／broker／account_type）を
クエリパラメタで受け取り、表の行部分（<tr> 群）の HTML だけを返す。

新しい振る舞い:

- 初期表示（GET /holding-events）: フィルタ（銘柄・証券会社・
  口座区分。並びと選択肢の文言は現行どおり）と
  「銘柄を選択してください。」の案内だけを描画し、イベントの行は
  描画しない。件数表示は「データ数：0件」（.fcount の流儀）。
- フィルタ変更時: ブラウザが /holding-events/rows へ条件を送り、
  サーバが DB を検索して該当するイベントだけを返し、表部分だけを
  差し替える。ページ全体の再読み込みはしない（実ブラウザでの
  確認は tests_e2e/test_holding_events_filter_258.py）。
  ページ側のスクリプトがこのエンドポイントを参照することも
  ここで固定する。
- サーバ側の絞り込みの意味は #254 の現行仕様どおり: 銘柄で
  絞り、証券会社・口座区分が未指定（空）なら条件に含めない
  （未指定キーのみ、ではない）。
- 表の列と列順（発生日／記録日時／証券会社／口座区分／種別／
  発生源／内容／適用後の保有／状態）、表示名・状態表示、
  発生日順の並び（キー間は発生日順の安定ソート、キー内は
  導出順）は変えない。これらはフラグメントの返却でも保たれる。
- 件数表示は返ってきた行数に連動する（「データ数：N件」）。
  連動自体は e2e で確認する。
- フィルタはフォーム送信を使わない。
- 参照のみ（編集・訂正・削除の操作を置かない）ことは従来どおり。

Red の確認（想定）: 現行実装は全件描画＋クライアント側の
出し分けのため、初期表示に行が無いこと、フラグメントが
絞り込んだ行だけを返すことは、セットアップ由来ではなく
新仕様との差分という期待した理由で失敗する想定。
"""
import datetime
import re

from conftest import seed_settings

BROKER_A = "テスト証券"
BROKER_B = "他証券"

ROWS_URL = "/holding-events/rows"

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


def _rows(html):
    """HTML 中のデータ行をセルの文字列リストのリストで返す。"""
    rows = []
    for _attrs, row_html in re.findall(
            r"<tr([^>]*)>(.*?)</tr>", html, re.S):
        cells = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip()
            for c in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.S)
        ]
        if cells:
            rows.append(cells)
    return rows


def _get_rows(client, **params):
    r = client.get(ROWS_URL, params=params)
    assert r.status_code == 200, r.status_code
    return r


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
    history_at = body.index("注文と株式イベント")
    events_at = body.index("保有イベント")
    master_at = body.index("配当・優待マスタ")
    assert history_at < events_at < master_at, (
        "サイドバーの「保有イベント」は「注文と株式イベント」の次に置く"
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


def test_count_display_starts_at_zero(client, db):
    # 件数表示は他の画面の流儀（.fcount）に揃え、初期表示は
    # 行が無いため「データ数：0件」。返ってきた行数への連動は e2e で確認する。
    seed_settings(db)
    _seed_baseline(db)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    m = re.search(
        r'<[^>]*class="[^"]*\bfcount\b[^"]*"[^>]*>([^<]*)<', r.text)
    assert m, "件数表示（.fcount）がありません"
    assert m.group(1).strip() == "データ数：0件", m.group(1)


def test_page_references_rows_endpoint_for_partial_update(client, db):
    # フィルタ変更時に表部分だけを差し替えるため、ページ側の
    # スクリプトがフラグメントのエンドポイントを参照すること。
    seed_settings(db)
    _seed_baseline(db)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    assert ROWS_URL in r.text, (
        f"ページが {ROWS_URL} を参照して部分更新していません")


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


# ------------------------------------------------------------ 初期表示（行なし）


def test_initial_display_has_prompt_and_no_rows(client, db):
    # 初期表示はフィルタと案内だけを描画し、イベントの行は
    # 描画しない（行はフィルタ変更時にフラグメントで取得する）。
    seed_settings(db)
    _seed_baseline(db)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    assert "銘柄を選択してください。" in r.text, (
        "銘柄未選択では選択を促す案内を出す")
    assert _rows(r.text) == [], (
        f"初期表示でイベントの行を描画してはいけない: {_rows(r.text)}")
    assert "適用後の保有" in r.text


def test_initial_display_has_no_rows_even_with_query_params(client, db):
    # ページ本体はクエリパラメタでサーバ描画の行を出さない。
    # 絞り込んだ行はフラグメントのエンドポイントだけが返す。
    seed_settings(db)
    _seed_baseline(db, code="9999", broker=BROKER_A, abs_shares=100)
    r = client.get("/holding-events", params={"code": "9999"})
    assert r.status_code == 200, r.status_code
    assert _rows(r.text) == [], _rows(r.text)


# ------------------------------------------------------------ フラグメント: 絞り込み


def test_rows_endpoint_returns_only_the_selected_code(client, db):
    seed_settings(db)
    _seed_baseline(db, code="9999", broker=BROKER_A, abs_shares=100)
    _seed_baseline(db, code="9999", broker=BROKER_B, abs_shares=234)
    _seed_baseline(db, code="8888", broker=BROKER_B, abs_shares=345)
    r = _get_rows(client, code="9999")
    rows = _rows(r.text)
    assert len(rows) == 2, rows
    contents = [c[6] for c in rows]
    assert any("100株" in c for c in contents), contents
    assert any("234株" in c for c in contents), contents
    assert not any("345株" in c for c in contents), contents


def test_rows_endpoint_is_a_fragment_not_a_page(client, db):
    # 返却は表の行部分の HTML だけ（ページ全体・表の外枠・
    # フィルタは含めない）。差し替え先はページ側の tbody。
    seed_settings(db)
    _seed_baseline(db)
    r = _get_rows(client, code="9999")
    assert "text/html" in r.headers.get("content-type", ""), r.headers
    assert "<table" not in r.text
    assert "<select" not in r.text
    assert "<html" not in r.text
    assert _rows(r.text), r.text


def test_rows_endpoint_broker_filter_narrows(client, db):
    seed_settings(db)
    _seed_baseline(db, code="9999", broker=BROKER_A, abs_shares=100)
    _seed_baseline(db, code="9999", broker=BROKER_B, abs_shares=234)
    r = _get_rows(client, code="9999", broker=BROKER_B)
    rows = _rows(r.text)
    assert len(rows) == 1, rows
    assert rows[0][2] == BROKER_B, rows[0]
    assert "234株" in rows[0][6], rows[0]


def test_rows_endpoint_account_type_filter_narrows(client, db):
    seed_settings(db)
    _seed_baseline(db, code="9999", account_type="特定",
                   broker=BROKER_A, abs_shares=100)
    _seed_baseline(db, code="9999", account_type="NISA",
                   broker=BROKER_A, abs_shares=234)
    r = _get_rows(client, code="9999", account_type="NISA")
    rows = _rows(r.text)
    assert len(rows) == 1, rows
    assert rows[0][3] == "NISA", rows[0]
    assert "234株" in rows[0][6], rows[0]


def test_rows_endpoint_unspecified_broker_and_account_mean_no_condition(
        client, db):
    # 証券会社・口座区分が未指定（空）なら条件に含めない:
    # その銘柄の全キーの行が返る（未指定キーのみ、ではない）。
    seed_settings(db)
    _seed_baseline(db, code="9999", account_type="特定",
                   broker=BROKER_A, abs_shares=100)
    _seed_baseline(db, code="9999", account_type="NISA",
                   broker=BROKER_B, abs_shares=234)
    _seed_baseline(db, code="9999", account_type="普通",
                   broker=None, abs_shares=345)
    for params in ({"code": "9999"},
                   {"code": "9999", "broker": "", "account_type": ""}):
        r = _get_rows(client, **params)
        rows = _rows(r.text)
        assert len(rows) == 3, (params, rows)


def test_rows_endpoint_no_match_returns_no_rows(client, db):
    seed_settings(db)
    _seed_baseline(db, code="9999", broker=BROKER_A, abs_shares=100)
    r = _get_rows(client, code="9999", broker=BROKER_B)
    assert _rows(r.text) == [], _rows(r.text)


def test_rows_endpoint_null_broker_row_shows_dash_broker(client, db):
    # 証券会社が NULL のキーの行は、証券会社列に「―」と表示される
    # （#254 の現行仕様）。フラグメントの返却でも同じ。
    seed_settings(db)
    _seed_baseline(db, code="9999", broker=None, abs_shares=100)
    _seed_baseline(db, code="9999", broker=BROKER_A, abs_shares=234)
    r = _get_rows(client, code="9999")
    rows = _rows(r.text)
    assert len(rows) == 2, rows
    null_rows = [c for c in rows if "100株" in c[6]]
    broker_rows = [c for c in rows if "234株" in c[6]]
    assert null_rows and broker_rows, rows
    assert null_rows[0][2] == "―", null_rows[0]
    assert broker_rows[0][2] == BROKER_A, broker_rows[0]


# ------------------------------------------------------------ フラグメント: 表示仕様


def test_rows_endpoint_kind_and_source_labels(client, db):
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
    r = _get_rows(client, code="9999")
    for label in ("保有状態", "分割・併合", "移管・移動", "その他の取得",
                  "買い履歴", "手動"):
        assert label in r.text, f"表示名「{label}」がありません"


def test_rows_endpoint_voided_event_shows_user_deleted(client, db):
    seed_settings(db)
    _seed_baseline(db, on=datetime.date(2026, 1, 10))
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 11),
                delta_shares=50, price=1000,
                voided_at=datetime.datetime(
                    2026, 1, 12, tzinfo=datetime.timezone.utc))
    r = _get_rows(client, code="9999")
    assert "ユーザー削除済み" in r.text


def test_rows_endpoint_absorbed_delta_shows_reflected(client, db):
    seed_settings(db)
    # 基点より前の差分は基点に吸収される（導出では効かない）。
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 5),
                delta_shares=50, price=1000)
    _seed_baseline(db, on=datetime.date(2026, 1, 10))
    r = _get_rows(client, code="9999")
    assert "一覧に反映済み" in r.text


def test_rows_endpoint_applied_state_from_derivation(client, db):
    seed_settings(db)
    # 記録時の shares_after／avg_price_after には導出結果と食い違う
    # 値を入れておく。「適用後の保有」は導出の値（100株）を出し、
    # 記録列の値（777／333）は出さない。
    _seed_event(db, code="1111", kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 5),
                delta_shares=100, price=1000,
                shares_before=0, shares_after=777,
                avg_price_before=None, avg_price_after=333)
    r = _get_rows(client, code="1111")
    assert "777" not in r.text
    assert "333" not in r.text
    assert "100" in r.text


def test_rows_endpoint_applied_state_accumulates(client, db):
    seed_settings(db)
    _seed_baseline(db, on=datetime.date(2026, 1, 10),
                   abs_shares=100, abs_avg_price=500)
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 11),
                delta_shares=100, price=1500)
    r = _get_rows(client, code="9999")
    # 基点 100株@500 の後に +100株@1500 → 200株（加重平均 1000）。
    assert "200" in r.text
    assert ("1,000" in r.text) or ("1000" in r.text)


def test_rows_endpoint_sorted_by_event_date_across_keys(client, db):
    # #254 の現行仕様: 複数キーのイベントはキー単位の塊順ではなく
    # 発生日昇順（キー間は安定ソート、キー内は導出順）。
    seed_settings(db)
    _seed_baseline(db, code="9999", account_type="特定", broker=BROKER_A,
                   on=datetime.date(2026, 1, 20), abs_shares=100)
    _seed_baseline(db, code="9999", account_type="NISA", broker=BROKER_B,
                   on=datetime.date(2026, 1, 10), abs_shares=234)
    r = _get_rows(client, code="9999")
    rows = _rows(r.text)
    assert len(rows) == 2, rows
    dates = [c[0] for c in rows]
    assert dates == ["2026-01-10", "2026-01-20"], (
        f"発生日昇順に表示する: {dates}")
    brokers = [c[2] for c in rows]
    assert brokers == [BROKER_B, BROKER_A], brokers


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
