"""Issue #740: 内部チューニング値の設定ファイル。

仕様:
1. 取得まわりの運用値は web/app/tuning.toml が唯一の正で、
   起動時（import 時）に1回だけ読む。
2. web_search のタイムアウトは15秒（検索専用）、web_fetch は30秒。
   それ以外の値は移行前の現行値のまま（挙動不変）。
3. ファイル欠落・キー欠落・未知キー・不正値は黙って別の値で
   動かさず、読み込み時にエラーで止める。
"""

import pytest

import app.core.ai_tools as ai_tools
from app.tuning import TUNING, load_tuning


def test_shipped_tuning_values():
    # 意図した挙動変更は web_search 30→15秒のみ。
    assert TUNING.web_search.timeout_seconds == 15
    assert TUNING.web_search.max_attempts == 2
    assert TUNING.web_search.retry_delay_seconds == 5
    assert TUNING.web_search.max_results == 8
    assert TUNING.web_fetch.timeout_seconds == 30
    # 以下は現行値のまま移したもの。
    assert TUNING.page_renderer.timeout_seconds == 45
    assert TUNING.pdf_converter.timeout_seconds == 60
    assert TUNING.jgb_yield.timeout_seconds == 30
    assert TUNING.ai_context.fetch_timeout_seconds == 10
    assert TUNING.edinet_financials.poll_timeout_seconds == 45
    assert TUNING.edinet_financials.poll_interval_seconds == 1
    assert TUNING.ai_connection.model_list_timeout_seconds == 10
    assert TUNING.quotations.crawl_timeout_seconds == 60
    assert TUNING.quotations.convert_timeout_seconds == 120
    assert TUNING.quotations.max_crawl_attempts == 3
    assert TUNING.trading_calendar.timeout_seconds == 25
    assert TUNING.edinet_index.timeout_seconds == 25
    assert TUNING.edinet_financial_jobs.timeout_seconds == 60
    assert TUNING.edinet_issuer_documents.failure_retry_seconds == 86400
    assert TUNING.jquants.summary_timeout_seconds == 25
    assert TUNING.jquants.daily_bars_timeout_seconds == 60
    assert TUNING.jquants.master_timeout_seconds == 60
    assert TUNING.jquants.failure_retry_seconds == 1800
    assert TUNING.jquants.skipped_retry_seconds == 3600
    assert TUNING.jquants.backfill_poll_seconds == 10
    assert TUNING.fetch_scheduler.batch_retry_delay_seconds == 1800
    assert TUNING.fetch_scheduler.poll_interval_seconds == 60
    assert TUNING.fetch_scheduler.error_retry_delay_seconds == 60
    assert TUNING.analysis_index.restart_delay_seconds == 60


def test_web_search_uses_search_timeout_not_fetch_timeout(monkeypatch):
    seen = {}

    class FakeDDGS:
        def __init__(self, *args, **kwargs):
            seen.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def text(self, query, *args, **kwargs):
            return [{"title": "結果740", "href": "https://example.test/740",
                     "body": "本文740"}]

    monkeypatch.setattr(ai_tools, "DDGS", FakeDDGS)
    ai_tools.web_search("検索クエリマーカー740")
    assert seen["timeout"] == 15
    assert ai_tools.SEARCH_TIMEOUT_SECONDS == 15
    assert ai_tools.FETCH_TIMEOUT_SECONDS == 30


def _write(tmp_path, text):
    path = tmp_path / "tuning.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _valid_text():
    from app.tuning import TUNING_PATH
    return TUNING_PATH.read_text(encoding="utf-8")


def test_missing_file_fails(tmp_path):
    with pytest.raises((OSError, ValueError)):
        load_tuning(tmp_path / "nope.toml")


def test_missing_key_fails(tmp_path):
    text = _valid_text().replace("timeout_seconds = 15\n", "", 1)
    with pytest.raises(ValueError):
        load_tuning(_write(tmp_path, text))


def test_unknown_key_fails(tmp_path):
    text = _valid_text() + "\n[unknown_section]\nfoo = 1\n"
    with pytest.raises(ValueError):
        load_tuning(_write(tmp_path, text))


@pytest.mark.parametrize("bad", ["0", "-1", '"10"', "true"])
def test_invalid_value_fails(tmp_path, bad):
    text = _valid_text().replace(
        "timeout_seconds = 15", f"timeout_seconds = {bad}", 1)
    with pytest.raises(ValueError):
        load_tuning(_write(tmp_path, text))


def test_non_integer_attempts_fails(tmp_path):
    text = _valid_text().replace("max_attempts = 2", "max_attempts = 2.5")
    with pytest.raises(ValueError):
        load_tuning(_write(tmp_path, text))


def test_broken_toml_fails(tmp_path):
    with pytest.raises(ValueError):
        load_tuning(_write(tmp_path, "[web_search\n"))
