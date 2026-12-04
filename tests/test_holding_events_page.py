"""Issue #134: 保有イベント参照画面（GET /holding-events）。

仕様（2026-12-02 確定、Issue #134 のコメントに記録済み）:

- 新しい参照画面「保有イベント」を URL /holding-events に作る。
  サイドバーで「取引履歴」の次に置く。参照のみ。
- キー（銘柄×口座区分×証券会社）を選ぶと、そのキーのイベント列を
  導出の処理順に表示する。イベントのある銘柄がキー選択の選択肢に
  出る。クエリパラメータ（code／account_type／broker）でキーを
  指定する。Issue #254 以降は、証券会社・口座区分を指定しなければ
  「条件に含めない」扱いで、銘柄のみの指定でその銘柄の全キー
  （証券会社が NULL のキーを含む）のイベントが表示される。
  証券会社が NULL のキーは、表の証券会社列に「―」と表示される。
- 表の列は「発生日／記録日時／証券会社／口座区分／種別／発生源／
  内容／適用後の保有／状態」（#254 で証券会社・口座区分を追加）。
  種別・発生源の表示名は既存の KIND_LABEL／SOURCE_LABEL
  （dashboard.html 内）と一致する（例: baseline＝保有状態、ratio＝
  分割・併合、transfer＝移管・移動、other_acquisition＝その他の
  取得、buy_lot＝買い履歴、manual＝手動）。
- void されたイベントの行に「ユーザー削除済み」、absorbed の
  差分の行に「一覧に反映済み」が出る。
- 適用後の保有の列には導出で計算した株数・平均取得単価が出る
  （記録時の shares_after 等の列の値ではない）。
- 編集・訂正・削除の操作（ボタン等）は置かない。
- キー未選択のときはイベント列を出さず、選択を促す表示になる。

Red の確認（想定）: /holding-events ルートがまだ無いため、各テストは
404 やサイドバー項目の不在など、画面が無いという期待した理由で
失敗する想定。セットアップ由来のエラーではない。
"""
import datetime
import re

from conftest import seed_settings

BROKER_A = "テスト証券"
BROKER_B = "他証券"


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


def _get(client, **params):
    return client.get("/holding-events", params=params)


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


# ------------------------------------------------------------ キー選択


def test_no_key_selected_prompts_selection_and_shows_no_table(client, db):
    seed_settings(db)
    _seed_baseline(db)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    assert "選択" in r.text, "キー未選択では選択を促す表示にする"
    assert "適用後の保有" not in r.text, (
        "キー未選択ではイベント列（表）を出さない"
    )


def test_key_options_include_codes_with_events(client, db):
    seed_settings(db)
    _seed_baseline(db, code="9999")
    _seed_baseline(db, code="8888", broker=BROKER_B)
    r = client.get("/holding-events")
    assert r.status_code == 200, r.status_code
    assert "9999" in r.text
    assert "8888" in r.text


def test_selected_key_shows_event_table_columns(client, db):
    seed_settings(db)
    _seed_baseline(db)
    r = _get(client, code="9999", account_type="特定", broker=BROKER_A)
    assert r.status_code == 200, r.status_code
    for header in ("発生日", "記録日時", "種別", "発生源", "内容",
                   "適用後の保有", "状態"):
        assert header in r.text, f"列「{header}」がありません"


def test_selected_key_shows_only_that_keys_events(client, db):
    seed_settings(db)
    _seed_baseline(db, code="9999", broker=BROKER_A)
    # 別キーのイベント（比率）は、選択したキーの表には出ない。
    _seed_baseline(db, code="8888", broker=BROKER_B)
    _seed_event(db, code="8888", broker=BROKER_B, kind="ratio",
                on=datetime.date(2026, 2, 1), ratio=3)
    r = _get(client, code="9999", account_type="特定", broker=BROKER_A)
    assert r.status_code == 200, r.status_code
    assert "保有状態" in r.text
    assert "分割・併合" not in r.text
    # 表の行としては別キーの銘柄コードは出ない（選択肢の表示は除く）。
    table_at = r.text.index("適用後の保有")
    assert "8888" not in r.text[table_at:]


def test_broker_param_selects_matching_broker_key(client, db):
    seed_settings(db)
    _seed_baseline(db, code="9999", broker=BROKER_A, abs_shares=100)
    _seed_baseline(db, code="9999", broker=BROKER_B, abs_shares=234)
    r = _get(client, code="9999", account_type="特定", broker=BROKER_B)
    assert r.status_code == 200, r.status_code
    assert "234" in r.text
    r_a = _get(client, code="9999", account_type="特定", broker=BROKER_A)
    assert r_a.status_code == 200, r_a.status_code
    table_at = r_a.text.index("適用後の保有")
    assert "234" not in r_a.text[table_at:]


def test_code_only_shows_null_broker_key_with_dash_broker(client, db):
    # Issue #254 の新仕様: 証券会社・口座区分を指定しないことは
    # 「条件に含めない」意味であり、証券会社が NULL のキーだけに
    # 絞る意味ではない（旧仕様 #155 の前提は廃止）。
    # 銘柄のみ指定で、その銘柄の全キー（証券会社が NULL のキーと
    # 証券会社ありのキー）が表示され、NULL のキーの証券会社列は
    # 「―」と表示されることを担保する。
    # 旧実装（broker 無し＝NULL キーだけ／銘柄のみでは表を出さない）
    # では、他社のキーのイベント（234株）が出ず表自体も出ないため
    # このテストは失敗する。
    seed_settings(db)
    _seed_baseline(db, code="9999", broker=None, abs_shares=100)
    _seed_baseline(db, code="9999", broker=BROKER_A, abs_shares=234)
    r = _get(client, code="9999")
    assert r.status_code == 200, r.status_code
    assert "保有状態" in r.text
    table_at = r.text.index("適用後の保有")
    table = r.text[table_at:]
    # 証券会社を指定していないのに NULL キーだけに絞られず、
    # 証券会社ありのキーのイベントも表示される。
    assert "100" in table, "証券会社が NULL のキーのイベントがありません"
    assert "234" in table, (
        "銘柄のみ指定では全キーのイベントが表示されるはずです"
        "（証券会社無し＝NULL キーのみ、ではない）"
    )
    assert BROKER_A in table
    # 行ごとにセルへ分解し、証券会社列（3列目）を確認する:
    # NULL のキーの行は「―」、証券会社ありの行は証券会社名。
    rows = []
    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S):
        cells = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip()
            for c in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.S)
        ]
        if cells:
            rows.append(cells)
    assert rows, "イベントの行がありません"
    null_rows = [c for c in rows if "100株" in c[6]]
    broker_rows = [c for c in rows if "234株" in c[6]]
    assert null_rows, rows
    assert broker_rows, rows
    assert null_rows[0][2] == "―", (
        f"証券会社が NULL のキーは証券会社列に「―」と表示する: "
        f"{null_rows[0]}"
    )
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
    r = _get(client, code="9999", account_type="特定", broker=BROKER_A)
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
    r = _get(client, code="9999", account_type="特定", broker=BROKER_A)
    assert r.status_code == 200, r.status_code
    assert "ユーザー削除済み" in r.text


def test_absorbed_delta_row_shows_reflected(client, db):
    seed_settings(db)
    # 基点より前の差分は基点に吸収される（導出では効かない）。
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 5),
                delta_shares=50, price=1000)
    _seed_baseline(db, on=datetime.date(2026, 1, 10))
    r = _get(client, code="9999", account_type="特定", broker=BROKER_A)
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
    r = _get(client, code="1111", account_type="特定", broker=BROKER_A)
    assert r.status_code == 200, r.status_code
    table_at = r.text.index("適用後の保有")
    table = r.text[table_at:]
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
    r = _get(client, code="9999", account_type="特定", broker=BROKER_A)
    assert r.status_code == 200, r.status_code
    table_at = r.text.index("適用後の保有")
    table = r.text[table_at:]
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
    r = _get(client, code="9999", account_type="特定", broker=BROKER_A)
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


# ------------------------------------------------------------ 複数キーの表示順


def test_code_only_rows_sorted_by_event_date_across_keys(client, db):
    # Issue #254 レビュー要対応-2: 銘柄のみ指定で複数キーのイベントを
    # 表示したとき、行はキー単位の塊順ではなく発生日昇順に並ぶ
    # （画面の説明文「発生順に表示」のとおり）。
    # キー順（ORDER BY account_type, broker）では NISA×他証券の方が
    # 特定×テスト証券より先に来るため、発生日が遅い 2026-01-20 の行が
    # 先に出てしまうのが修正前の挙動。
    seed_settings(db)
    _seed_baseline(db, code="9999", account_type="特定", broker=BROKER_A,
                   on=datetime.date(2026, 1, 10), abs_shares=100)
    _seed_baseline(db, code="9999", account_type="NISA", broker=BROKER_B,
                   on=datetime.date(2026, 1, 20), abs_shares=234)
    r = _get(client, code="9999")
    assert r.status_code == 200, r.status_code
    table_at = r.text.index("適用後の保有")
    table = r.text[table_at:]
    rows = []
    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S):
        cells = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip()
            for c in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.S)
        ]
        if cells:
            rows.append(cells)
    assert rows, "イベントの行がありません"
    dates = [c[0] for c in rows]
    assert dates == ["2026-01-10", "2026-01-20"], (
        f"銘柄のみ指定では発生日昇順に表示する: {dates}")
    brokers = [c[2] for c in rows]
    assert brokers == [BROKER_A, BROKER_B], brokers
