"""Issue #520「保有銘柄の追加に証券会社選択が無い」の仕様テスト。

契約（Issue #520、確認済み事実に基づく）:

1. 画面（保有銘柄一覧の「保有銘柄の追加」ダイアログ）:
   - 証券会社の選択欄（name="broker" の select、required）があり、
     選択肢は登録済み証券会社である。並びは証券会社→口座
     （証券会社 select が口座 select より前）。
   - 送信値に broker（フォームの broker 選択値）が含まれる。
   - 証券会社が1件も登録されていないときは、インポート
     ダイアログと同じ方式で、ダイアログ内に設定画面への案内
     （「設定画面で証券会社を登録してください」＋設定画面への
     リンク）を出し、追加できない。銘柄コードの名前解決が
     成功しても「追加する」は有効化されない（無条件の
     有効化をしない）。登録済み証券会社があるときは案内を
     出さない。

2. API（POST /api/v1/holdings）:
   - HoldingIn に broker があり、必須である（OpenAPI の
     properties と required の両方）。
   - 登録済み証券会社を指定した追加は、その証券会社をキー
     （銘柄コード・口座・証券会社）として保有行と基点
     イベント（kind="baseline", source_type="manual"）に記録し、
     応答にも broker を含める。同じ銘柄・口座でも証券会社が
     違えば別キーであり、他証券会社の保有は置き換わらない。
     前後の空白は取り除いて扱う（インポート側
     _require_registered_broker と同じ）。
   - broker 未指定・空・空白のみ・null は、理由が分かる 422
     （証券会社／broker に触れる）で、保有・イベントとも
     何も作らない。
   - 未登録の証券会社は、インポートと同じく設定画面で登録
     するよう案内する理由の 422 で、何も作らない。銘柄
     マスタに無いコードでも、証券会社の検証が先で、銘柄の
     取得・登録も行わない。
   - 0株登録の応答にも指定した broker を入れる（保有行は
     残らず、0株の基点イベントは指定証券会社のキーに置く）。

3. 画面仕様 docs/screens/holdings.md の「ダイアログの入力項目」
   が、追加ダイアログの証券会社（必須・証券会社→口座の並び・
   未登録時は設定画面へ案内して追加不可）を実態どおりに記す。

他の入口の確認と判断（証券会社なしキーが生じる経路）:
   - インポート: 証券会社必須・登録済みチェックあり（既存）。
   - 買い／売り／株式イベント（分割・併合／移管／単価付け替え／
     その他の取得）の追加フォーム: 証券会社 select は必須化
     済み（#254）。ただし API は #254 の決定で「従来どおり
     証券会社なしを受けられることは変えない」と明示され、
     test_broker_required_254.py がその担保を持つ。API 直叩き
     では証券会社なしキーが生じうるが、これを本 PR で塞ぐと
     #254 の決定を覆すことになり、#520（保有銘柄の追加）の
     範囲を超えるため、本 PR では切り出して扱わない。塞ぐか
     どうかは別途判断が要る（口座なし＝保有に連動しない取引
     との線引きを含む）。
   - 実績に合わせる（align）・保有状態の訂正・取引の訂正／
     約定追加／取消／削除・株式イベント削除・銘柄変更
     （全キーへ一括移行）: 既存保有／既存イベントのキーを
     そのまま使うため、新しい証券会社なしキーは生じない。
   - 本番保有63件はすべて証券会社入りで、既存データの修復は
     不要（確認済み事実）。

既存テストへの影響: POST /api/v1/holdings を broker なしで
呼ぶ既存テスト（test_holdings_crud.py、test_account_types.py、
test_holding_align_130c.py、test_holding_align_130c_review.py、
test_holding_events_broker_155.py、test_stock_resolve_502.py、
test_prev_close_fallback.py、test_candidate_guard_79.py、
test_drop_unused_columns.py、test_master_reorg_114_pr1.py 等）と
create_holding を直接呼ぶテスト（test_derivation.py 等）は、
新契約（登録済み証券会社の seed＋broker 指定）へ移行が要る。
検証内容を弱めるのではなく、呼び出し側を新契約に合わせる。

Red の想定: 現行は追加ダイアログに証券会社欄が無く、
HoldingIn に broker が無く、create_holding がキー
（code, account_type, None）固定のため、画面・API・0株応答・
画面仕様の各テストが仕様未実装を理由に失敗する。
"""
import re
from pathlib import Path

import pytest
from conftest import seed_settings

BROKER = "テスト証券"
OTHER_BROKER = "他証券"
UNREGISTERED = "未登録証券"


# ------------------------------------------------------------ seed 補助


def _seed_broker(db, name=BROKER):
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING",
        (name,),
    )
    db.commit()


def _seed_stock(db, code="9999"):
    # market / industry まで埋め、銘柄解決の取得経路に入らない形。
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, 'テスト銘柄', '東証（プライム）', '情報・通信業')"
        " ON CONFLICT(code) DO NOTHING",
        (code,),
    )
    db.commit()


def _add(client, **over):
    payload = {
        "code": "9999",
        "broker": BROKER,
        "account_type": "特定",
        "avg_price": 800,
        "shares": 100,
    }
    payload.update(over)
    return client.post("/api/v1/holdings", json=payload)


def _holdings(db):
    return db.execute(
        "SELECT * FROM holdings ORDER BY code, account_type, broker"
    ).fetchall()


def _events(db):
    return db.execute(
        "SELECT * FROM holding_events ORDER BY id"
    ).fetchall()


def _count(db, table):
    return db.execute(
        f"SELECT count(*) c FROM {table}").fetchone()["c"]


def _detail_text(r):
    return str(r.json().get("detail", ""))


# ------------------------------------------------------------ HTML 補助


def _dialog_segment(page, dialog_id):
    m = re.search(
        rf'<dialog[^>]*id="{dialog_id}"[^>]*>(.*?)</dialog>',
        page, re.S)
    assert m, f"ダイアログ #{dialog_id} が画面にありません"
    return m.group(1)


def _select(segment, name):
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
    return m.group(1), options, m.start()


# ------------------------------------------------------------ 1. 画面


def test_add_dialog_has_required_broker_select_before_account(
        client, db):
    seed_settings(db)
    _seed_broker(db)
    _seed_broker(db, OTHER_BROKER)
    page = client.get("/").text
    segment = _dialog_segment(page, "holding-add-dialog")

    attrs, options, broker_at = _select(segment, "broker")
    assert "required" in attrs, (
        f'証券会社 select に required がありません: {attrs}')
    values = [value for value, _label in options]
    assert BROKER in values and OTHER_BROKER in values, options
    assert "証券会社" in segment[:broker_at], (
        "証券会社 select のラベルがありません")

    _attrs, _options, account_at = _select(segment, "account_type")
    assert broker_at < account_at, (
        "並びは証券会社→口座であること"
        f"（broker 位置 {broker_at} / account_type 位置 {account_at}）")

    # 登録済み証券会社があるときは未登録の案内を出さない。
    assert "設定画面で証券会社を登録してください" not in segment


def test_add_dialog_sends_selected_broker(client, db):
    seed_settings(db)
    _seed_broker(db)
    page = client.get("/").text
    # 追加の送信値に、フォームの broker 選択値が含まれる。
    assert re.search(
        r"broker\s*:\s*(fd\.get\(['\"]broker['\"]\)"
        r"|strOrNull\(fd\.get\(['\"]broker['\"]\)\))",
        page), "追加の送信値に broker が含まれていません"


def test_add_dialog_without_brokers_guides_to_settings_and_blocks(
        client, db):
    seed_settings(db)
    # 証券会社は未登録（brokers は空）。
    page = client.get("/").text
    segment = _dialog_segment(page, "holding-add-dialog")

    # インポートと同じ方式の案内（文言＋設定画面へのリンク）。
    assert "設定画面で証券会社を登録してください" in segment, (
        "証券会社未登録時の案内が追加ダイアログにありません")
    assert 'href="/settings"' in segment, (
        "設定画面へのリンクが追加ダイアログにありません")
    # 証券会社 select はあるが、選べる証券会社は無い。
    _attrs, options, _at = _select(segment, "broker")
    assert [v for v, _label in options if v] == [], options

    # 銘柄コードの名前解決が成功しても「追加する」を無条件に
    # 有効化しないこと（未登録のまま追加できてしまうため）。
    # 有効化は証券会社が選ばれていること等を条件にすること。
    assert not re.search(r"addSaveBtn\.disabled\s*=\s*false\s*;", page), (
        "「追加する」の有効化が無条件です。証券会社未登録時に"
        "追加できないよう、証券会社の選択を条件にしてください")


# ------------------------------------------------------------ 2. API


def test_openapi_holding_in_requires_broker(client, db):
    doc = client.get("/openapi.json").json()
    hin = doc["components"]["schemas"]["HoldingIn"]
    assert "broker" in hin["properties"], hin
    assert "broker" in hin["required"], hin


def test_add_holding_records_broker_on_row_event_and_response(
        client, db):
    _seed_broker(db)
    _seed_stock(db)
    r = _add(client)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["broker"] == BROKER, body

    rows = _holdings(db)
    assert len(rows) == 1
    assert rows[0]["broker"] == BROKER
    assert rows[0]["id"] == body["id"]

    events = _events(db)
    assert len(events) == 1
    assert events[0]["kind"] == "baseline"
    assert events[0]["source_type"] == "manual"
    assert events[0]["broker"] == BROKER
    assert events[0]["abs_shares"] == 100


def test_add_holding_same_code_account_other_broker_is_separate_key(
        client, db):
    _seed_broker(db)
    _seed_broker(db, OTHER_BROKER)
    _seed_stock(db)
    assert _add(client, shares=100).status_code == 201
    r = _add(client, broker=OTHER_BROKER, avg_price=900, shares=20)
    assert r.status_code == 201, r.text
    assert r.json()["broker"] == OTHER_BROKER

    rows = _holdings(db)
    assert len(rows) == 2, rows
    by_broker = {row["broker"]: row for row in rows}
    # 他証券会社の追加で既存キーは置き換わらない。
    assert by_broker[BROKER]["shares"] == 100
    assert by_broker[OTHER_BROKER]["shares"] == 20
    assert {e["broker"] for e in _events(db)} == {BROKER, OTHER_BROKER}


def test_add_holding_broker_whitespace_is_trimmed(client, db):
    _seed_broker(db)
    _seed_stock(db)
    r = _add(client, broker=f"  {BROKER}  ")
    assert r.status_code == 201, r.text
    assert r.json()["broker"] == BROKER
    assert _holdings(db)[0]["broker"] == BROKER
    assert _events(db)[0]["broker"] == BROKER


@pytest.mark.parametrize("over", [
    {"broker": None},
    {"broker": ""},
    {"broker": "   "},
])
def test_add_holding_blank_broker_is_422_and_creates_nothing(
        client, db, over):
    _seed_broker(db)
    _seed_stock(db)
    r = _add(client, **over)
    assert r.status_code == 422, r.text
    detail = _detail_text(r)
    assert "証券会社" in detail or "broker" in detail, detail
    assert _count(db, "holdings") == 0
    assert _events(db) == []


def test_add_holding_missing_broker_is_422_and_creates_nothing(
        client, db):
    _seed_broker(db)
    _seed_stock(db)
    r = client.post("/api/v1/holdings", json={
        "code": "9999", "account_type": "特定",
        "avg_price": 800, "shares": 100,
    })
    assert r.status_code == 422, r.text
    detail = _detail_text(r)
    assert "証券会社" in detail or "broker" in detail, detail
    assert _count(db, "holdings") == 0
    assert _events(db) == []


def test_add_holding_unregistered_broker_is_422_with_settings_guidance(
        client, db):
    _seed_broker(db)
    _seed_stock(db)
    r = _add(client, broker=UNREGISTERED)
    assert r.status_code == 422, r.text
    detail = _detail_text(r)
    # インポートと同じく、設定画面で登録するよう案内する。
    assert "証券会社" in detail, detail
    assert "設定画面" in detail, detail
    assert "登録" in detail, detail
    assert _count(db, "holdings") == 0
    assert _events(db) == []


def test_add_holding_unregistered_broker_unknown_code_registers_nothing(
        client, db, monkeypatch):
    # 証券会社の検証が銘柄の取得・登録より先であること:
    # 未登録証券会社＋未知コードでは銘柄も登録されない。
    # 取得経路に入ったら失敗する形にして実ネットワークへ出ない。
    from app.routes import holdings as holdings_routes

    async def _fetch_must_not_run(code, **kwargs):
        raise RuntimeError("銘柄取得が証券会社検証より先に走った")

    monkeypatch.setattr(
        holdings_routes, "fetch_one_quote", _fetch_must_not_run)
    _seed_broker(db)
    r = _add(client, code="7777", broker=UNREGISTERED)
    assert r.status_code == 422, r.text
    assert "設定画面" in _detail_text(r), _detail_text(r)
    assert _count(db, "stocks") == 0
    assert _count(db, "holdings") == 0
    assert _events(db) == []


def test_add_holding_zero_shares_response_carries_broker(client, db):
    _seed_broker(db)
    _seed_stock(db)
    r = _add(client, shares=0)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["shares"] == 0, body
    assert body["broker"] == BROKER, body
    # 保有行は残らず、0株の基点は指定証券会社のキーに置く。
    assert _count(db, "holdings") == 0
    events = _events(db)
    assert len(events) == 1
    assert events[0]["broker"] == BROKER
    assert events[0]["abs_shares"] == 0


# ------------------------------------------------------------ 3. 画面仕様


def test_holdings_screen_doc_describes_add_dialog_broker():
    doc = (Path(__file__).resolve().parent.parent
           / "docs" / "screens" / "holdings.md").read_text(
               encoding="utf-8")
    m = re.search(r"### ダイアログの入力項目(.*?)(?:\n## |\Z)", doc, re.S)
    assert m, "docs/screens/holdings.md にダイアログの入力項目がありません"
    section = m.group(1)
    assert "証券会社" in section, (
        "追加ダイアログの証券会社が画面仕様に記されていません")
    assert "設定画面" in section, (
        "証券会社未登録時の設定画面への案内が画面仕様に"
        "記されていません")
