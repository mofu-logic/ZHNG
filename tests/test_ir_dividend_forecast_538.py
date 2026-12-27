"""Issue #538 第一段階: IR配当予想の記録だけを行うテスト。

仕様（2026-12-27 ろじさん決定）:
- まず記録だけして表示・計算には使わない。実績が取れたら採用段階へ。
- 発見以外（取得・抽出・検証・記録）は経路共通。候補の形は共通で、
  専用巡回でも同じ形で渡せる。サマリー経路は保有銘柄のみ・今日と前日。
- 1段目で配当関係と判定した開示はインパクト低でもPDFを読む。
  インパクト中以上は現行どおりPDFを読む中で配当も抜く。
- 特別配当は年間額に含め、特別配は別項目で記録する。「未定」は
  採用せず区別して記録し、無配明記は0円。期末分だけを年間額にしない。
- 同じ開示を2経路で見つけても二重に記録せず、発見経路は来歴として
  残す。訂正開示（別PDF）は新しい記録として積む。
- 抽出失敗で保有株のニュース自体を失敗させず、理由を記録する。

実時刻・実ネットワークには依存しない（モデル・取得はフェイク）。
"""
import json
from datetime import date
from decimal import Decimal

import pytest

from app.core import ai_ir_check as ir
from app.core import ir_dividend_forecast as div
from conftest import seed_settings, seed_stock_holding

TODAY = date(2026, 12, 27)
CONNECTION = {
    "id": 1, "name": "接続A", "endpoint": "http://model.invalid/v1",
    "api_key": None, "model": "model-a", "tools_enabled": True,
    "timeout_seconds": 600, "max_tool_rounds": None,
    "temperature": None, "top_p": None, "top_k": None,
    "repeat_penalty": None,
}
LIST_URL = "https://example.co.jp/ir/news/"
PDF_URL = "https://example.co.jp/ir/news/20261227_dividend.pdf"
PDF_TEXT = (
    "2026年12月27日\n"
    "コード番号 9999\n"
    "配当予想の修正に関するお知らせ\n"
    "2027年3月期の配当予想は、中間配当 25.00円、期末配当 30.00円、"
    "年間配当 55.00円です。期末配当には特別配当 5.00円を含みます。\n"
) * 3


def _candidate(**overrides):
    candidate = {
        "code": "9999",
        "disclosure_date": TODAY,
        "headline": "配当予想の修正に関するお知らせ",
        "list_url": LIST_URL,
        "pdf_url": PDF_URL,
        "discovery_route": div.ROUTE_SUMMARY_NEWS,
        "discovery_run_id": 11,
    }
    candidate.update(overrides)
    return candidate


def _extracted(**overrides):
    extracted = {
        "found": True,
        "company_code": "9999",
        "disclosure_date": "2026-12-27",
        "period_end_date": "2027-03-31",
        "interim_dividend": 25,
        "year_end_dividend": 30,
        "annual_dividend": 55,
        "special_dividend": 5,
        "is_undetermined": False,
        "is_no_dividend": False,
        "evidence": (
            "2027年3月期の配当予想は、中間配当 25.00円、"
            "期末配当 30.00円、年間配当 55.00円です。"
            "期末配当には特別配当 5.00円を含みます。"),
    }
    extracted.update(overrides)
    return extracted


def _post_chat_returning(payload, captured=None):
    def post_chat(connection, messages, **kwargs):
        if captured is not None:
            captured["messages"] = messages
            captured["kwargs"] = kwargs
        text = payload if isinstance(payload, str) else json.dumps(payload)
        return {"choices": [{"message": {"content": text}}]}
    return post_chat


def _records(db):
    rows = db.execute(
        "SELECT * FROM ir_dividend_forecast_records ORDER BY id"
    ).fetchall()
    db.commit()
    return rows


def _discoveries(db):
    rows = db.execute(
        "SELECT * FROM ir_dividend_forecast_discoveries ORDER BY id"
    ).fetchall()
    db.commit()
    return rows


# ---------------------------------------------------------------- 検証

def test_validate_annual_stated_with_special_recorded_separately():
    result = div.validate_extraction(
        _candidate(), _extracted(), PDF_TEXT, TODAY)
    assert result["status"] == "recorded"
    assert result["reason"] is None
    assert result["annual_dividend"] == Decimal("55")
    assert result["annual_is_calculated"] is False
    assert result["special_dividend"] == Decimal("5")
    assert result["period_end_date"] == date(2027, 3, 31)
    assert result["disclosure_date"] == TODAY


def test_validate_annual_calculated_from_interim_and_year_end():
    result = div.validate_extraction(
        _candidate(), _extracted(annual_dividend=None), PDF_TEXT, TODAY)
    assert result["status"] == "recorded"
    assert result["annual_dividend"] == Decimal("55")
    assert result["annual_is_calculated"] is True


def test_validate_year_end_only_is_not_annual():
    result = div.validate_extraction(
        _candidate(),
        _extracted(interim_dividend=None, annual_dividend=None,
                   special_dividend=None),
        PDF_TEXT, TODAY)
    assert result["status"] == "rejected"
    assert result["annual_dividend"] is None
    assert "期末分だけ" in result["reason"]


def test_validate_undetermined_is_distinguished_and_not_recorded_value():
    text = PDF_TEXT + "配当予想は未定です。"
    result = div.validate_extraction(
        _candidate(),
        _extracted(is_undetermined=True, interim_dividend=None,
                   year_end_dividend=None, annual_dividend=None,
                   special_dividend=None,
                   evidence="配当予想は未定です。"),
        text, TODAY)
    assert result["status"] == "rejected"
    assert result["is_undetermined"] is True
    assert result["annual_dividend"] is None
    assert "未定" in result["reason"]


def test_validate_no_dividend_is_zero():
    text = PDF_TEXT + "2027年3月期は無配とします。"
    result = div.validate_extraction(
        _candidate(),
        _extracted(interim_dividend=None, year_end_dividend=None,
                   annual_dividend=None, special_dividend=None,
                   is_no_dividend=True,
                   evidence="2027年3月期は無配とします。"),
        text, TODAY)
    assert result["status"] == "recorded"
    assert result["is_no_dividend"] is True
    assert result["annual_dividend"] == Decimal("0")


def test_validate_rejects_evidence_not_in_pdf_and_amount_mismatch():
    result = div.validate_extraction(
        _candidate(),
        _extracted(evidence="年間配当 99.00円です。"),
        PDF_TEXT, TODAY)
    assert result["status"] == "rejected"
    assert "根拠" in result["reason"]


def test_validate_rejects_sum_mismatch_and_code_mismatch():
    result = div.validate_extraction(
        _candidate(),
        _extracted(company_code="1111", annual_dividend=60,
                   evidence=(
                       "中間配当 25.00円、期末配当 30.00円、"
                       "年間配当 55.00円です。特別配当 5.00円を含みます。")),
        PDF_TEXT, TODAY)
    assert result["status"] == "rejected"
    assert "銘柄コード" in result["reason"]
    assert "合計" in result["reason"]


def test_validate_rejects_missing_period_and_future_disclosure():
    result = div.validate_extraction(
        _candidate(),
        _extracted(period_end_date=None,
                   disclosure_date="2027-01-10"),
        PDF_TEXT, TODAY)
    assert result["status"] == "rejected"
    assert "対象期間" in result["reason"]
    assert "開示日" in result["reason"]


def test_parse_extraction_answer_accepts_fenced_json_and_strings():
    payload = _extracted(interim_dividend="25.00")
    parsed = div.parse_extraction_answer(
        "```json\n" + json.dumps(payload) + "\n```")
    assert parsed["interim_dividend"] == Decimal("25.00")
    with pytest.raises(ValueError):
        div.parse_extraction_answer("配当は55円です")


# ---------------------------------------------------------------- 記録

def test_process_candidate_records_and_dedupes_across_routes(db):
    seed_settings(db)
    post_chat = _post_chat_returning(_extracted())
    first = div.process_candidate(
        CONNECTION, _candidate(), today=TODAY,
        fetch_text=lambda url: PDF_TEXT, post_chat=post_chat)
    assert first["status"] == "recorded"
    assert Decimal(str(first["annual_dividend"])) == Decimal("55")

    # 同じ開示を別経路（将来の専用巡回）で見つけても二重記録しない。
    # 検証済み記録は再抽出もしない。
    def forbidden_fetch(url):
        raise AssertionError("検証済み記録を再取得してはいけない")

    second = div.process_candidate(
        CONNECTION,
        _candidate(discovery_route="dedicated_patrol",
                   discovery_run_id=22),
        today=TODAY, fetch_text=forbidden_fetch, post_chat=post_chat)
    assert second["id"] == first["id"]
    assert len(_records(db)) == 1
    discoveries = _discoveries(db)
    assert [d["discovery_route"] for d in discoveries] == [
        "summary_news", "dedicated_patrol"]
    assert [d["discovery_run_id"] for d in discoveries] == [11, 22]

    # 同じ実行で再度処理しても来歴は増えない
    div.process_candidate(
        CONNECTION, _candidate(), today=TODAY,
        fetch_text=forbidden_fetch, post_chat=post_chat)
    assert len(_discoveries(db)) == 2


def test_process_candidate_correction_pdf_is_new_record(db):
    seed_settings(db)
    post_chat = _post_chat_returning(_extracted())
    div.process_candidate(
        CONNECTION, _candidate(), today=TODAY,
        fetch_text=lambda url: PDF_TEXT, post_chat=post_chat)
    corrected = div.process_candidate(
        CONNECTION,
        _candidate(pdf_url=PDF_URL.replace(".pdf", "_correction.pdf"),
                   headline="（訂正）配当予想の修正に関するお知らせ",
                   discovery_run_id=12),
        today=TODAY, fetch_text=lambda url: PDF_TEXT,
        post_chat=post_chat)
    assert corrected["status"] == "recorded"
    assert len(_records(db)) == 2


def test_process_candidate_fetch_failure_recorded_and_retried(db):
    seed_settings(db)

    def failing_fetch(url):
        raise RuntimeError("取得できませんでした: HTTP 503")

    failed = div.process_candidate(
        CONNECTION, _candidate(), today=TODAY,
        fetch_text=failing_fetch,
        post_chat=_post_chat_returning(_extracted()))
    assert failed["status"] == "failed"
    assert "取得" in failed["reason"]

    # 一時失敗は次回発見時に再抽出して同じ記録を更新する
    retried = div.process_candidate(
        CONNECTION, _candidate(discovery_run_id=12), today=TODAY,
        fetch_text=lambda url: PDF_TEXT,
        post_chat=_post_chat_returning(_extracted()))
    assert retried["id"] == failed["id"]
    assert retried["status"] == "recorded"
    assert retried["reason"] is None
    assert len(_records(db)) == 1
    assert len(_discoveries(db)) == 2


def test_process_candidate_missing_pdf_and_blocked_domain(db):
    seed_settings(db)
    missing = div.process_candidate(
        CONNECTION, _candidate(pdf_url=None), today=TODAY,
        fetch_text=lambda url: PDF_TEXT,
        post_chat=_post_chat_returning(_extracted()))
    assert missing["status"] == "failed"
    assert "PDF" in missing["reason"]

    blocked = div.process_candidate(
        CONNECTION,
        _candidate(pdf_url="https://kabutan.jp/disclosure/a.pdf",
                   discovery_run_id=12),
        today=TODAY, fetch_text=lambda url: PDF_TEXT,
        post_chat=_post_chat_returning(_extracted()))
    assert blocked["status"] == "rejected"
    assert "公式IR" in blocked["reason"]


def test_process_candidate_model_parse_failure_is_failed_record(db):
    seed_settings(db)
    record = div.process_candidate(
        CONNECTION, _candidate(), today=TODAY,
        fetch_text=lambda url: PDF_TEXT,
        post_chat=_post_chat_returning("JSONではありません"))
    assert record["status"] == "failed"
    assert "抽出" in record["reason"]


# ---------------------------------------------------------------- 接続

def test_parse_stage1_dividend_candidates_multiple():
    parsed = ir.parse_stage1(
        "インパクト：低\n"
        "サマリ：配当予想の修正を発表\n"
        f"一覧URL：{LIST_URL}\n"
        f"PDF：{PDF_URL}\n"
        f"配当候補：配当予想の修正に関するお知らせ | 2026-12-27 | {PDF_URL}\n"
        "配当候補：剰余金の配当に関するお知らせ | 不明 | なし\n")
    assert parsed["impact"] == "低"
    candidates = parsed["dividend_candidates"]
    assert len(candidates) == 2
    assert candidates[0]["headline"] == "配当予想の修正に関するお知らせ"
    assert candidates[0]["disclosure_date"] == TODAY
    assert candidates[0]["pdf_url"] == PDF_URL
    assert candidates[1]["disclosure_date"] is None
    assert candidates[1]["pdf_url"] is None


def test_check_one_low_impact_dividend_reads_pdf_and_records(db):
    seed_settings(db)
    seed_stock_holding(db, code="9999", name="テスト銘柄")
    fetched = []

    def fetch(url):
        fetched.append(url)
        return PDF_TEXT

    item = ir.check_one_stock(
        CONNECTION, "9999", "テスト銘柄", TODAY,
        run_stage1=lambda connection, messages: (
            "インパクト：低\n"
            "サマリ：配当予想の修正を発表\n"
            f"一覧URL：{LIST_URL}\n"
            f"PDF：{PDF_URL}\n"
            "配当候補：配当予想の修正に関するお知らせ | "
            f"2026-12-27 | {PDF_URL}\n"),
        fetch_text=fetch,
        post_chat=_post_chat_returning(_extracted()),
        run_id=11)
    # ニュース表示は従来どおり（低は内容なし）。記録だけが増える
    assert item["impact"] == "低"
    assert item["content"] is None
    assert fetched == [PDF_URL]
    records = _records(db)
    assert len(records) == 1
    assert records[0]["status"] == "recorded"
    assert _discoveries(db)[0]["discovery_run_id"] == 11


def test_check_one_medium_impact_extracts_dividend_from_same_pdf(db):
    seed_settings(db)
    seed_stock_holding(db, code="9999", name="テスト銘柄")
    fetched = []
    calls = []

    def fetch(url):
        fetched.append(url)
        return PDF_TEXT

    def post_chat(connection, messages, **kwargs):
        calls.append(messages)
        # 1回目は内容要約、2回目は構造化抽出
        if len(calls) == 1:
            return {"choices": [{"message": {
                "content": "年間配当予想を55円へ修正した。"}}]}
        return {"choices": [{"message": {
            "content": json.dumps(_extracted())}}]}

    item = ir.check_one_stock(
        CONNECTION, "9999", "テスト銘柄", TODAY,
        run_stage1=lambda connection, messages: (
            "インパクト：中\n"
            "サマリ：業績予想と配当予想の修正を発表\n"
            f"一覧URL：{LIST_URL}\n"
            f"PDF：{PDF_URL}\n"
            "配当候補：なし\n"),
        fetch_text=fetch, post_chat=post_chat, run_id=11)
    assert "55円" in item["content"]
    # PDF取得は1回だけ（要約と抽出で共有する）
    assert fetched == [PDF_URL]
    assert len(_records(db)) == 1


def test_dividend_extraction_failure_does_not_fail_news(db):
    seed_settings(db)
    seed_stock_holding(db, code="9999", name="テスト銘柄")

    def fetch(url):
        raise RuntimeError("取得できませんでした: HTTP 503")

    item = ir.check_one_stock(
        CONNECTION, "9999", "テスト銘柄", TODAY,
        run_stage1=lambda connection, messages: (
            "インパクト：低\n"
            "サマリ：配当予想の修正を発表\n"
            f"一覧URL：{LIST_URL}\n"
            f"PDF：{PDF_URL}\n"
            "配当候補：配当予想の修正に関するお知らせ | "
            f"2026-12-27 | {PDF_URL}\n"),
        fetch_text=fetch,
        post_chat=_post_chat_returning(_extracted()),
        run_id=11)
    assert item["impact"] == "低"
    records = _records(db)
    assert len(records) == 1
    assert records[0]["status"] == "failed"
    assert records[0]["reason"]


def test_run_ir_check_records_dividend_with_run_provenance(db, monkeypatch):
    seed_settings(db)
    seed_stock_holding(db, code="9999", name="テスト銘柄")
    db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model,"
        " tools_enabled) VALUES ('接続A', 'http://model.invalid/v1',"
        " NULL, 'model-a', true)")
    db.commit()
    monkeypatch.setattr(ir, "_run_stage1", lambda connection, messages: (
        "インパクト：低\n"
        "サマリ：配当予想の修正を発表\n"
        f"一覧URL：{LIST_URL}\n"
        f"PDF：{PDF_URL}\n"
        "配当候補：配当予想の修正に関するお知らせ | "
        f"2026-12-27 | {PDF_URL}\n"))
    monkeypatch.setattr(ir, "web_fetch", lambda url: (
        "IR一覧の本文" if url == LIST_URL else PDF_TEXT))
    monkeypatch.setattr(
        ir, "web_fetch_with_fetch_route",
        lambda url, prefer_rendered=False: (
            ("IR一覧の本文" if url == LIST_URL else PDF_TEXT), "auto"))
    monkeypatch.setattr(
        ir, "_post_chat", _post_chat_returning(_extracted()))
    with ir.db() as conn:
        run = ir.start_ir_check(conn)
    ir.run_ir_check(run["id"], today=TODAY)
    with ir.db() as conn:
        latest = ir.latest_ir_check(conn)
    assert latest["status"] == "succeeded"
    assert len(latest["items"]) == 1
    records = _records(db)
    assert len(records) == 1
    assert records[0]["status"] == "recorded"
    discoveries = _discoveries(db)
    assert discoveries[0]["discovery_route"] == "summary_news"
    assert discoveries[0]["discovery_run_id"] == run["id"]


def test_record_only_does_not_change_dividend_forecast_entry(db):
    """記録だけでは表示・計算の入口（最新開示の配当予想）は変わらない。"""
    from app.core.dividend_forecast import latest_dividend

    seed_settings(db)
    seed_stock_holding(db, code="9999", name="テスト銘柄")
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, dividend_forecast,"
        " dividend_disc_date) VALUES ('9999', %s, 40, %s)",
        (TODAY, date(2026, 11, 1)))
    db.commit()
    div.process_candidate(
        CONNECTION, _candidate(), today=TODAY,
        fetch_text=lambda url: PDF_TEXT,
        post_chat=_post_chat_returning(_extracted()))
    with ir.db() as conn:
        latest = latest_dividend(conn, "9999")
    assert latest["value"] == 40


# ---------------------------------------------------------------- 端のケース

def test_validate_edge_cases_are_rejected_with_reasons():
    cases = [
        # 配当予想の記載なし
        (_extracted(found=False), "記載が見つかりません"),
        # 開示日が候補・抽出とも不明
        (_extracted(disclosure_date=None), "開示日が特定できません"),
        # 対象期間が開示日とかけ離れている
        (_extracted(period_end_date="2030-03-31"), "かけ離れています"),
        # 根拠箇所なし
        (_extracted(evidence=""), "根拠箇所がありません"),
        # 負の配当額
        (_extracted(interim_dividend=-25), "負の値"),
        # 未定なのに根拠に未定の記載が無い
        (_extracted(is_undetermined=True), "未定の記載がありません"),
        # 無配と配当額の矛盾
        (_extracted(is_no_dividend=True), "矛盾"),
        # 特別配当が年間額を超える
        (_extracted(special_dividend=60), "特別配当が年間配当額を超え"),
        # 中間分だけ
        (_extracted(year_end_dividend=None, annual_dividend=None,
                    special_dividend=None), "中間分だけ"),
        # 金額の形式不正
        (_extracted(interim_dividend="二十五円"), "形式が不正"),
        # 金額欄の「未定」は未定として扱う
        (_extracted(interim_dividend="未定", year_end_dividend=None,
                    annual_dividend=None, special_dividend=None,
                    evidence="配当予想は未定です。"), "未定"),
    ]
    for extracted, fragment in cases:
        candidate = _candidate()
        if fragment == "開示日が特定できません":
            candidate["disclosure_date"] = None
        text = PDF_TEXT + "配当予想は未定です。"
        result = div.validate_extraction(
            candidate, extracted, text, TODAY)
        assert result["status"] == "rejected", (fragment, result)
        assert fragment in result["reason"], (fragment, result["reason"])


def test_process_candidate_unofficial_or_short_pdf(db):
    seed_settings(db)
    no_list = div.process_candidate(
        CONNECTION, _candidate(list_url=None), today=TODAY,
        fetch_text=lambda url: PDF_TEXT,
        post_chat=_post_chat_returning(_extracted()))
    assert no_list["status"] == "rejected"
    assert "公式IR一覧URL" in no_list["reason"]

    not_pdf = div.process_candidate(
        CONNECTION,
        _candidate(pdf_url="https://example.co.jp/ir/news/detail.html",
                   discovery_run_id=12),
        today=TODAY, fetch_text=lambda url: PDF_TEXT,
        post_chat=_post_chat_returning(_extracted()))
    assert not_pdf["status"] == "rejected"
    assert "PDFではない" in not_pdf["reason"]

    short = div.process_candidate(
        CONNECTION,
        _candidate(pdf_url=PDF_URL.replace(".pdf", "_short.pdf"),
                   discovery_run_id=13),
        today=TODAY, fetch_text=lambda url: "短い本文",
        post_chat=_post_chat_returning(_extracted()))
    assert short["status"] == "failed"
    assert "取得できません" in short["reason"]


def test_validate_amount_trailing_zero_in_evidence():
    text = PDF_TEXT + "年間配当は2.50円です。"
    result = div.validate_extraction(
        _candidate(),
        _extracted(interim_dividend=None, year_end_dividend=None,
                   annual_dividend="2.5", special_dividend=None,
                   evidence="年間配当は2.50円です。"),
        text, TODAY)
    assert result["status"] == "recorded"


def test_rejected_without_list_url_retried_when_route_provides_it(db):
    seed_settings(db)
    first = div.process_candidate(
        CONNECTION, _candidate(list_url=None), today=TODAY,
        fetch_text=lambda url: PDF_TEXT,
        post_chat=_post_chat_returning(_extracted()))
    assert first["status"] == "rejected"
    second = div.process_candidate(
        CONNECTION,
        _candidate(discovery_route="dedicated_patrol",
                   discovery_run_id=22),
        today=TODAY, fetch_text=lambda url: PDF_TEXT,
        post_chat=_post_chat_returning(_extracted()))
    assert second["id"] == first["id"]
    assert second["status"] == "recorded"
    assert len(_records(db)) == 1
    assert len(_discoveries(db)) == 2
