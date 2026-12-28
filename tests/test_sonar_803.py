"""SonarQube指摘の改善（Issue #803）で書き換える箇所の振る舞い固定。

判断なしに直せる指摘（正規表現の超線形性能・演算子優先順位、
常に同じ値を返すメソッド、同一部分式、yield後の後片付け）を
等価な形へ書き換えるため、書き換え前後で振る舞いが変わらない
ことをここで固定する。サマリーの業種別グラフのデータ埋め込みを
自作のエスケープから標準の tojson へ寄せる変更も含む。
"""
import asyncio
import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from app import main
from app.core.ai_ir_check import _parse_dividend_candidates
from app.core.ai_markdown import render_markdown
from app.core.ai_screening import parse_screening_answer
from app.core.ai_screening_table import apply_run_results
from app.core.ir_dividend_forecast import parse_extraction_answer
from app.quotations.parse_session import _CODE_RE
from app.schemas import InvestmentTrustIn


def test_screening_answer_with_markdown_decoration_and_spaces():
    assert parse_screening_answer(
        "点数 ** : ** 82.5\n理由 ** : ** 安定しています。") == (
            82.5, "安定しています。")
    assert parse_screening_answer(
        "点数：-3\n理由：割高です。") == (-3.0, "割高です。")


def test_dividend_candidates_skips_none_and_blank_lines():
    text = (
        "配当候補：配当予想の修正 | 2026-12-01 | "
        "https://example.com/a.pdf\n"
        "配当候補：なし\n"
        "配当候補：   \n"
    )
    assert _parse_dividend_candidates(text) == [{
        "headline": "配当予想の修正",
        "disclosure_date": date(2026, 12, 1),
        "pdf_url": "https://example.com/a.pdf",
    }]


def test_markdown_removes_comments_and_dangerous_blocks():
    assert render_markdown("前 <!-- コメント -- まだ --> 後") == (
        "<p>前  後</p>")
    assert render_markdown("前 <!-- コメント ---> 後") == "<p>前  後</p>"
    assert render_markdown("前 <script>alert(1)</script> 後") == (
        "<p>前  後</p>")
    assert render_markdown(
        "前 <script src=x>悪意</script > 後") == "<p>前  後</p>"
    assert render_markdown("前 <style>a{}</style> 後") == "<p>前  後</p>"
    # 終了していないコメントはコメントとして除去されない
    assert render_markdown("前 <!-- 未終了 後") == (
        "<p>前 &lt;!-- 未終了 後</p>")


def test_extraction_answer_fence_variants():
    payload = {
        "found": True,
        "company_code": "1234",
        "disclosure_date": "2026-12-01",
        "forecasts": [],
    }
    body = json.dumps(payload)
    for text in (body, f"```json\n{body}\n```", f"```\n{body}\n```",
                 f"{body}\n```"):
        parsed = parse_extraction_answer(text)
        assert parsed["found"] is True
        assert parsed["company_code"] == "1234"
        assert parsed["forecasts"] == []


def test_quotation_code_line_match():
    assert _CODE_RE.match("  1234 銘柄名 100").group(1) == "1234"
    assert _CODE_RE.match("123A 銘柄名").group(1) == "123A"
    assert _CODE_RE.match("1234   ").group(1) == "1234"
    assert _CODE_RE.match("1234") is None
    assert _CODE_RE.match("銘柄名 1234") is None


def test_apply_run_results_mutates_rows_in_place():
    rows = [{"code": "1111", "score": None, "reason": None},
            {"code": "2222", "score": None, "reason": None}]
    run = {"items": [{"code": "2222", "score": 7.0, "reason": "理由"}]}
    assert apply_run_results(rows, run) is None
    assert rows[0]["score"] is None
    assert rows[1] == {"code": "2222", "score": 7.0, "reason": "理由"}
    assert apply_run_results(rows, None) is None


def test_trust_price_rejects_non_finite():
    base = dict(fund_name="F", broker="B", units=1,
                base_price_yen=100.0, avg_acquisition_amount_yen=90.0)
    assert InvestmentTrustIn(**base).base_price_yen == 100.0
    for value in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError):
            InvestmentTrustIn(**{**base, "base_price_yen": value})
        with pytest.raises(ValidationError):
            InvestmentTrustIn(
                **{**base, "avg_acquisition_amount_yen": value})


def test_lifespan_cancels_tasks_on_early_exit(monkeypatch):
    """yield の内側で例外が出ても、後片付け（タスク取消）が走る。"""
    cancelled = []

    class FakeConn:
        def commit(self):
            pass

    def fake_db_ctx():
        return _FakeDbContext()

    class _FakeDbContext:
        def __enter__(self):
            return FakeConn()

        def __exit__(self, *exc):
            return False

    async def fake_scheduler(db=None, lock=None):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append("scheduler")
            raise

    async def fake_watcher(db=None):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append("watcher")
            raise

    monkeypatch.setattr(main, "db", fake_db_ctx)
    monkeypatch.setattr(
        main, "initialize_database", lambda conn: (0, 0))
    monkeypatch.setattr(
        main, "app_config",
        lambda conn: {"log_retention_days": 30,
                      "otel_enabled": False, "otel_endpoint": ""})
    monkeypatch.setattr(main, "prune_app_logs", lambda conn, days: None)
    monkeypatch.setattr(main, "configure_otlp", lambda *a: None)
    monkeypatch.setattr(main, "emit_event", lambda *a: None)
    monkeypatch.setattr(main.fetch_service, "scheduler", fake_scheduler)
    monkeypatch.setattr(main, "quotation_watcher", fake_watcher)
    monkeypatch.delenv("SCHEDULER_DISABLED", raising=False)
    monkeypatch.delenv("QUOTATION_WATCHER_DISABLED", raising=False)

    async def run():
        with pytest.raises(RuntimeError):
            async with main.lifespan(main.app):
                await asyncio.sleep(0)
                raise RuntimeError("early exit")
        # 取消がタスクへ届くまで少し待つ。判定はループを閉じる前に
        # 行う（閉じるときの取消を拾うと後片付けの有無を見分けられない）
        for _ in range(50):
            if len(cancelled) == 2:
                break
            await asyncio.sleep(0.01)
        assert sorted(cancelled) == ["scheduler", "watcher"]

    asyncio.run(run())


def _embedded_json(body, const_name):
    marker = f"const {const_name} = "
    start = body.index(marker) + len(marker)
    value, _ = json.JSONDecoder().raw_decode(body[start:])
    return value


def test_summary_chart_data_uses_tojson_not_safe():
    # 自動エスケープ無効化（|safe）と自作のエスケープ処理を残さず、
    # 標準の tojson で埋め込む（Issue #803、ろじさん決定）。
    root = Path(__file__).resolve().parent.parent
    template = (root / "web/app/templates/summary.html").read_text()
    assert "|safe" not in template
    for const_name in (
            "INDUSTRY_LABELS", "INDUSTRY_SEGMENTS", "INDUSTRY_TOTALS"):
        line = next(
            ln for ln in template.splitlines() if const_name in ln)
        assert "|tojson" in line, line
    route = (root / "web/app/routes/pages/summary.py").read_text()
    assert "_script_json" not in route


def test_summary_chart_data_round_trips_dangerous_name(client, db):
    # 銘柄名に script 終了タグ等が入っても、埋め込んだ JSON が
    # そのままの値として読め、タグを閉じないこと（見え方不変）。
    name = "危険</script><b>&'銘柄"
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES ('9999', %s, '東証', '銀行業')",
        (name,),
    )
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('9999', '特定', 500, 100)"
    )
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('9999', CURRENT_DATE, 1000, 1000)"
    )
    db.commit()

    r = client.get("/summary")
    assert r.status_code == 200, r.status_code
    labels = _embedded_json(r.text, "INDUSTRY_LABELS")
    segments = _embedded_json(r.text, "INDUSTRY_SEGMENTS")
    totals = _embedded_json(r.text, "INDUSTRY_TOTALS")
    assert labels == ["銀行業 1銘柄 100.0%"]
    assert [seg["name"] for seg in segments] == [name]
    assert totals == [100000.0]
    # 生の </script> が値の中に現れない（埋め込み行で確認する）
    seg_line = next(
        ln for ln in r.text.splitlines() if "INDUSTRY_SEGMENTS" in ln)
    assert "</script>" not in seg_line
