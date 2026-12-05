"""Issue #170: 保有状態（基点）の訂正と用語の置き換え。

仕様（Issue #170 のコメント、仕様書 §3.4・§4.3・§3.3）:

- 「基点」は内部用語で利用者向け文言には使わない。利用者向けの
  呼称は「保有状態」、その訂正は「保有状態の訂正」。
- 保有株一覧の行から開く保有イベント履歴ダイアログの中で、基点の
  行に「保有状態の訂正」ボタンが表示される。
- 訂正の流れは取引の訂正（#130b）と同じ2段階: プレビュー → 適用。
  API は既存の訂正 API の形に倣い、基点イベントの id を対象にする:
    POST /api/v1/holding-events/{event_id}/correction-preview
    POST /api/v1/holding-events/{event_id}/corrections（適用は 204）
  リクエストは訂正後の絶対値 {event_date, abs_shares, abs_avg_price}
  （変更できるのは発生日・株数・平均取得単価）。
- 訂正ダイアログの初期表示は現在の値（すでに訂正があれば最新の
  訂正を適用した値）。履歴ダイアログはイベント列 API の
  corrects_event_id を使って最新の訂正を引く想定。
- プレビューは状態を変更せず、現在の保有の前後（shares_before /
  shares_after / avg_before / avg_after）を数値で返す。発生日を
  変える場合は、取引の訂正と同じく crosses_baseline_on に跨いだ
  基点の日付が入る（基点を跨がない場合は None。差分イベントだけを
  跨ぐ場合は前後値の変化で示す）。
- 適用すると baseline_correction として記録され（元の基点は
  書き換わらない）、再導出で保有が更新される。訂正済みの基点への
  追加の訂正も同じ入口（元の基点イベント id）から行え、最新の
  訂正が効く。
- 値の検証: 株数・単価は0以上（負値は 422）。存在しないイベントは
  404。基点でないイベントへの訂正は受け付けない（404/422）。
  導出結果が不整合（株数が負）になる場合も訂正は妨げず、結果は
  そのまま表示される。
- 既存ラベルの置き換え: 保有イベント履歴ダイアログと保有イベント
  参照画面（/holding-events）の種別ラベル「基点」→「保有状態」、
  「基点の訂正」→「保有状態の訂正」。表示名の定義は main.py 側と
  dashboard.html 側の2か所にある。
- DESIGN.md 第12節「用語」に「保有状態」が登録される。

Red の確認（想定）: 現行実装に基点の訂正エンドポイントが無いため
API テストは 404 で失敗し、画面テストはボタン・ダイアログ・新ラベル
が無いことで失敗し、DESIGN.md のテストは「保有状態」の定義が無い
ことで失敗する想定。セットアップ由来のエラーではない。
"""
import datetime
import re
from pathlib import Path

import pytest

from conftest import seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN_MD = REPO_ROOT / "DESIGN.md"
DASHBOARD_HTML = REPO_ROOT / "web/app/templates/dashboard.html"

BROKER = "テスト証券"
BASE_DATE = datetime.date(2026, 1, 10)


# ------------------------------------------------------------ seed 補助


def _seed_stock(db, code="9999"):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, 'テスト銘柄', '東証') ON CONFLICT(code) DO NOTHING",
        (code,),
    )
    db.commit()


def _seed_event(db, code="9999", account_type="特定", broker=BROKER,
                kind="baseline", source_type="manual", on=BASE_DATE,
                **fields):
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


def _seed_holding_row(db, code="9999", account_type="特定", broker=BROKER,
                      shares=100, avg_price=800):
    row = db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (code, account_type, broker, avg_price, shares),
    ).fetchone()
    db.commit()
    return row["id"]


def _seed_baseline(db, shares=100, avg_price=800, on=BASE_DATE):
    """基点イベントと、それと一致する保有行を置く。

    戻り値は (基点イベント id, 保有 id)。"""
    baseline_id = _seed_event(
        db, kind="baseline", on=on,
        abs_shares=shares, abs_avg_price=avg_price)
    holding_id = _seed_holding_row(db, shares=shares, avg_price=avg_price)
    return baseline_id, holding_id


def _events(db, code="9999"):
    return db.execute(
        "SELECT * FROM holding_events WHERE code = %s ORDER BY id",
        (code,),
    ).fetchall()


def _baseline_corrections(db, code="9999"):
    return [e for e in _events(db, code)
            if e["kind"] == "baseline_correction"]


def _holding(db, code="9999", account_type="特定", broker=BROKER):
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (code, account_type, broker),
    ).fetchone()


def _payload(**over):
    payload = {
        "event_date": BASE_DATE.isoformat(),
        "abs_shares": 150,
        "abs_avg_price": 900,
    }
    payload.update(over)
    return payload


def _preview(client, event_id, **over):
    return client.post(
        f"/api/v1/holding-events/{event_id}/correction-preview",
        json=_payload(**over))


def _apply(client, event_id, **over):
    return client.post(
        f"/api/v1/holding-events/{event_id}/corrections",
        json=_payload(**over))


# ------------------------------------------------------------ プレビュー


def test_preview_reports_before_and_after_and_writes_nothing(client, db):
    baseline_id, _holding_id = _seed_baseline(db)

    r = _preview(client, baseline_id)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_before"] == 100
    assert body["avg_before"] == pytest.approx(800)
    assert body["shares_after"] == 150
    assert body["avg_after"] == pytest.approx(900)
    # 日付を変えていないので、跨いだ基点はない。
    assert body["crosses_baseline_on"] is None
    # プレビューは状態を変更しない。
    assert _baseline_corrections(db) == []
    holding = _holding(db)
    assert holding["shares"] == 100
    assert float(holding["avg_price"]) == pytest.approx(800)


def test_preview_with_later_delta_recomputes_average(client, db):
    baseline_id, _holding_id = _seed_baseline(db)
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 20),
                delta_shares=50, price=1000)

    r = _preview(client, baseline_id, abs_shares=120, abs_avg_price=800)
    assert r.status_code == 200, r.text
    body = r.json()
    # 現在: 100株@800 + 50株@1000 = 150株、平均 866.67。
    assert body["shares_before"] == 150
    assert body["avg_before"] == pytest.approx(866.67, abs=0.01)
    # 訂正後: 120株@800 + 50株@1000 = 170株、平均 858.82。
    assert body["shares_after"] == 170
    assert body["avg_after"] == pytest.approx(858.82, abs=0.01)


def test_preview_date_move_across_delta_unabsorbs_it(client, db):
    baseline_id, _holding_id = _seed_baseline(db)
    # 基点より前の差分は基点に吸収されて効かない。
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 5),
                delta_shares=50, price=1000)

    r = _preview(client, baseline_id,
                 event_date=datetime.date(2026, 1, 1).isoformat(),
                 abs_shares=100, abs_avg_price=800)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_before"] == 100
    # 基点を差分より前へ動かすと、差分が効いて 150株になる。
    assert body["shares_after"] == 150
    assert body["avg_after"] == pytest.approx(866.67, abs=0.01)
    # 跨いだのは差分だけで基点は無いので crosses_baseline_on は None。
    assert body["crosses_baseline_on"] is None


def test_preview_date_move_across_baseline_reports_crossed_date(client, db):
    baseline_id, _holding_id = _seed_baseline(db)
    # 後ろの基点が現在の保有を決めている。
    _seed_event(db, kind="baseline", on=datetime.date(2026, 2, 1),
                abs_shares=200, abs_avg_price=900)
    db.execute(
        "UPDATE holdings SET shares = 200, avg_price = 900"
        " WHERE code = '9999'")
    db.commit()

    r = _preview(client, baseline_id,
                 event_date=datetime.date(2026, 3, 1).isoformat(),
                 abs_shares=100, abs_avg_price=800)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_before"] == 200
    # 動かした基点が最後の基点になり、その値が保有になる。
    assert body["shares_after"] == 100
    assert body["avg_after"] == pytest.approx(800)
    assert body["crosses_baseline_on"] == "2026-02-01"


def test_preview_before_values_reflect_latest_correction(client, db):
    baseline_id, _holding_id = _seed_baseline(db)
    r = _apply(client, baseline_id)
    assert r.status_code == 204, r.text

    # 現在の値（初期表示・プレビューの前値）は最新の訂正を適用した値。
    r = _preview(client, baseline_id, abs_shares=200, abs_avg_price=1000)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_before"] == 150
    assert body["avg_before"] == pytest.approx(900)
    assert body["shares_after"] == 200
    assert body["avg_after"] == pytest.approx(1000)


# ------------------------------------------------------------ 適用


def test_apply_posts_baseline_correction_and_rederives(client, db):
    baseline_id, _holding_id = _seed_baseline(db)

    r = _apply(client, baseline_id)
    assert r.status_code == 204, r.text

    corrections = _baseline_corrections(db)
    assert len(corrections) == 1
    corr = corrections[0]
    assert corr["corrects_event_id"] == baseline_id
    assert corr["event_date"] == BASE_DATE
    assert corr["abs_shares"] == 150
    assert float(corr["abs_avg_price"]) == pytest.approx(900)
    assert corr["delta_shares"] is None
    # 再導出で保有が更新される。
    holding = _holding(db)
    assert holding["shares"] == 150
    assert float(holding["avg_price"]) == pytest.approx(900)


def test_apply_keeps_original_baseline_row_unchanged(client, db):
    baseline_id, _holding_id = _seed_baseline(db)

    r = _apply(client, baseline_id,
               event_date=datetime.date(2026, 1, 1).isoformat())
    assert r.status_code == 204, r.text

    original = next(e for e in _events(db) if e["id"] == baseline_id)
    assert original["kind"] == "baseline"
    assert original["event_date"] == BASE_DATE
    assert original["abs_shares"] == 100
    assert float(original["abs_avg_price"]) == pytest.approx(800)


def test_second_correction_latest_wins(client, db):
    baseline_id, _holding_id = _seed_baseline(db)
    r = _apply(client, baseline_id)
    assert r.status_code == 204, r.text

    # 訂正済みの基点への追加の訂正も、同じ入口（元の基点 id）から行う。
    r = _apply(client, baseline_id, abs_shares=120, abs_avg_price=850)
    assert r.status_code == 204, r.text

    assert len(_baseline_corrections(db)) == 2
    holding = _holding(db)
    assert holding["shares"] == 120
    assert float(holding["avg_price"]) == pytest.approx(850)


def test_apply_date_move_rederives_with_unabsorbed_delta(client, db):
    baseline_id, _holding_id = _seed_baseline(db)
    _seed_event(db, kind="buy", source_type="buy_lot",
                on=datetime.date(2026, 1, 5),
                delta_shares=50, price=1000)

    r = _apply(client, baseline_id,
               event_date=datetime.date(2026, 1, 1).isoformat(),
               abs_shares=100, abs_avg_price=800)
    assert r.status_code == 204, r.text

    holding = _holding(db)
    assert holding["shares"] == 150
    assert float(holding["avg_price"]) == pytest.approx(866.67, abs=0.01)


def test_apply_zero_shares_removes_holding(client, db):
    baseline_id, _holding_id = _seed_baseline(db)

    r = _preview(client, baseline_id, abs_shares=0, abs_avg_price=0)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shares_after"] == 0
    assert body["avg_after"] is None

    r = _apply(client, baseline_id, abs_shares=0, abs_avg_price=0)
    assert r.status_code == 204, r.text
    assert _holding(db) is None


def test_apply_inconsistent_result_is_not_blocked(client, db):
    baseline_id, _holding_id = _seed_baseline(db)
    _seed_event(db, kind="sell", source_type="sale",
                on=datetime.date(2026, 1, 20),
                delta_shares=-60, price=1200)
    db.execute("UPDATE holdings SET shares = 40 WHERE code = '9999'")
    db.commit()

    # 基点を30株に訂正すると導出は -30株（不整合）になるが、妨げない。
    r = _preview(client, baseline_id, abs_shares=30, abs_avg_price=800)
    assert r.status_code == 200, r.text
    assert r.json()["shares_after"] == -30

    r = _apply(client, baseline_id, abs_shares=30, abs_avg_price=800)
    assert r.status_code == 204, r.text
    holding = _holding(db)
    assert holding["shares"] == -30


def test_events_api_lists_correction_for_dialog_reentry(client, db):
    baseline_id, holding_id = _seed_baseline(db)
    r = _apply(client, baseline_id)
    assert r.status_code == 204, r.text

    # 履歴ダイアログが再入時に最新の訂正を引けるよう、イベント列 API
    # に baseline_correction が対象を指した形で載る。
    r = client.get(f"/api/v1/holdings/{holding_id}/events")
    assert r.status_code == 200, r.text
    corrections = [e for e in r.json()
                   if e["kind"] == "baseline_correction"]
    assert len(corrections) == 1
    assert corrections[0]["corrects_event_id"] == baseline_id
    assert corrections[0]["abs_shares"] == 150
    assert corrections[0]["event_date"] == BASE_DATE.isoformat()


# ------------------------------------------------------------ 検証


def test_preview_rejects_negative_shares(client, db):
    baseline_id, _holding_id = _seed_baseline(db)
    r = _preview(client, baseline_id, abs_shares=-1)
    assert r.status_code == 422, r.text
    assert _baseline_corrections(db) == []


def test_apply_rejects_negative_avg_price(client, db):
    baseline_id, _holding_id = _seed_baseline(db)
    r = _apply(client, baseline_id, abs_avg_price=-100)
    assert r.status_code == 422, r.text
    assert _baseline_corrections(db) == []
    assert _holding(db)["shares"] == 100


def test_preview_unknown_event_is_404(client, db):
    _seed_baseline(db)
    r = _preview(client, 999999)
    assert r.status_code == 404, r.text


def test_apply_unknown_event_is_404(client, db):
    _seed_baseline(db)
    r = _apply(client, 999999)
    assert r.status_code == 404, r.text
    assert _baseline_corrections(db) == []


def test_correcting_non_baseline_event_is_rejected(client, db):
    _seed_baseline(db)
    delta_id = _seed_event(db, kind="buy", source_type="buy_lot",
                           on=datetime.date(2026, 1, 20),
                           delta_shares=50, price=1000)

    for call in (_preview, _apply):
        r = call(client, delta_id)
        assert r.status_code in (404, 422), r.text
    assert _baseline_corrections(db) == []
    assert _holding(db)["shares"] == 100


# ------------------------------------------------------------ ラベル置き換え


def test_holding_events_page_uses_new_kind_labels(client, db):
    seed_settings(db)
    baseline_id = _seed_event(db, kind="baseline",
                              abs_shares=100, abs_avg_price=800)
    _seed_event(db, kind="baseline_correction", source_type="manual",
                corrects_event_id=baseline_id,
                abs_shares=150, abs_avg_price=900)

    # Issue #258 の仕様変更でページ本体は行を描画しなくなったため、
    # 種別表示名は行フラグメント（/holding-events/rows）で確認する。
    r = client.get("/holding-events/rows", params={
        "code": "9999", "account_type": "特定", "broker": BROKER})
    assert r.status_code == 200, r.status_code
    assert "保有状態の訂正" in r.text
    assert "保有状態" in r.text
    # 内部用語「基点」は利用者向け文言に出ない。
    assert "基点" not in r.text


def test_dashboard_kind_label_uses_new_labels():
    page = DASHBOARD_HTML.read_text(encoding="utf-8")
    assert re.search(r"baseline\s*:\s*'保有状態'", page), (
        "dashboard.html の KIND_LABEL で baseline が「保有状態」に"
        "なっていません")
    assert re.search(r"baseline_correction\s*:\s*'保有状態の訂正'", page), (
        "dashboard.html の KIND_LABEL で baseline_correction が"
        "「保有状態の訂正」になっていません")
    assert "baseline: '基点'" not in page
    assert "baseline_correction: '基点の訂正'" not in page


# ------------------------------------------- 履歴ダイアログ（保有株一覧）


def _history_dialog_js(client):
    """保有株一覧ページのうち、履歴ダイアログ（openHoldingHistory）
    周辺の実装部分を取り出す。"""
    page = client.get("/").text
    start = page.index("function openHoldingHistory")
    end = page.index("data-holding-history", start)
    return page[start:end], page


def test_history_dialog_has_baseline_correction_button(client, db):
    seed_settings(db)
    _seed_baseline(db)

    js, _page = _history_dialog_js(client)
    # 基点の行に「保有状態の訂正」ボタンが表示される。
    assert "保有状態の訂正" in js
    assert "baseline" in js


def test_dashboard_references_baseline_correction_endpoints(client, db):
    seed_settings(db)
    _seed_baseline(db)

    page = client.get("/").text
    # 訂正は取引の訂正と同じ2段階（プレビュー → 適用）で、
    # 基点イベントを対象に呼ぶ。
    assert "holding-events/" in page
    assert "correction-preview" in page
    assert "/corrections" in page


def test_dashboard_uses_latest_correction_for_dialog_defaults(client, db):
    seed_settings(db)
    _seed_baseline(db)

    page = client.get("/").text
    # 訂正ダイアログの初期表示（最新の訂正を適用した現在の値）を
    # 引くために、対象イベントを指す corrects_event_id を使う。
    assert "corrects_event_id" in page


# ------------------------------------------------------------ DESIGN.md


def test_design_md_section12_defines_baseline_term():
    text = DESIGN_MD.read_text(encoding="utf-8")
    section12 = text[text.index("## 12. 用語"):]
    assert "保有状態" in section12, (
        "DESIGN.md 第12節に「保有状態」の定義がありません")


# ------------------------------------------- レビュー要対応（void 行）


def test_history_dialog_no_correction_button_for_voided_baseline(client, db):
    seed_settings(db)
    _seed_baseline(db)

    js, _page = _history_dialog_js(client)
    # void された基点はサービス側で訂正を受け付けない（404）ため、
    # 履歴ダイアログは void された基点の行に訂正ボタンを出さない。
    # ボタンの表示判定が voided_at を見ていること。
    assert "voided_at" in js, (
        "履歴ダイアログが voided_at を参照していません"
        "（void された基点にも訂正ボタンが出てしまいます）")
    assert re.search(
        r"ev\.kind === 'baseline' && !ev\.voided_at", js), (
        "訂正ボタンの表示条件が「baseline かつ void されていない」"
        "になっていません")


def test_baseline_correction_error_message_is_operation_specific_japanese(client, db):
    seed_settings(db)
    _seed_baseline(db)

    js, _page = _history_dialog_js(client)
    # 訂正ダイアログの失敗表示は、既存の apiJson の流儀（操作に合った
    # 日本語の failMsg＋ステータス）にそろえ、API の detail（英語の
    # 生エラー）をそのまま利用者向けに表示しない。
    assert "訂正できませんでした" in js, (
        "訂正ダイアログの失敗文言が「訂正できませんでした」に"
        "なっていません")
    correction_section = js[js.index("openBaselineCorrection"):]
    assert ".detail" not in correction_section, (
        "訂正ダイアログが API の detail をそのまま表示しています")
