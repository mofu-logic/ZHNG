"""保有銘柄一覧の証券会社／売却候補フィルタと判断日の自動更新。

仕様の正本は docs/screens/holdings.md（合意済み）:

A. フィルタ追加（サーバ側絞り込み、ADR-008）
- GET /holdings/rows に broker=<証券会社名> を追加: その証券会社
  の保有だけに絞る。未指定・空は絞らない。既存フィルタと AND。
- GET /holdings/rows に funding=only を追加: 売却候補
  （stock_judgments.funding_target が真）の銘柄だけに絞る。
  未指定・それ以外の値は絞らない。
- 画面に #f-broker（先頭「すべて」value=""、続いて brokers の
  名前を名前順）、#f-funding（チェックボックス、ラベル
  「売却候補のみ」）、#f-clear（すべてのフィルタ条件を初期状態
  に戻し行が全件に差し替わる。ソートは対象外）を追加する。

B. 判断日の自動更新
- StockJudgmentIn から judgment_on を外す。リクエストに含まれて
  いても無視される。応答の judgment_on は従来どおり返す。
- policy／judgment_note／funding_target のいずれかが保存値と
  実際に異なるときだけ judgment_on を当日（JST）で更新する。
- 正規化: テキストは空文字を None と同値、funding_target は
  None を False と同値として比べる。
- 変化が無い保存では judgment_on は変わらない。
- 判断レコードが無い銘柄で値のある判断を初めて保存したら当日、
  すべて空なら judgment_on は付かない。
- 判断の編集ダイアログに「判断日」の日付入力欄は無い。保存
  ペイロードに judgment_on を含めない。

当日は datetime.now(ZoneInfo("Asia/Tokyo")).date() で求める
（tests/test_candidates.py の先行事例に倣う）。
"""
import re
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from conftest import seed_settings, seed_stock_holding

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = REPO_ROOT / "web" / "app" / "templates" / "dashboard.html"

PAST = date(2020, 1, 1)
PAST_ISO = PAST.isoformat()


def _today():
    return datetime.now(ZoneInfo("Asia/Tokyo")).date()


def _today_iso():
    return _today().isoformat()


# ------------------------------------------------------------------ seed

def _seed(db):
    """保有3件: 1111 A証券/特定, 2222 B証券/NISA, 3333 A証券/特定。

    2222 だけ売却候補（funding_target=True）。3333 は判断レコード
    自体が無い。利回り（現在値）: 1111=4.0%, 2222=2.5%, 3333=0%。
    損益: 1111 含み益, 2222 含み損, 3333 ゼロ。
    """
    seed_settings(db)
    rows = [
        ("1111", "アルファ工業", "特定", "A証券", 800, 100, 1000, 40),
        ("2222", "ベータ食品", "NISA", "B証券", 1500, 200, 1200, 30),
        ("3333", "ガンマ薬品", "特定", "A証券", 500, 50, 500, 0),
    ]
    for code, name, account, broker, avg, shares, price, div in rows:
        db.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, %s, '東証')",
            (code, name),
        )
        db.execute(
            "INSERT INTO holdings(code, account_type, broker,"
            " avg_price, shares) VALUES (%s, %s, %s, %s, %s)",
            (code, account, broker, avg, shares),
        )
        db.execute(
            "INSERT INTO price_points(code, captured_at, price)"
            " VALUES (%s, now(), %s)",
            (code, price),
        )
        db.execute(
            "INSERT INTO dividend_benefits(code, dividend_forecast,"
            " dividend_auto) VALUES (%s, %s, %s)",
            (code, div, div),
        )
    db.execute("INSERT INTO brokers(name) VALUES ('B証券'), ('A証券')")
    db.execute(
        "INSERT INTO stock_judgments(code, policy, funding_target)"
        " VALUES ('1111', '配当・優待', FALSE),"
        " ('2222', '値上がり', TRUE)"
    )
    db.commit()


def _codes(fragment):
    return re.findall(r'<td class="code">.*?>(\d{4})<', fragment, re.S)


def _rows(client, **params):
    r = client.get("/holdings/rows", params=params)
    assert r.status_code == 200, r.text
    return _codes(r.text)


def _seed_judgment(db, code="9999", **fields):
    cols = list(fields)
    if cols:
        db.execute(
            f"INSERT INTO stock_judgments(code, {', '.join(cols)})"
            f" VALUES ({', '.join(['%s'] * (len(cols) + 1))})",
            (code, *fields.values()),
        )
    else:
        db.execute(
            "INSERT INTO stock_judgments(code) VALUES (%s)", (code,)
        )
    db.commit()


def _judgment_row(db, code="9999"):
    return db.execute(
        "SELECT * FROM stock_judgments WHERE code = %s", (code,)
    ).fetchone()


def _put(client, payload, code="9999"):
    r = client.put(f"/api/v1/stock-judgments/{code}", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------- broker フィルタ

def test_rows_broker_filter_returns_only_matching(client, db):
    _seed(db)
    assert _rows(client, broker="A証券") == ["1111", "3333"]
    assert _rows(client, broker="B証券") == ["2222"]
    assert _rows(client, broker="存在しない証券") == []


def test_rows_broker_unset_or_empty_returns_all(client, db):
    _seed(db)
    assert _rows(client) == ["1111", "2222", "3333"]
    assert _rows(client, broker="") == ["1111", "2222", "3333"]


def test_rows_broker_combines_with_other_filters(client, db):
    _seed(db)
    # 口座との AND
    assert _rows(client, broker="A証券", account="特定") == ["1111", "3333"]
    assert _rows(client, broker="A証券", account="NISA") == []
    assert _rows(client, broker="B証券", account="NISA") == ["2222"]
    # 検索との AND
    assert _rows(client, broker="A証券", q="ガンマ") == ["3333"]
    assert _rows(client, broker="B証券", q="ガンマ") == []
    # 方針との AND
    assert _rows(client, broker="A証券", policy=["配当"]) == ["1111"]
    assert _rows(client, broker="B証券", policy=["配当"]) == []
    # 損益との AND
    assert _rows(client, broker="A証券", pnl="pos") == ["1111", "3333"]
    assert _rows(client, broker="B証券", pnl="neg") == ["2222"]
    assert _rows(client, broker="A証券", pnl="neg") == []
    # 利回りとの AND（現在値: 1111=4.0% のみ 3% 以上）
    assert _rows(
        client, broker="A証券", yield_type="ynow", yield_min="3"
    ) == ["1111"]
    assert _rows(
        client, broker="B証券", yield_type="ynow", yield_min="3"
    ) == []


# ------------------------------------------------------ funding フィルタ

def test_rows_funding_only_returns_funding_targets(client, db):
    _seed(db)
    assert _rows(client, funding="only") == ["2222"]


def test_rows_funding_only_excludes_false_and_missing(client, db):
    # 1111 は funding_target=False、3333 は判断レコード無し。
    # どちらも funding=only では含まれない（_seed の前提を明示）。
    _seed(db)
    result = _rows(client, funding="only")
    assert "1111" not in result
    assert "3333" not in result


def test_rows_funding_other_values_do_not_filter(client, db):
    _seed(db)
    assert _rows(client) == ["1111", "2222", "3333"]
    assert _rows(client, funding="") == ["1111", "2222", "3333"]
    assert _rows(client, funding="all") == ["1111", "2222", "3333"]
    assert _rows(client, funding="true") == ["1111", "2222", "3333"]


def test_rows_funding_combines_with_broker(client, db):
    _seed(db)
    assert _rows(client, funding="only", broker="B証券") == ["2222"]
    assert _rows(client, funding="only", broker="A証券") == []


# ------------------------------------------------------------ フィルタ UI

def test_dashboard_renders_broker_select_in_name_order(client, db):
    _seed(db)
    page = client.get("/").text
    m = re.search(
        r'<select[^>]*id="f-broker"[^>]*>(.*?)</select>', page, re.S
    )
    assert m, "証券会社セレクト #f-broker が描画されていません"
    options = re.findall(
        r'<option[^>]*value="([^"]*)"[^>]*>([^<]*)</option>', m.group(1)
    )
    # brokers を名前順に並べた選択肢（挿入順は B証券→A証券）。
    assert options == [("", "すべて"), ("A証券", "A証券"), ("B証券", "B証券")], options


def test_dashboard_renders_funding_checkbox_and_clear_button(client, db):
    _seed(db)
    page = client.get("/").text
    m = re.search(r'<input[^>]*id="f-funding"[^>]*>', page)
    assert m, "売却候補チェックボックス #f-funding がありません"
    assert 'type="checkbox"' in m.group(0)
    assert "売却候補のみ" in page
    assert re.search(r'<button[^>]*id="f-clear"[^>]*>', page), (
        "「フィルタをクリア」ボタン #f-clear がありません"
    )
    assert "フィルタをクリア" in page


def test_dashboard_script_sends_broker_and_funding_params():
    src = DASHBOARD.read_text(encoding="utf-8")
    assert "f-broker" in src and "f-funding" in src and "f-clear" in src
    assert re.search(r"params\.set\('broker'", src), (
        "applyFilter が broker パラメータを送っていません"
    )
    assert re.search(r"params\.set\('funding',\s*'only'\)", src) or (
        "funding" in src and "'only'" in src
    ), "applyFilter が funding=only パラメータを送っていません"


# ------------------------------------------------------ 判断日: 変化あり

def test_judgment_change_policy_updates_judgment_on_to_today(client, db):
    seed_stock_holding(db)
    _seed_judgment(
        db, judgment_on=PAST, policy="配当", judgment_note="メモ",
        funding_target=False,
    )
    body = _put(client, {"policy": "値上がり"})
    assert body["judgment_on"] == _today_iso()
    assert _judgment_row(db)["judgment_on"] == _today()


def test_judgment_change_note_updates_judgment_on_to_today(client, db):
    seed_stock_holding(db)
    _seed_judgment(
        db, judgment_on=PAST, policy="配当", judgment_note="旧メモ",
        funding_target=False,
    )
    body = _put(client, {"judgment_note": "新しいメモ"})
    assert body["judgment_on"] == _today_iso()
    assert _judgment_row(db)["judgment_on"] == _today()


def test_judgment_change_funding_updates_judgment_on_to_today(client, db):
    seed_stock_holding(db)
    _seed_judgment(
        db, judgment_on=PAST, policy="配当", judgment_note="メモ",
        funding_target=False,
    )
    body = _put(client, {"funding_target": True})
    assert body["judgment_on"] == _today_iso()
    assert _judgment_row(db)["judgment_on"] == _today()


def test_judgment_clearing_a_value_counts_as_change(client, db):
    seed_stock_holding(db)
    _seed_judgment(
        db, judgment_on=PAST, policy="配当", judgment_note="メモ",
        funding_target=True,
    )
    body = _put(client, {"judgment_note": None})
    assert body["judgment_on"] == _today_iso()


# ------------------------------------------------------ 判断日: 変化なし

def test_judgment_no_change_keeps_past_judgment_on(client, db):
    seed_stock_holding(db)
    _seed_judgment(
        db, judgment_on=PAST, policy="配当・優待",
        judgment_note="継続保有", funding_target=True,
    )
    body = _put(client, {
        "policy": "配当・優待", "judgment_note": "継続保有",
        "funding_target": True,
    })
    assert body["judgment_on"] == PAST_ISO
    assert _judgment_row(db)["judgment_on"] == PAST


def test_judgment_empty_update_keeps_past_judgment_on(client, db):
    seed_stock_holding(db)
    _seed_judgment(
        db, judgment_on=PAST, policy="配当", judgment_note="メモ",
        funding_target=False,
    )
    body = _put(client, {})
    assert body["judgment_on"] == PAST_ISO


# ------------------------------------------------- 判断日: リクエスト無視

def test_judgment_on_in_request_is_ignored(client, db):
    seed_stock_holding(db)
    _seed_judgment(
        db, judgment_on=PAST, policy="配当", judgment_note="メモ",
        funding_target=False,
    )
    # judgment_on だけを送っても日付はその値にならない。
    body = _put(client, {"judgment_on": "1999-12-31"})
    assert body["judgment_on"] == PAST_ISO
    assert _judgment_row(db)["judgment_on"] == PAST
    # 変化の無い他の項目と一緒に送っても同様。
    body = _put(client, {
        "judgment_on": "1999-12-31", "policy": "配当",
        "judgment_note": "メモ", "funding_target": False,
    })
    assert body["judgment_on"] == PAST_ISO


def test_judgment_on_in_request_not_used_when_changed(client, db):
    seed_stock_holding(db)
    _seed_judgment(db, judgment_on=PAST, judgment_note="旧メモ")
    body = _put(client, {
        "judgment_on": "1999-12-31", "judgment_note": "新しいメモ",
    })
    # 変化がある場合はリクエストの日付ではなく当日になる。
    assert body["judgment_on"] == _today_iso()


def test_stock_judgment_in_schema_has_no_judgment_on():
    from app.schemas import StockJudgmentIn, StockJudgmentOut

    assert "judgment_on" not in StockJudgmentIn.model_fields
    # 応答側は従来どおり judgment_on を返す。
    assert "judgment_on" in StockJudgmentOut.model_fields


# -------------------------------------------------------- 判断日: 初回保存

def test_judgment_first_save_with_value_sets_today(client, db):
    seed_stock_holding(db)
    body = _put(client, {"judgment_note": "初めての判断"})
    assert body["judgment_on"] == _today_iso()
    assert _judgment_row(db)["judgment_on"] == _today()


def test_judgment_first_save_funding_only_sets_today(client, db):
    seed_stock_holding(db)
    body = _put(client, {"funding_target": True})
    assert body["judgment_on"] == _today_iso()


def test_judgment_first_save_all_empty_sets_no_date(client, db):
    seed_stock_holding(db)
    body = _put(client, {
        "policy": None, "judgment_note": None, "funding_target": False,
    })
    assert body["judgment_on"] is None
    row = _judgment_row(db)
    assert row is None or row["judgment_on"] is None


def test_judgment_first_save_empty_strings_sets_no_date(client, db):
    seed_stock_holding(db)
    body = _put(client, {
        "policy": "", "judgment_note": "", "funding_target": None,
    })
    assert body["judgment_on"] is None


# ---------------------------------------------------------- 判断日: 正規化

def test_judgment_empty_string_equals_none_no_change(client, db):
    seed_stock_holding(db)
    _seed_judgment(
        db, judgment_on=PAST, policy=None, judgment_note=None,
        funding_target=None,
    )
    body = _put(client, {
        "policy": "", "judgment_note": "", "funding_target": False,
    })
    assert body["judgment_on"] == PAST_ISO
    assert _judgment_row(db)["judgment_on"] == PAST


def test_judgment_none_equals_stored_empty_string_no_change(client, db):
    seed_stock_holding(db)
    _seed_judgment(
        db, judgment_on=PAST, policy="", judgment_note="",
        funding_target=False,
    )
    body = _put(client, {
        "policy": None, "judgment_note": None, "funding_target": None,
    })
    assert body["judgment_on"] == PAST_ISO


def test_judgment_none_funding_equals_false_no_change(client, db):
    seed_stock_holding(db)
    _seed_judgment(db, judgment_on=PAST, funding_target=None)
    body = _put(client, {"funding_target": False})
    assert body["judgment_on"] == PAST_ISO
    body = _put(client, {"funding_target": None})
    assert body["judgment_on"] == PAST_ISO


# ------------------------------------------------ 判断ダイアログ（静的）

def _judgment_editor_src():
    src = DASHBOARD.read_text(encoding="utf-8")
    start = src.index("function openJudgmentEditor")
    end = src.index("document.addEventListener('click'", start)
    return src[start:end]


def test_judgment_editor_has_no_date_input():
    section = _judgment_editor_src()
    assert "判断日" not in section, (
        "判断の編集ダイアログに「判断日」の欄が残っています"
    )
    assert "'date'" not in section and '"date"' not in section, (
        "判断の編集ダイアログに日付入力が残っています"
    )


def test_judgment_editor_payload_has_no_judgment_on():
    section = _judgment_editor_src()
    assert "judgment_on" not in section, (
        "判断の編集ダイアログが judgment_on を扱っています"
        "（初期値の読み込み・保存ペイロードのどちらも不可）"
    )
