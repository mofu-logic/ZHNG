"""Issue #254「証券会社のフォーム必須化と保有イベントフィルタ改修」
の仕様テスト。

仕様の正典は Issue #254 本文＋2026-12-04 の追加コメント。要点:

1. 証券会社のフォーム必須化（画面側のみ。API は従来どおり
   証券会社なしを受けられることは変えない）:
   - 買いの追加フォーム（history.html の #buy-form）と売りの
     追加フォーム（#sell-form）の証券会社 select: 初期は空の
     「選択してください」とし、required を付け、「未指定」の
     選択肢を無くす。
   - 株式イベント追加フォーム（#stock-event-form）: 単一キー側の
     証券会社 select、移管の移管元/移管先の証券会社 select も
     同様に必須化し「未指定」を無くす。
2. 株式イベントの「種別」に選び方ポップアップ: 種別のタイトルの
   横に既存部品 .help（「？」アイコン、data-tip 属性）で5種別の
   説明を出す。名称「単価付け替え」は変更しない。
3. 保有イベント画面（/holding-events）のフィルタ改修:
   - フィルタの並びは 銘柄／証券会社／口座区分。
   - 証券会社・口座区分の空の選択肢（未指定）は「条件に含めない」
     意味にする。証券会社を指定しなければ全証券会社のイベントが
     出る（未指定キーのみ、ではない）。口座区分も同様。
   - 「保有イベントを表示」ボタンは廃止する。
   - ※ Issue #258 で上書き: 絞り込みはフォーム送信によるサーバ側
     からクライアント側の即時絞り込みに変わった。そのため本
     ファイルの保有イベントのテストのうち旧方式（フォーム送信・
     クエリパラメタでのサーバ側絞り込み）を固定していた3件は、
     サーバ描画の前提（フィルタがフォームでないこと、全件描画と
     行の data 属性でキーを区別できること）を固定する形に
     書き換えた。絞り込みの実動作は
     tests_e2e/test_holding_events_filter_258.py が固定する。
   - 表の列順は 発生日／記録日時／証券会社／口座区分／種別／
     発生源／内容／適用後の保有／状態。
   - 銘柄だけを選んだ場合は、その銘柄の全キー（口座区分×
     証券会社）のイベントが表示される。
4. 実績に合わせるダイアログ（dashboard.html）: 対象の保有の
   証券会社がダイアログ内に表示されること（対象行の data 属性
   経由で対象文に証券会社を含む形を想定）。

Red の確認（想定）: 現行実装では証券会社 select に required が
無く「未指定」選択肢があり、種別の .help が無く、/holding-events
はキー（銘柄×口座区分×証券会社）を全て選ばないと表を出さず
列にも証券会社・口座区分が無く、実績に合わせるボタンに対象の
証券会社の data 属性が無いため、各テストは仕様の未実装を理由に
失敗する想定。API が証券会社なしを受け付けるテストだけは現行
でも通る（フォーム必須化が API を変えていないことの担保）。
セットアップ由来のエラー（DB 接続・スキーマ・登録の失敗）では
失敗しないこと。
"""
import datetime
import re

import pytest
from conftest import seed_settings, seed_stock_holding

BROKER_A = "テスト証券"
BROKER_B = "他証券"

KIND_HELP_LINES = (
    "分割・併合：株式の分割や併合があったとき",
    "移管：別の証券会社や口座へ、取得単価を引き継いで移すとき",
    "単価付け替え：NISA口座から課税口座へ払い出すときなど、"
    "移した先で取得単価を時価に付け替えるとき",
    "銘柄変更：銘柄コードの変更があったとき",
    "その他の取得：相続や贈与など、購入以外の方法で手に入れたとき",
)

EXPECTED_EVENT_HEADERS = [
    "発生日", "記録日時", "証券会社", "口座区分", "種別",
    "発生源", "内容", "適用後の保有", "状態",
]


# ------------------------------------------------------------ seed 補助


def _seed_broker(db, name):
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING",
        (name,),
    )
    db.commit()


def _seed_brokers(db):
    _seed_broker(db, BROKER_A)
    _seed_broker(db, BROKER_B)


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
    """holding_events にイベントを直接置く（既存の保有イベント
    テストと同じ形）。戻り値はイベント id。"""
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


def _seed_two_key_baselines(db):
    """同一銘柄を2キー（特定×テスト証券／NISA×他証券）で seed する。
    基点の株数をキーごとに変え、表に出たイベントを区別できるように
    する（100株＝テスト証券／特定、234株＝他証券／NISA）。"""
    _seed_brokers(db)
    _seed_event(db, code="9999", account_type="特定", broker=BROKER_A,
                on=datetime.date(2026, 1, 10),
                abs_shares=100, abs_avg_price=800)
    _seed_event(db, code="9999", account_type="NISA", broker=BROKER_B,
                on=datetime.date(2026, 1, 11),
                abs_shares=234, abs_avg_price=900)


def _seed_holding_with_broker(db, broker=BROKER_A):
    _seed_stock(db, "9999")
    _seed_broker(db, broker)
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES ('9999', '特定', %s, 800, 100)",
        (broker,),
    )
    db.commit()


# ------------------------------------------------------------ HTML 補助


def _form_segment(page, form_id):
    m = re.search(
        rf'<form[^>]*id="{form_id}"[^>]*>(.*?)</form>', page, re.S)
    assert m, f"フォーム #{form_id} が画面にありません"
    return m.group(0), m.group(1)


def _select(segment, name):
    """segment 内の name 属性の select を (属性文字列, 選択肢) で返す。
    選択肢は (value, ラベル) のリスト。"""
    m = re.search(
        rf'<select([^>]*name="{name}"[^>]*)>(.*?)</select>',
        segment, re.S)
    assert m, f'select name="{name}" がありません'
    options = []
    for attrs, label in re.findall(
            r"<option([^>]*)>(.*?)</option>", m.group(2), re.S):
        value = re.search(r'value="([^"]*)"', attrs)
        text = re.sub(r"<[^>]+>", " ", label)
        options.append((value.group(1) if value else text.strip(),
                        re.sub(r"\s+", " ", text).strip()))
    return m.group(1), options


def _assert_broker_select_required(segment, name):
    attrs, options = _select(segment, name)
    assert "required" in attrs, (
        f'select name="{name}" に required がありません: {attrs}')
    assert options, f'select name="{name}" に選択肢がありません'
    assert options[0] == ("", "選択してください"), (
        f'select name="{name}" の最初の選択肢は値 "" の'
        f'「選択してください」であること: {options}')
    labels = [label for _value, label in options]
    assert "未指定" not in labels, (
        f'select name="{name}" に「未指定」の選択肢が残っています: '
        f"{options}")
    values = [value for value, _label in options]
    assert "未指定" not in values, options


def _data_rows(page):
    """data 属性を持つ表の行を (data 属性 dict, 行テキスト) で返す。"""
    rows = []
    for attrs, row_html in re.findall(
            r"<tr([^>]*)>(.*?)</tr>", page, re.S):
        data = dict(re.findall(r'data-([\w-]+)="([^"]*)"', attrs))
        if not data:
            continue
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", row_html))
        rows.append((data, text.strip()))
    return rows


def _table_segment(page):
    m = re.search(r"<table[^>]*>(.*?)</table>", page, re.S)
    assert m, "イベントの表が画面にありません"
    return m.group(0)


def _table_headers(page):
    table = _table_segment(page)
    head = re.search(r"<thead>(.*?)</thead>", table, re.S)
    assert head, "表に thead がありません"
    return [
        re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h)).strip()
        for h in re.findall(r"<th[^>]*>(.*?)</th>", head.group(1), re.S)
    ]


# ------------------------------------- 1. 買い/売りフォームの必須化


@pytest.mark.parametrize("form_id", ["buy-form", "sell-form"])
def test_history_broker_select_is_required(client, db, form_id):
    seed_settings(db)
    _seed_brokers(db)
    seed_stock_holding(db, code="1001", name="銘柄1001")
    page = client.get("/history").text
    _tag, segment = _form_segment(page, form_id)
    _assert_broker_select_required(segment, "broker")
    # 登録済みの証券会社は選択肢として残る。
    _attrs, options = _select(segment, "broker")
    values = [value for value, _label in options]
    assert BROKER_A in values and BROKER_B in values, options


# ------------------------------------- 1. 株式イベントフォームの必須化


@pytest.mark.parametrize("name", ["broker", "from_broker", "to_broker"])
def test_stock_event_broker_selects_are_required(client, db, name):
    seed_settings(db)
    _seed_brokers(db)
    seed_stock_holding(db, code="1001", name="銘柄1001")
    page = client.get("/history").text
    _tag, segment = _form_segment(page, "stock-event-form")
    _assert_broker_select_required(segment, name)


# ------------------------------------- 2. 種別の選び方ポップアップ


def test_stock_event_kind_help_popup_lists_all_kinds(client, db):
    seed_settings(db)
    _seed_brokers(db)
    seed_stock_holding(db, code="1001", name="銘柄1001")
    page = client.get("/history").text
    _tag, segment = _form_segment(page, "stock-event-form")
    # 種別の select の近く（種別のラベル内）に既存部品 .help があり、
    # 「？」アイコンで、data-tip に5種別すべての説明が入る。
    kind_at = segment.index('name="kind"')
    around = segment[max(0, kind_at - 2000):kind_at + 2000]
    helps = re.findall(
        r'<span[^>]*class="help"[^>]*data-tip="([^"]*)"[^>]*>'
        r"\s*(.*?)\s*</span>",
        around, re.S)
    assert helps, "種別の横に .help（data-tip 付き）がありません"
    tips = "\n".join(tip for tip, _icon in helps)
    icons = [icon.strip() for _tip, icon in helps]
    assert any(icon in ("?", "？") for icon in icons), icons
    for line in KIND_HELP_LINES:
        assert line in tips, f"data-tip に説明がありません: {line}"


def test_stock_event_kind_options_keep_reprice_name(client, db):
    seed_settings(db)
    _seed_brokers(db)
    seed_stock_holding(db, code="1001", name="銘柄1001")
    page = client.get("/history").text
    _tag, segment = _form_segment(page, "stock-event-form")
    _attrs, options = _select(segment, "kind")
    labels = [label for _value, label in options]
    # 名称「単価付け替え」は変更しない。
    assert "単価付け替え" in labels, options
    for label in ("分割・併合", "移管", "銘柄変更", "その他の取得"):
        assert label in labels, options


# ------------------------------------- 3. /holding-events のフィルタ改修


def test_holding_events_filter_order_and_no_submit_button(client, db):
    # Issue #258 追随: #254 の意図（並びは 銘柄／証券会社／口座区分、
    # 「保有イベントを表示」ボタンが無いこと）は残し、方式は新仕様
    # （フォーム送信ではなく div.filters 内の select でクライアント
    # 側が絞る）に合わせる。select が <form> に包まれていないことの
    # 汎用形は tests/test_holding_events_page.py が固定するため、
    # ここではフィルタ領域そのものの形に絞る。
    seed_settings(db)
    _seed_two_key_baselines(db)
    page = client.get("/holding-events").text
    m = re.search(
        r'<div[^>]*class="filters"[^>]*>(.*?)</div>', page, re.S)
    assert m, "保有イベントのフィルタ領域（div.filters）がありません"
    segment = m.group(1)
    # フィルタの並びは 銘柄／証券会社／口座区分。
    names = re.findall(r'<select[^>]*name="([^"]+)"', segment)
    assert names == ["code", "broker", "account_type"], names
    # 「保有イベントを表示」ボタンは廃止する（フィルタ領域にも
    # 画面全体にも無い）。
    assert "保有イベントを表示" not in page
    assert "<button" not in segment, segment
    # select の変更でフォーム送信は起きない: onchange の送信
    # ハンドラは無く、送信を起こす文字列もフィルタ領域に無い。
    onchange = re.findall(r'onchange="([^"]*)"', segment)
    assert not any("submit" in handler for handler in onchange), (
        f"select の onchange 送信が残っています: {onchange}")
    assert "submit" not in segment, segment


def test_holding_events_code_only_shows_all_keys(client, db):
    seed_settings(db)
    _seed_two_key_baselines(db)
    r = client.get("/holding-events", params={"code": "9999"})
    assert r.status_code == 200, r.status_code
    table = _table_segment(r.text)
    # 銘柄だけを選んだ場合は、その銘柄の全キー（口座区分×証券会社）
    # のイベントが表示される。
    assert "100" in table and "234" in table, table
    assert BROKER_A in table and BROKER_B in table, table
    assert "特定" in table and "NISA" in table, table


def test_holding_events_empty_filters_mean_no_condition(client, db):
    seed_settings(db)
    _seed_two_key_baselines(db)
    # 証券会社・口座区分の空の選択肢は「条件に含めない」意味:
    # 空で送っても未指定キーのみには絞られない。
    r = client.get(
        "/holding-events",
        params={"code": "9999", "broker": "", "account_type": ""})
    assert r.status_code == 200, r.status_code
    table = _table_segment(r.text)
    assert "100" in table and "234" in table, table


def test_holding_events_broker_key_carried_in_row_data(client, db):
    # Issue #258 追随（旧 test_holding_events_broker_filter_narrows_
    # to_that_key）: #254 の意図「証券会社で対象キーが絞れること」は、
    # 新仕様ではクライアント側が各行の data-broker で判定して絞る。
    # 単体テスト側ではその前提として、(1) クエリパラメタで証券会社を
    # 指定してもサーバは絞らず両キーの行が描画されること、(2) 各行の
    # data-broker がその行のキーと一致し、証券会社ごとにそのキーの
    # 行だけを取り分けられることを固定する。実際の絞り込み表示は
    # tests_e2e/test_holding_events_filter_258.py が固定する。
    seed_settings(db)
    _seed_two_key_baselines(db)
    r = client.get(
        "/holding-events",
        params={"code": "9999", "broker": BROKER_B})
    assert r.status_code == 200, r.status_code
    rows = _data_rows(r.text)
    assert len(rows) == 2, rows
    assert all(data.get("code") == "9999" for data, _text in rows), rows
    by_broker = {data.get("broker"): text for data, text in rows}
    assert set(by_broker) == {BROKER_A, BROKER_B}, by_broker
    assert "234" in by_broker[BROKER_B], by_broker[BROKER_B]
    assert "100" not in by_broker[BROKER_B], by_broker[BROKER_B]
    assert "100" in by_broker[BROKER_A], by_broker[BROKER_A]


def test_holding_events_account_key_carried_in_row_data(client, db):
    # Issue #258 追随（旧 test_holding_events_account_filter_narrows_
    # to_that_key）: 証券会社と同様、口座区分で対象キーが絞れることの
    # 前提として、(1) クエリパラメタで口座区分を指定してもサーバは
    # 絞らず両キーの行が描画されること、(2) 各行の
    # data-account-type がその行のキーと一致し、口座区分ごとにその
    # キーの行だけを取り分けられることを固定する。
    seed_settings(db)
    _seed_two_key_baselines(db)
    r = client.get(
        "/holding-events",
        params={"code": "9999", "account_type": "特定"})
    assert r.status_code == 200, r.status_code
    rows = _data_rows(r.text)
    assert len(rows) == 2, rows
    assert all(data.get("code") == "9999" for data, _text in rows), rows
    by_account = {
        data.get("account-type"): text for data, text in rows}
    assert set(by_account) == {"特定", "NISA"}, by_account
    assert "100" in by_account["特定"], by_account["特定"]
    assert "234" not in by_account["特定"], by_account["特定"]
    assert "234" in by_account["NISA"], by_account["NISA"]


def test_holding_events_table_header_order(client, db):
    seed_settings(db)
    _seed_two_key_baselines(db)
    r = client.get("/holding-events", params={"code": "9999"})
    assert r.status_code == 200, r.status_code
    assert _table_headers(r.text) == EXPECTED_EVENT_HEADERS, (
        _table_headers(r.text))


# ------------------------------------- 4. 実績に合わせるダイアログ


def test_align_button_carries_broker_in_data_attribute(client, db):
    seed_settings(db)
    _seed_holding_with_broker(db)
    page = client.get("/").text
    m = re.search(r"<button[^>]*data-holding-align[^>]*>", page)
    assert m, "実績に合わせるボタンがありません"
    tag = m.group(0)
    # 対象行の data 属性経由で証券会社をダイアログへ渡す。
    assert f'data-broker="{BROKER_A}"' in tag, tag


def test_align_dialog_target_text_uses_broker(client, db):
    seed_settings(db)
    _seed_holding_with_broker(db)
    page = client.get("/").text
    # ダイアログの対象文（#holding-align-target）を組み立てる側が
    # ボタンの証券会社 data 属性を使い、対象文に証券会社を含む。
    marker = "querySelectorAll('[data-holding-align]')"
    assert marker in page, "実績に合わせるボタンのクリック処理がありません"
    handler = page[page.index(marker):]
    handler = handler[:handler.index("holding-align-save")]
    assert "dataset.broker" in handler, handler
    assert "alignTarget" in handler, handler


# ------------------------------------- API は従来どおり（担保）


def test_buy_api_still_accepts_missing_broker(client, db):
    # フォーム必須化は画面側のみ: API は従来どおり証券会社なしの
    # 買い登録を受け付ける。
    seed_settings(db)
    _seed_stock(db, "9999")
    r = client.post(
        "/api/v1/buys",
        json={
            "code": "9999", "name": "テスト銘柄", "avg_price": 1000,
            "shares": 100, "executed_shares": 100,
            "executed_date": "2026-01-10",
            "status": "約定済", "account_type": "特定",
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body.get("broker") is None, body
