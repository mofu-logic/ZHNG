"""Issue #114 PR2「優待ステータスの画面側」: 優待ステータス
（benefits.benefit_status、値: 未設定／なし／あり／廃止）の
各入口での設定・表示の仕様テスト。

仕様の正典は Issue #114 の 2026-12-04 仕様確定コメント第3・4項
（タスクで渡された PR2 の仕様 1〜8 も同内容）。

振る舞いの要点:
1. マスタ編集 API（PUT /api/v1/dividend-benefits/{code}）で
   benefit_status を更新できる。GET 系（一覧・単体）の応答にも
   benefit_status が含まれる。benefits 行が無い銘柄では、
   ステータス指定で benefits 行が作られる。
2. 遷移の制約: 受け付ける値は現在の状態で変わる。
   - 今「あり」: 「あり／廃止」のみ
   - 今「なし」「未設定」: 「あり／なし／未設定」のみ
   - 今「廃止」: 「あり／廃止」のみ
   それ以外（4値以外の文字列を含む）は 422 で拒否され、
   保存値は変わらない。
3. マスタ画面に、行が無い銘柄を銘柄コードで追加できる入口が
   ある（銘柄名は既存の名称解決の流儀で引く。存在しないコードは
   既存フローと同じ扱い）。追加時にステータスも指定できる。
4. 購入追加（POST /api/v1/buys）: #252 で整理され、送信された
   benefit_status は遷移制約の検証なしに常時 benefits へ
   反映される（行が無ければ作られる。同じ値を送っても反映
   される）。送られない場合は従来どおり何もしない。
5. 実績に合わせる（POST /api/v1/holdings/{id}/align）: 同様に、
   送信された値は遷移制約の検証なしに常時反映される。
6. 優待メモ: 一覧の応答・画面に benefit_status が含まれ、
   「廃止」の行はタグとグレー寄りの表示で判別できる。
   期限アラートの対象に「廃止」が含まれることは PR1 で実装
   済みのため回帰確認のみ。
7. 購入候補画面: 各候補の優待ステータスが benefits から引かれて
   表示される（変更はできない）。
8. 画面の描画（サーバ生成 HTML）: マスタ画面にステータスと
   「廃止」タグが出る。購入追加ダイアログと実績に合わせる
   ダイアログにステータスの選択欄がある。

仕様に無い点は発明せず、次の点はテスト側の契約として明記して
実装担当へ申し送る（実装はこの契約に合わせること）:
- リクエスト／レスポンスの項目名はすべて benefit_status とする
  （マスタ API・優待メモ API・購入候補 API・購入追加・実績に
  合わせる、の全経路で統一。DB 列名と同名で、既存の項目命名
  （benefit_value 等）とも揃う）。
- 遷移違反と 4 値以外の値の拒否は 422 とする（仕様は「422 等」。
  既存のバリデーション拒否が 422 で統一されていることに倣う）。
- benefits 行が無い銘柄の「現在の状態」は「未設定」として扱う。
  したがって行が無い銘柄への「廃止」指定は遷移違反で 422、
  「未設定」指定は「変えていない」ので行を作らない。
- マスタへの銘柄追加の API は新規に
  POST /api/v1/dividend-benefits とする（購入候補の
  POST /api/v1/candidates と同じ形: 銘柄コードで登録し、名称は
  既存の名称解決（Yahoo 取得）で引く。成功は 201、応答に
  benefit_status を含む。取得できないコードはエラーで、
  マスタ行も benefits 行も作らない）。
- 「グレー寄りの表示」の判定は、行の HTML 断片にグレー寄りを
  示すクラス／文言（gray／grey／muted／グレー 等）が含まれる
  ことで確認する（具体的なクラス名は実装側の選択に委ねる）。

時刻・ネットワーク: 実ネットワークは使わない（名称解決が要る
テストは test_fetch.make_fake_client のフェイクを使う）。
"""
import asyncio

import pytest
from conftest import seed_stock_holding
from test_candidates import CANDIDATE_PAGE
from test_fetch import make_fake_client

from app import main

STATUSES = ("未設定", "なし", "あり", "廃止")

# 現在の状態ごとに受け付ける値（仕様 2）。
ALLOWED = {
    "あり": {"あり", "廃止"},
    "なし": {"あり", "なし", "未設定"},
    "未設定": {"あり", "なし", "未設定"},
    "廃止": {"あり", "廃止"},
}

GRAY_MARKERS = ("gray", "grey", "muted", "グレー", "haishi", "abolished")


# ------------------------------------------------------------ seed 補助


def _seed_master(db, code="9999", name="テスト銘柄", status=None,
                 benefit_value=5000):
    """stocks + dividend_benefits を置く。status があれば benefits
    行も置く（None なら benefits 行なし）。"""
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT(code) DO NOTHING",
        (code, name),
    )
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto) VALUES (%s, 40, 40)"
        " ON CONFLICT(code) DO NOTHING",
        (code,),
    )
    if status is not None:
        db.execute(
            "INSERT INTO benefits(code, benefit_status, benefit_value)"
            " VALUES (%s, %s, %s)",
            (code, status, benefit_value),
        )
    db.commit()


def _status(db, code):
    row = db.execute(
        "SELECT benefit_status FROM benefits WHERE code = %s", (code,)
    ).fetchone()
    return None if row is None else row["benefit_status"]


def _benefit_value(db, code):
    row = db.execute(
        "SELECT benefit_value FROM benefits WHERE code = %s", (code,)
    ).fetchone()
    return None if row is None else row["benefit_value"]


def _row_chunk(page, code):
    """HTML の表の行（<tr>…</tr>）のうち code を含む断片を返す。"""
    for chunk in page.split("<tr>"):
        if code in chunk:
            return chunk
    raise AssertionError(f"銘柄 {code} の行が画面にありません")


def _has_gray_marker(chunk):
    lowered = chunk.lower()
    return any(marker in lowered or marker in chunk
               for marker in GRAY_MARKERS)


# ------------------------------------------------------------ 1. マスタ API の取得


def test_master_list_includes_benefit_status(client, db):
    _seed_master(db, code="1001", status="あり")
    _seed_master(db, code="1002", status="廃止")
    r = client.get("/api/v1/dividend-benefits")
    assert r.status_code == 200
    by_code = {row["code"]: row for row in r.json()}
    assert by_code["1001"]["benefit_status"] == "あり"
    assert by_code["1002"]["benefit_status"] == "廃止"


def test_master_get_includes_benefit_status(client, db):
    _seed_master(db, code="1001", status="なし")
    r = client.get("/api/v1/dividend-benefits/1001")
    assert r.status_code == 200
    assert r.json()["benefit_status"] == "なし"


def test_master_get_without_benefits_row_reports_unset(client, db):
    # benefits 行が無い銘柄でも benefit_status の項目自体は応答に
    # 含まれ、値は「未設定」（または未設定を表す null）である。
    _seed_master(db, code="1001", status=None)
    r = client.get("/api/v1/dividend-benefits/1001")
    assert r.status_code == 200
    body = r.json()
    assert "benefit_status" in body
    assert body["benefit_status"] in (None, "未設定")


def test_master_openapi_exposes_benefit_status(client):
    doc = client.get("/openapi.json").json()
    schemas = doc["components"]["schemas"]
    assert "benefit_status" in schemas["BenefitIn"]["properties"]
    assert "benefit_status" in schemas["BenefitOut"]["properties"]


# ------------------------------------------------------------ 1・2. マスタ API の更新と遷移制約


def test_master_update_benefit_status_roundtrip(client, db):
    _seed_master(db, code="1001", status="あり")
    r = client.put(
        "/api/v1/dividend-benefits/1001", json={"benefit_status": "廃止"}
    )
    assert r.status_code == 200
    assert r.json()["benefit_status"] == "廃止"
    assert _status(db, "1001") == "廃止"
    # ステータスだけの更新で他の優待項目は変わらない。
    assert _benefit_value(db, "1001") == 5000


def test_master_update_creates_benefits_row_when_missing(client, db):
    _seed_master(db, code="1001", status=None)
    assert _status(db, "1001") is None
    r = client.put(
        "/api/v1/dividend-benefits/1001", json={"benefit_status": "あり"}
    )
    assert r.status_code == 200
    assert r.json()["benefit_status"] == "あり"
    assert _status(db, "1001") == "あり"


@pytest.mark.parametrize(
    "current,to",
    [(cur, to) for cur in STATUSES for to in sorted(ALLOWED[cur])],
)
def test_master_update_allowed_transitions(client, db, current, to):
    _seed_master(db, code="1001", status=current)
    r = client.put(
        "/api/v1/dividend-benefits/1001", json={"benefit_status": to}
    )
    assert r.status_code == 200, (current, to, r.text)
    assert _status(db, "1001") == to


@pytest.mark.parametrize(
    "current,to",
    [(cur, to) for cur in STATUSES for to in STATUSES
     if to not in ALLOWED[cur]],
)
def test_master_update_rejected_transitions(client, db, current, to):
    _seed_master(db, code="1001", status=current)
    r = client.put(
        "/api/v1/dividend-benefits/1001", json={"benefit_status": to}
    )
    assert r.status_code == 422, (current, to, r.text)
    assert _status(db, "1001") == current


@pytest.mark.parametrize("current", STATUSES)
def test_master_update_rejects_unknown_status_value(client, db, current):
    _seed_master(db, code="1001", status=current)
    r = client.put(
        "/api/v1/dividend-benefits/1001",
        json={"benefit_status": "不明な状態"},
    )
    assert r.status_code == 422
    assert _status(db, "1001") == current


def test_master_update_no_row_rejects_haishi(client, db):
    # benefits 行が無い = 現在は「未設定」扱いなので、「廃止」への
    # 遷移は受け付けず、行も作られない（テスト側の契約）。
    _seed_master(db, code="1001", status=None)
    r = client.put(
        "/api/v1/dividend-benefits/1001", json={"benefit_status": "廃止"}
    )
    assert r.status_code == 422
    assert _status(db, "1001") is None


def test_master_update_unknown_code_is_404(client, db):
    r = client.put(
        "/api/v1/dividend-benefits/9998", json={"benefit_status": "あり"}
    )
    assert r.status_code == 404
    assert _status(db, "9998") is None


# ------------------------------------------------------------ 3. マスタ画面からの銘柄追加


@pytest.fixture()
def no_sleep(monkeypatch):
    async def _no_sleep(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    main._fetch_lock = asyncio.Lock()


def _named_fake_client():
    base = make_fake_client()

    class NamedClient(base):
        async def get(self, url):
            r = await super().get(url)
            if "/7777." in url and r.status_code == 200:
                return type(r)(200, CANDIDATE_PAGE)
            return r

    return NamedClient


def test_master_page_has_add_entry(client, db):
    page = client.get("/master").text
    # 行が無い銘柄を銘柄コードで追加できる入口と、追加時の
    # ステータス指定欄が画面（サーバ生成 HTML）にある。
    assert "追加" in page
    assert "benefit_status" in page


def test_master_add_creates_master_and_benefits_rows(
    client, db, monkeypatch, no_sleep
):
    monkeypatch.setattr(main.httpx, "AsyncClient", _named_fake_client())
    r = client.post(
        "/api/v1/dividend-benefits",
        json={"code": "7777", "benefit_status": "あり"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["code"] == "7777"
    # 銘柄名は既存の名称解決の流儀（Yahoo 取得）で引かれる。
    assert body["name"] == "テスト候補(株)"
    assert body["benefit_status"] == "あり"
    assert db.execute(
        "SELECT count(*) c FROM dividend_benefits WHERE code='7777'"
    ).fetchone()["c"] == 1
    assert _status(db, "7777") == "あり"
    # 一覧にもステータス付きで現れる。
    listed = client.get("/api/v1/dividend-benefits").json()
    assert {row["code"]: row["benefit_status"] for row in listed} == {
        "7777": "あり"
    }


def test_master_add_unknown_code_creates_nothing(
    client, db, monkeypatch, no_sleep
):
    # 存在しないコードは既存フローと同じ扱い: エラーになり、
    # マスタ行も benefits 行も作られない。
    monkeypatch.setattr(
        main.httpx, "AsyncClient", make_fake_client(fail_codes=("7778",))
    )
    r = client.post(
        "/api/v1/dividend-benefits",
        json={"code": "7778", "benefit_status": "あり"},
    )
    assert r.status_code >= 400
    assert db.execute(
        "SELECT count(*) c FROM dividend_benefits WHERE code='7778'"
    ).fetchone()["c"] == 0
    assert _status(db, "7778") is None


# ------------------------------------------------------------ 4. 購入追加での反映


def _buy(client, code="9999", **extra):
    payload = {"code": code, "name": "テスト銘柄"}
    payload.update(extra)
    return client.post("/api/v1/buys", json=payload)


def test_buy_with_changed_status_updates_benefits(client, db):
    _seed_master(db, code="9999", status="あり")
    r = _buy(client, benefit_status="廃止")
    assert r.status_code == 201, r.text
    assert _status(db, "9999") == "廃止"


def test_buy_with_changed_status_creates_benefits_row(client, db):
    # 銘柄マスタにはあるが benefits 行が無い銘柄: 変えた場合だけ
    # 行が作られる。
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('9999', 'テスト銘柄', '東証')"
    )
    db.commit()
    r = _buy(client, benefit_status="あり")
    assert r.status_code == 201, r.text
    assert _status(db, "9999") == "あり"


def test_buy_with_same_status_leaves_benefits_untouched(client, db):
    _seed_master(db, code="9999", status="あり")
    r = _buy(client, benefit_status="あり")
    assert r.status_code == 201, r.text
    assert _status(db, "9999") == "あり"
    assert _benefit_value(db, "9999") == 5000


def test_buy_with_unset_status_is_reflected_and_creates_row(client, db):
    # #252: 「変えた場合だけ」という条件は外れた。現在（未設定）と
    # 同じ値を送っても、送信された値は常時 benefits へ反映され、
    # 行が無ければ作られる。
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('9999', 'テスト銘柄', '東証')"
    )
    db.commit()
    r = _buy(client, benefit_status="未設定")
    assert r.status_code == 201, r.text
    assert _status(db, "9999") == "未設定"


def test_buy_without_status_creates_no_benefits_row(client, db):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('9999', 'テスト銘柄', '東証')"
    )
    db.commit()
    r = _buy(client)
    assert r.status_code == 201, r.text
    assert _status(db, "9999") is None


# ------------------------------------------------------------ 5. 実績に合わせるでの反映


def _holding_id(db, code="9999"):
    return db.execute(
        "SELECT id FROM holdings WHERE code = %s", (code,)
    ).fetchone()["id"]


def _align(client, holding_id, **extra):
    payload = {"shares": 100, "avg_price": 800}
    payload.update(extra)
    return client.post(
        f"/api/v1/holdings/{holding_id}/align", json=payload
    )


def test_align_with_changed_status_updates_benefits(client, db):
    seed_stock_holding(db, code="9999", benefit=5000)  # ステータス「あり」
    r = _align(client, _holding_id(db), benefit_status="廃止")
    assert r.status_code == 204, r.text
    assert _status(db, "9999") == "廃止"


def test_align_with_changed_status_creates_benefits_row(client, db):
    seed_stock_holding(db, code="9999", dividend=None, benefit=None)
    assert _status(db, "9999") is None
    r = _align(client, _holding_id(db), benefit_status="あり")
    assert r.status_code == 204, r.text
    assert _status(db, "9999") == "あり"


def test_align_with_unset_status_is_reflected_and_creates_row(client, db):
    # #252: 買いの追加と同じく、送信された値は常時反映される。
    seed_stock_holding(db, code="9999", dividend=None, benefit=None)
    r = _align(client, _holding_id(db), benefit_status="未設定")
    assert r.status_code == 204, r.text
    assert _status(db, "9999") == "未設定"


def test_align_without_status_leaves_benefits_untouched(client, db):
    seed_stock_holding(db, code="9999", benefit=5000)
    r = _align(client, _holding_id(db))
    assert r.status_code == 204, r.text
    assert _status(db, "9999") == "あり"


# ------------------------------------------------------------ 6. 優待メモ


def test_benefit_memos_list_includes_benefit_status(client, db):
    seed_stock_holding(db, code="1001", name="優待あり銘柄", benefit=5000)
    seed_stock_holding(db, code="1002", name="優待廃止銘柄", benefit=5000)
    db.execute(
        "UPDATE benefits SET benefit_status='廃止' WHERE code='1002'"
    )
    db.commit()
    r = client.get("/api/v1/benefit-memos")
    assert r.status_code == 200
    by_code = {row["code"]: row for row in r.json()}
    assert by_code["1001"]["benefit_status"] == "あり"
    assert by_code["1002"]["benefit_status"] == "廃止"


def test_benefit_memos_page_lists_haishi_row_without_benefit_column(
        client, db):
    # 是正（docs/screens/benefit-memos.md）で「優待」列が表から
    # 削除され、行に「廃止」タグやグレー表示は出なくなった。
    # 「廃止」の銘柄が表示対象として行に出ること自体は変わらない。
    seed_stock_holding(db, code="1001", name="優待あり銘柄", benefit=5000)
    seed_stock_holding(db, code="1002", name="銘柄1002", benefit=5000)
    db.execute(
        "UPDATE benefits SET benefit_status='廃止' WHERE code='1002'"
    )
    db.commit()
    page = client.get("/benefit-memos").text
    haishi_row = _row_chunk(page, "1002")
    assert "銘柄1002" in haishi_row
    assert "廃止" not in haishi_row
    assert "廃止" not in _row_chunk(page, "1001")


def test_haishi_stock_still_alerts_near_deadline(client, db):
    # 回帰確認（PR1 で実装済み）: 「廃止」も期限アラートの対象。
    from datetime import datetime, timedelta

    from app.config import JST

    seed_stock_holding(db, code="1001", name="優待廃止銘柄", benefit=5000)
    db.execute(
        "UPDATE benefits SET benefit_status='廃止' WHERE code='1001'"
    )
    db.commit()
    deadline = (
        datetime.now(JST).date() + timedelta(days=5)
    ).isoformat()
    r = client.put(
        "/api/v1/benefit-memos/1001", json={"deadline_1": deadline}
    )
    assert r.status_code == 200
    page = client.get("/benefit-memos").text
    alert_part = page.split('<table id="benefit-memos">')[0]
    assert "優待期限アラート" in alert_part
    assert "1001" in alert_part


# ------------------------------------------------------------ 7. 購入候補


def _seed_candidate(db, code="7777", status=None):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, '候補銘柄', '東証') ON CONFLICT(code) DO NOTHING",
        (code,),
    )
    db.execute("INSERT INTO candidates(code) VALUES (%s)", (code,))
    if status is not None:
        db.execute(
            "INSERT INTO benefits(code, benefit_status)"
            " VALUES (%s, %s)",
            (code, status),
        )
    db.commit()


def test_candidates_list_includes_benefit_status(client, db):
    _seed_candidate(db, code="7777", status="廃止")
    _seed_candidate(db, code="7778", status="あり")
    r = client.get("/api/v1/candidates")
    assert r.status_code == 200
    by_code = {row["code"]: row for row in r.json()}
    assert by_code["7777"]["benefit_status"] == "廃止"
    assert by_code["7778"]["benefit_status"] == "あり"


def test_candidates_page_shows_benefit_status(client, db):
    _seed_candidate(db, code="7777", status="廃止")
    page = client.get("/candidates").text
    assert "廃止" in _row_chunk(page, "7777")


# ------------------------------------------------------------ 8. 画面の描画


def test_master_page_shows_status_and_haishi_tag(client, db):
    _seed_master(db, code="1001", name="優待あり銘柄", status="あり")
    _seed_master(db, code="1002", name="優待廃止銘柄", status="廃止")
    page = client.get("/master").text
    assert "あり" in _row_chunk(page, "1001")
    haishi_row = _row_chunk(page, "1002")
    assert "廃止" in haishi_row
    assert _has_gray_marker(haishi_row)


def test_master_page_editor_has_status_field(client, db):
    _seed_master(db, code="1001", status="あり")
    page = client.get("/master").text
    # 編集ダイアログにステータスの選択欄がある（サーバ生成 HTML
    # に現れる範囲で確認する）。
    assert "benefit_status" in page


def test_history_page_buy_dialog_has_status_field(client, db):
    page = client.get("/orders-and-stock-events").text
    buy_dialog = page.split('id="buy-add-overlay"')[1].split(
        'id="sell-add-overlay"'
    )[0]
    assert "benefit_status" in buy_dialog


def test_dashboard_align_dialog_has_status_field(client, db):
    seed_stock_holding(db, code="9999", benefit=5000)
    page = client.get("/").text
    align_dialog = page.split('id="holding-align-overlay"')[1].split(
        "</form>"
    )[0]
    assert "benefit_status" in align_dialog


# ------------------------------------------------------------ 9. 遷移検証の入口網羅（#252 で整理）
# 遷移制約はマスタ編集・マスタ追加では従来どおり検証されるが、
# 購入追加・実績に合わせるでは #252 で適用しないことになった。
# 従来は違反として 422 で拒否していた遷移も、この2入口では
# 通り、対象データ（買い・保有）とステータスの両方が保存される。


def test_buy_unset_to_haishi_allowed_and_saved(client, db):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('9999', 'テスト銘柄', '東証')"
    )
    db.commit()
    r = _buy(client, benefit_status="廃止")
    assert r.status_code == 201, r.text
    assert _status(db, "9999") == "廃止"
    assert db.execute(
        "SELECT count(*) c FROM buy_lots WHERE code='9999'"
    ).fetchone()["c"] == 1


def test_buy_ari_to_nashi_allowed_and_saved(client, db):
    _seed_master(db, code="9999", status="あり")
    r = _buy(client, benefit_status="なし")
    assert r.status_code == 201, r.text
    assert _status(db, "9999") == "なし"
    # ステータスだけが変わり、他の優待項目は変わらない。
    assert _benefit_value(db, "9999") == 5000
    assert db.execute(
        "SELECT count(*) c FROM buy_lots WHERE code='9999'"
    ).fetchone()["c"] == 1


def test_align_nashi_to_haishi_allowed_and_saved(client, db):
    seed_stock_holding(db, code="9999", benefit=5000)
    db.execute(
        "UPDATE benefits SET benefit_status='なし' WHERE code='9999'"
    )
    db.commit()
    r = _align(
        client, _holding_id(db), shares=50, avg_price=900,
        benefit_status="廃止",
    )
    assert r.status_code == 204, r.text
    assert _status(db, "9999") == "廃止"
    assert _benefit_value(db, "9999") == 5000
    row = db.execute(
        "SELECT shares, avg_price FROM holdings WHERE code='9999'"
    ).fetchone()
    assert row["shares"] == 50
    assert float(row["avg_price"]) == 900


def test_master_add_existing_ari_to_nashi_rejected(
    client, db, monkeypatch, no_sleep
):
    _seed_master(db, code="7777", status="あり")
    monkeypatch.setattr(main.httpx, "AsyncClient", _named_fake_client())
    r = client.post(
        "/api/v1/dividend-benefits",
        json={"code": "7777", "benefit_status": "なし"},
    )
    assert r.status_code == 422, r.text
    assert _status(db, "7777") == "あり"
    assert _benefit_value(db, "7777") == 5000


def test_master_add_existing_ari_to_haishi_allowed(
    client, db, monkeypatch, no_sleep
):
    # 既存銘柄への追加でも、現在の状態から許可される遷移は通る
    # （固定値「未設定」起点の検証では「廃止」が誤って拒否される）。
    _seed_master(db, code="7777", status="あり")
    monkeypatch.setattr(main.httpx, "AsyncClient", _named_fake_client())
    r = client.post(
        "/api/v1/dividend-benefits",
        json={"code": "7777", "benefit_status": "廃止"},
    )
    assert r.status_code == 201, r.text
    assert _status(db, "7777") == "廃止"
