"""銘柄詳細画面（/stocks/{銘柄コード}）「操作」節の実動作。

仕様の正は docs/screens/stock-detail.md の「操作」の節:

1. 保有状態の訂正（キー＝口座区分×証券会社ごと）: 発生日・株数・
   平均取得単価を入力して「訂正する」を実行すると、そのキーに
   ついて指定した発生日時点の保有として正しい株数・平均取得
   単価が記録し直され、訂正した内容が履歴（イベント列）に残る。
   裏側は既存の基点訂正（preview_baseline_correction /
   apply_baseline_correction と API
   POST /api/v1/holding-events/{event_id}/correction-preview /
   /corrections）が正であり、導出の結果として詳細画面の
   「保有の状態」と保有銘柄一覧の値が変わる。
2. 実績に合わせる（キーごと）: 株数・平均取得単価・優待
   （なし／あり）を入力して「合わせる」を実行すると、その
   キーの保有が入力値に更新され、優待の選択内容が配当・優待
   マスタ（benefits）に反映される。裏側は既存の
   POST /api/v1/holdings/{id}/align（align_holding と
   apply_benefit_status_always）が正。
3. 実行後は結果が利用者に伝わる（成功・失敗は既存画面の
   パターンに合わせ、失敗時は理由が表示される）。
4. 往復シナリオ: 訂正／実績に合わせた後に元の値へ戻すと、
   保有の状態が元の値と一致する。

進め方（申し送り）:
- 画面固有の HTTP 経路（フォーム送信先）は実装担当の設計に
  委ねられるため、本ファイルの中心は「既存 API 経由の実行 →
  詳細画面の表示・導出結果への反映」という振る舞いの層に置く。
  画面の実行経路が決まれば、その経路に対するテストへ差し替える。
- 画面側の配線（ボタンが有効か、操作フォームの送信が既存 API
  または画面固有経路へつながっているか、成功・失敗が伝わるか）
  は末尾の「画面の配線」節で押さえる。現行（PR #347）はボタンが
  無効化され、送信は preventDefault で抑止されるだけなので、
  この節のテストは「配線が無い」という理由で失敗する（赤）が
  期待動作である。API 層のテストは既存 API が正であるため、
  原則として現行でも合格する（裏側の契約の固定）。

実時刻・実ネットワークには依存しない（align の基点日は当日
JST だが、本ファイルでは日付そのものは検証しない）。
"""
import html as html_lib
import re
from datetime import date

import pytest
from bs4 import BeautifulSoup

from conftest import seed_settings

CODE = "6666"
BROKER_A = "テスト証券"
BROKER_B = "他証券"
BASE_DATE = date(2026, 1, 10)
PRICE = 1100


# ---------------------------------------------------------------- helpers

def _text(raw_html):
    stripped = re.sub(r"<[^>]+>", " ", raw_html)
    return re.sub(r"\s+", " ", html_lib.unescape(stripped)).strip()


def _section(raw_html, title):
    matches = list(re.finditer(r"<h2[^>]*>(.*?)</h2>", raw_html, re.S))
    for i, m in enumerate(matches):
        if title in _text(m.group(1)):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(raw_html)
            return raw_html[m.start():end]
    raise AssertionError(f"節「{title}」の見出し（h2）がありません")


def _tables(section_html):
    tables = []
    for table_html in re.findall(r"<table[^>]*>(.*?)</table>",
                                  section_html, re.S):
        headers = [_text(c) for c in re.findall(
            r"<th[^>]*>(.*?)</th>", table_html, re.S)]
        rows = []
        for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", table_html, re.S):
            cells = [_text(c) for c in re.findall(
                r"<td[^>]*>(.*?)</td>", row_html, re.S)]
            if cells:
                rows.append(cells)
        tables.append((headers, rows))
    return tables


def _seed_settings_once(db):
    if db.execute("SELECT 1 FROM settings LIMIT 1").fetchone() is None:
        seed_settings(db)


def _get_detail(client, db, code=CODE):
    _seed_settings_once(db)
    r = client.get(f"/stocks/{code}")
    assert r.status_code == 200, r.status_code
    return r.text


def _holding_rows_on_detail(client, db, code=CODE):
    """詳細画面「保有の状態」の表のデータ行（キーごと）。"""
    page = _get_detail(client, db, code)
    _headers, rows = _tables(_section(page, "保有の状態"))[0]
    return rows


def _row_for_key(rows, account_type="特定", broker=BROKER_A):
    for row in rows:
        if row[0] == account_type and row[1] == broker:
            return row
    raise AssertionError(f"キーの行がありません: {account_type}/{broker}: {rows}")


def _holding(db, code=CODE, account_type="特定", broker=BROKER_A):
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (code, account_type, broker),
    ).fetchone()


def _events(db, code=CODE):
    return db.execute(
        "SELECT * FROM holding_events WHERE code = %s ORDER BY id",
        (code,),
    ).fetchall()


def _benefit_status(db, code=CODE):
    row = db.execute(
        "SELECT benefit_status FROM benefits WHERE code = %s", (code,)
    ).fetchone()
    return row["benefit_status"] if row else None


# ---------------------------------------------------------------- seeds

def _seed_broker(db, name):
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s) ON CONFLICT(name) DO NOTHING",
        (name,),
    )


def _seed_baseline_key(db, code=CODE, account_type="特定", broker=BROKER_A,
                       shares=100, avg_price=800, on=BASE_DATE):
    """基点イベントと一致する保有行を持つキーを置く。

    戻り値は (基点イベント id, 保有 id)。
    現在値 1,100 固定: 100株@800 なら評価額 110,000／損益 +30,000。
    """
    _seed_broker(db, broker)
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT(code) DO NOTHING",
        (code, "操作テスト銘柄"),
    )
    if db.execute(
        "SELECT 1 FROM price_points WHERE code = %s", (code,)
    ).fetchone() is None:
        db.execute(
            "INSERT INTO price_points(code, captured_at, price)"
            " VALUES (%s, '2026-12-01T15:00:00+09:00', %s)",
            (code, PRICE),
        )
    baseline = db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, abs_shares, abs_avg_price)"
        " VALUES (%s, %s, %s, 'baseline', 'manual', %s, %s, %s)"
        " RETURNING id",
        (code, account_type, broker, on, shares, avg_price),
    ).fetchone()
    holding = db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (code, account_type, broker, avg_price, shares),
    ).fetchone()
    db.commit()
    return baseline["id"], holding["id"]


def _seed_master(db, code=CODE, benefit_status="あり", benefit_value=5000):
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto) VALUES (%s, 40, 50)"
        " ON CONFLICT(code) DO NOTHING",
        (code,),
    )
    db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value,"
        " benefit_desc) VALUES (%s, %s, %s, 'クオカード500円分')"
        " ON CONFLICT(code) DO NOTHING",
        (code, benefit_status, benefit_value),
    )
    db.commit()


def _seed_held_stock(db):
    baseline_id, holding_id = _seed_baseline_key(db)
    _seed_master(db)
    return baseline_id, holding_id


# ---------------------------------------------------------------- API 呼び出し

def _preview_correction(client, event_id, **over):
    payload = {"event_date": BASE_DATE.isoformat(),
               "abs_shares": 150, "abs_avg_price": 900}
    payload.update(over)
    return client.post(
        f"/api/v1/holding-events/{event_id}/correction-preview",
        json=payload)


def _apply_correction(client, event_id, **over):
    payload = {"event_date": BASE_DATE.isoformat(),
               "abs_shares": 150, "abs_avg_price": 900}
    payload.update(over)
    return client.post(
        f"/api/v1/holding-events/{event_id}/corrections", json=payload)


def _align(client, holding_id, **over):
    payload = {"shares": 160, "avg_price": 850}
    payload.update(over)
    return client.post(f"/api/v1/holdings/{holding_id}/align", json=payload)


# ------------------------------------------------------------ 保有状態の訂正

def test_correction_preview_reports_before_after_and_changes_nothing(
        client, db):
    baseline_id, _ = _seed_held_stock(db)
    before = _holding_rows_on_detail(client, db)

    r = _preview_correction(client, baseline_id)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_before"] == 100
    assert body["avg_before"] == pytest.approx(800)
    assert body["shares_after"] == 150
    assert body["avg_after"] == pytest.approx(900)

    # プレビューは記録も導出も変えない。
    assert [e for e in _events(db)
            if e["kind"] == "baseline_correction"] == []
    assert _holding(db)["shares"] == 100
    assert _holding_rows_on_detail(client, db) == before


def test_correction_apply_updates_detail_holdings_and_history(client, db):
    baseline_id, _ = _seed_held_stock(db)

    r = _apply_correction(client, baseline_id)
    assert r.status_code == 204, r.text

    # 訂正が履歴（イベント列）に残り、元の基点は書き換わらない。
    corrections = [e for e in _events(db)
                   if e["kind"] == "baseline_correction"]
    assert len(corrections) == 1
    corr = corrections[0]
    assert corr["corrects_event_id"] == baseline_id
    assert corr["event_date"] == BASE_DATE
    assert corr["abs_shares"] == 150
    assert float(corr["abs_avg_price"]) == pytest.approx(900)
    original = next(e for e in _events(db) if e["id"] == baseline_id)
    assert original["abs_shares"] == 100
    assert float(original["abs_avg_price"]) == pytest.approx(800)

    # 導出の結果として詳細画面の「保有の状態」が変わる。
    row = _row_for_key(_holding_rows_on_detail(client, db))
    assert row[2] == "150"          # 保有株数
    assert row[3] == "900"          # 平均取得単価
    assert row[4] == "165,000"      # 評価額 1,100 × 150
    assert row[5] == "+30,000"      # 損益 (1,100-900) × 150
    assert row[6] == "22.22%"       # 損益率

    # 詳細画面の履歴（イベント列）にも訂正後の状態が現れる。
    page = _get_detail(client, db)
    events_text = _text(_section(page, "履歴"))
    assert "150株" in events_text
    assert "900" in events_text


def test_correction_apply_updates_holdings_list(client, db):
    baseline_id, _ = _seed_held_stock(db)
    r = _apply_correction(client, baseline_id)
    assert r.status_code == 204, r.text

    _seed_settings_once(db)
    r = client.get("/")
    assert r.status_code == 200, r.status_code
    text = _text(r.text)
    assert CODE in text
    assert "150" in text  # 保有銘柄一覧の株数も導出結果に変わる


def test_correction_with_changed_event_date_records_that_date(client, db):
    baseline_id, _ = _seed_held_stock(db)
    new_date = date(2026, 1, 5)
    r = _apply_correction(client, baseline_id,
                          event_date=new_date.isoformat())
    assert r.status_code == 204, r.text
    corrections = [e for e in _events(db)
                   if e["kind"] == "baseline_correction"]
    assert len(corrections) == 1
    assert corrections[0]["event_date"] == new_date
    row = _row_for_key(_holding_rows_on_detail(client, db))
    assert row[2] == "150"
    assert row[3] == "900"


def test_correction_is_scoped_to_target_key(client, db):
    baseline_a, _ = _seed_baseline_key(db, broker=BROKER_A)
    _seed_baseline_key(db, account_type="NISA", broker=BROKER_B,
                       shares=50, avg_price=1200)
    _seed_master(db)

    r = _apply_correction(client, baseline_a)
    assert r.status_code == 204, r.text

    rows = _holding_rows_on_detail(client, db)
    target = _row_for_key(rows, "特定", BROKER_A)
    assert target[2] == "150"
    assert target[3] == "900"
    other = _row_for_key(rows, "NISA", BROKER_B)
    assert other[2] == "50"         # 対象外のキーは変わらない
    assert other[3] == "1,200"
    assert _holding(db, account_type="NISA", broker=BROKER_B)["shares"] == 50


def test_correction_failure_returns_reason_and_changes_nothing(client, db):
    baseline_id, _ = _seed_held_stock(db)
    before = _holding_rows_on_detail(client, db)

    r = _apply_correction(client, baseline_id, abs_shares=-1)
    assert r.status_code == 422, r.text
    # 失敗時は理由（detail）が返る＝画面で理由を表示できる。
    assert r.json().get("detail")

    r = _apply_correction(client, 999999)
    assert r.status_code == 404, r.text
    assert r.json().get("detail")

    assert [e for e in _events(db)
            if e["kind"] == "baseline_correction"] == []
    assert _holding(db)["shares"] == 100
    assert _holding_rows_on_detail(client, db) == before


def test_correction_roundtrip_restores_original_state(client, db):
    """往復: 訂正した後に元の値へ訂正し直すと元の状態と一致する。"""
    baseline_id, _ = _seed_held_stock(db)
    original = _holding_rows_on_detail(client, db)

    r = _apply_correction(client, baseline_id)
    assert r.status_code == 204, r.text
    assert _row_for_key(_holding_rows_on_detail(client, db))[2] == "150"

    # 同じ基点への再訂正（最新の訂正が効く）で元の値へ戻す。
    r = _apply_correction(client, baseline_id,
                          abs_shares=100, abs_avg_price=800)
    assert r.status_code == 204, r.text
    assert len([e for e in _events(db)
                if e["kind"] == "baseline_correction"]) == 2
    assert _holding_rows_on_detail(client, db) == original
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == pytest.approx(800)


# ------------------------------------------------------------ 実績に合わせる

def test_align_updates_detail_holdings_and_list(client, db):
    _, holding_id = _seed_held_stock(db)

    r = _align(client, holding_id)
    assert r.status_code == 204, r.text

    # 今日の基点として記録され、導出で保有が更新される。
    baselines = [e for e in _events(db) if e["kind"] == "baseline"
                 and e["abs_shares"] == 160]
    assert len(baselines) == 1
    assert float(baselines[0]["abs_avg_price"]) == pytest.approx(850)

    row = _row_for_key(_holding_rows_on_detail(client, db))
    assert row[2] == "160"
    assert row[3] == "850"
    assert row[4] == "176,000"      # 評価額 1,100 × 160
    assert row[5] == "+40,000"      # 損益 (1,100-850) × 160

    _seed_settings_once(db)
    r = client.get("/")
    assert r.status_code == 200, r.status_code
    assert "160" in _text(r.text)


def test_align_benefit_nashi_reflected_in_master_and_detail(client, db):
    _, holding_id = _seed_held_stock(db)  # 優待は「あり」から始める
    assert _benefit_status(db) == "あり"

    r = _align(client, holding_id, benefit_status="なし")
    assert r.status_code == 204, r.text
    assert _benefit_status(db) == "なし"
    # 他の優待項目（体感額）は壊さない。
    row = db.execute(
        "SELECT benefit_value FROM benefits WHERE code = %s", (CODE,)
    ).fetchone()
    assert float(row["benefit_value"]) == pytest.approx(5000)

    page = _get_detail(client, db)
    facts = _text(_section(page, "配当・優待の事実"))
    assert "なし" in facts


def test_align_benefit_ari_creates_master_row_when_missing(client, db):
    baseline_id, holding_id = _seed_baseline_key(db)
    # benefits 行が無い状態から「あり」を選ぶと行が作られる。
    assert _benefit_status(db) is None
    _ = baseline_id

    r = _align(client, holding_id, benefit_status="あり")
    assert r.status_code == 204, r.text
    assert _benefit_status(db) == "あり"

    page = _get_detail(client, db)
    facts = _text(_section(page, "配当・優待の事実"))
    assert "あり" in facts


def test_align_without_benefit_status_leaves_master_untouched(client, db):
    _, holding_id = _seed_held_stock(db)
    r = _align(client, holding_id)  # benefit_status を送らない
    assert r.status_code == 204, r.text
    assert _benefit_status(db) == "あり"


def test_align_is_scoped_to_target_key(client, db):
    _, holding_a = _seed_baseline_key(db, broker=BROKER_A)
    _seed_baseline_key(db, account_type="NISA", broker=BROKER_B,
                       shares=50, avg_price=1200)
    _seed_master(db)

    r = _align(client, holding_a)
    assert r.status_code == 204, r.text

    rows = _holding_rows_on_detail(client, db)
    assert _row_for_key(rows, "特定", BROKER_A)[2] == "160"
    other = _row_for_key(rows, "NISA", BROKER_B)
    assert other[2] == "50"
    assert other[3] == "1,200"


def test_align_failure_returns_reason_and_changes_nothing(client, db):
    _, holding_id = _seed_held_stock(db)
    before = _holding_rows_on_detail(client, db)
    events_before = len(_events(db))

    for call, expected in (
        (lambda: _align(client, holding_id, shares=-1), 422),
        (lambda: _align(client, holding_id, shares=10, avg_price=None), 422),
        (lambda: _align(client, holding_id, benefit_status="不明"), 422),
        (lambda: _align(client, 999999), 404),
    ):
        r = call()
        assert r.status_code == expected, r.text
        assert r.json().get("detail")  # 失敗の理由が返る

    assert len(_events(db)) == events_before
    assert _benefit_status(db) == "あり"
    assert _holding_rows_on_detail(client, db) == before


def test_align_roundtrip_restores_original_state(client, db):
    """往復: 合わせた後に元の値へ合わせ直すと元の状態と一致する。"""
    _, holding_id = _seed_held_stock(db)
    original = _holding_rows_on_detail(client, db)

    r = _align(client, holding_id, benefit_status="なし")
    assert r.status_code == 204, r.text
    assert _row_for_key(_holding_rows_on_detail(client, db))[2] == "160"
    assert _benefit_status(db) == "なし"

    holding = _holding(db)
    r = _align(client, holding["id"], shares=100, avg_price=800,
               benefit_status="あり")
    assert r.status_code == 204, r.text
    assert _holding_rows_on_detail(client, db) == original
    assert _benefit_status(db) == "あり"


def test_correction_then_align_back_restores_original_state(client, db):
    """往復（混在）: 訂正で変えた保有を実績に合わせ直して元へ戻す。"""
    baseline_id, _ = _seed_held_stock(db)
    original = _holding_rows_on_detail(client, db)

    r = _apply_correction(client, baseline_id)
    assert r.status_code == 204, r.text
    assert _row_for_key(_holding_rows_on_detail(client, db))[2] == "150"

    holding = _holding(db)
    r = _align(client, holding["id"], shares=100, avg_price=800)
    assert r.status_code == 204, r.text
    assert _holding_rows_on_detail(client, db) == original


# ------------------------------------------------------------ 画面の配線
# ここから先は画面固有の実行経路に依存する節。現行（PR #347）は
# ボタン無効化＋送信抑止のみのため失敗する（赤）が期待動作。
# 実装が画面固有経路を選んだ場合は、参照先の文字列をその経路に
# 読み替えること（報告参照）。

def _op_section(client, db):
    page = _get_detail(client, db)
    return page, _section(page, "操作")


def _detail_script(page):
    """銘柄詳細画面自身の <script> ブロック（stock-op-form を含むもの）。

    base.html 側の共通スクリプト（fetch や showToast の定義を含む）
    を拾うと配線の有無を誤判定するため、対象ブロックだけに絞る。
    抽出は正規表現によるタグ抽出ではなく BeautifulSoup でページを
    パースして script 要素を列挙する方式にする（CodeQL の
    "Bad HTML filtering regexp" 対応で方針変更。経緯は結果ファイル参照）。
    """
    soup = BeautifulSoup(page, "html.parser")
    for script in soup.find_all("script"):
        block = script.get_text()
        if "stock-op-form" in block:
            return block
    raise AssertionError("stock-op-form を含むスクリプトがありません")


def _script_after_op_forms(page):
    """操作フォームの submit ハンドラ以降のスクリプト断片。"""
    script = _detail_script(page)
    idx = script.index("stock-op-form")
    return script[idx:]


def test_op_buttons_are_enabled(client, db):
    """「訂正する」「合わせる」ボタンが有効で押せること。

    既存の回帰テスト test_stock_detail.py の
    test_op_buttons_are_disabled_and_form_submit_prevented は
    本テストと逆の期待であり、実装時に更新が必要（報告参照）。
    """
    _seed_held_stock(db)
    _page, section = _op_section(client, db)
    buttons = re.findall(
        r"<button([^>]*)>(訂正する|合わせる)</button>", section)
    assert sorted(label for _attrs, label in buttons) == ["合わせる", "訂正する"]
    for attrs, label in buttons:
        assert "disabled" not in attrs, f"「{label}」ボタンが無効化されている"


def test_op_forms_carry_target_identity(client, db):
    """各行のフォームが対象キー／対象（保有・基点）を特定できること。

    実行時に「どのキーの・どの基点／保有に対する操作か」を画面が
    送るためには、行に data 属性や hidden 入力等の識別情報が要る。
    """
    _seed_held_stock(db)
    _page, section = _op_section(client, db)
    assert re.search(
        r"data-[a-z-]*(holding|event|baseline|account|broker)|"
        r"name=\"(holding_id|event_id|baseline_event_id|account_type|broker)\"",
        section), "操作の行に対象を特定する情報（data属性／hidden入力）が無い"


def test_correction_form_is_wired_to_execution(client, db):
    """訂正フォームの送信が訂正の実行につながっていること。

    送信抑止（preventDefault）だけではなく、訂正 API
    （holding-events の corrections／correction-preview）または
    それに相当する画面固有経路への fetch がスクリプトにあること。
    """
    _seed_held_stock(db)
    page, _section_html = _op_section(client, db)
    handler = _script_after_op_forms(page)
    assert "preventDefault" in handler  # 画面遷移しない送信であること
    assert "fetch" in handler or "saveByApi" in handler, (
        "操作フォームの送信が実行リクエストにつながっていない")
    script = _detail_script(page)
    assert "correction" in script, (
        "訂正の実行経路（corrections 等）への参照がスクリプトに無い")


def test_align_form_is_wired_to_execution(client, db):
    """実績に合わせるフォームの送信が align の実行につながること。"""
    _seed_held_stock(db)
    page, _section_html = _op_section(client, db)
    handler = _script_after_op_forms(page)
    assert "fetch" in handler or "saveByApi" in handler, (
        "操作フォームの送信が実行リクエストにつながっていない")
    script = _detail_script(page)
    assert "align" in script, (
        "実績に合わせる実行経路（align 等）への参照がスクリプトに無い")


def test_op_execution_reports_success_and_failure_reason(client, db):
    """実行結果が利用者に伝わる配線があること。

    成功時は既存パターン（トースト／結果表示等）で伝わり、
    失敗時はサーバの理由（detail）またはエラー表示領域へ
    理由が出ること。現行は送信抑止のみで結果表示が無い。
    """
    _seed_held_stock(db)
    page, _section_html = _op_section(client, db)
    handler = _script_after_op_forms(page)
    assert ("showToast" in handler or "結果" in handler
            or "dialog" in handler.lower()), (
        "操作の成功を伝える配線（トースト／結果表示）が無い")
    assert ("detail" in handler or "error" in handler.lower()
            or "save-error" in handler), (
        "操作の失敗理由を表示する配線が無い")


def test_correction_success_is_reported_by_result_dialog(client, db):
    """訂正の適用成功は結果ダイアログ（showDialog）で伝えること。

    DESIGN.md「結果表示」の型では、影響プレビューを伴う訂正は
    結果ダイアログで伝える。本画面の訂正は correction-preview の
    プレビューを伴うためこの対象であり、トーストではいけない。
    実績に合わせるはプレビューを伴わないためトーストのまま。
    """
    _seed_held_stock(db)
    page, _section_html = _op_section(client, db)
    script = _detail_script(page)
    assert "showDialog" in script, (
        "訂正の結果を伝える結果ダイアログ（showDialog）の配線が無い")
    assert "reloadAfterToast('保有状態を訂正しました')" not in script, (
        "訂正の成功がトーストで伝えられている")
    assert "reloadAfterToast('実績に合わせました')" in script, (
        "実績に合わせるの成功通知（トースト）が変わっている")


def test_op_submits_use_with_busy(client, db):
    """訂正・実績に合わせるの送信が処理中表示 withBusy を使うこと。

    DESIGN.md「処理中表示」の型では、新しい書き込み操作は共通の
    withBusy（処理中のボタン無効化／ラベル差し替え）に乗せる。
    適用POSTの飛行中に再送信できると baseline_correction が
    重複記録されうるため、両操作とも withBusy が要る。
    """
    _seed_held_stock(db)
    page, _section_html = _op_section(client, db)
    script = _detail_script(page)
    assert script.count("withBusy") >= 2, (
        "訂正と実績に合わせるの両方が withBusy を使う配線になっていない")
