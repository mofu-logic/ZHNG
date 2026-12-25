"""内部チューニング値の読み込み（Issue #740）。

値の正は同梱の tuning.toml だけに置き、コード側に既定値の写しを
持たない。起動時（このモジュールの import 時）に1回だけ読み、
欠落・未知キー・不正値は黙って別の値で動かさずエラーで止める。
同梱ファイルの欠落・誤記はパッケージング／編集の誤りであり、
フォールバックで隠すと「設定したつもりで効いていない」状態に
なるためである。

web と analysis-index は同じイメージのため、両サービスで同じ
ファイルを共有する。page-renderer／pdf-converter は別イメージで、
その内部値は対象外（web 側から呼ぶ際のタイムアウトは対象）。
"""

import tomllib
from dataclasses import dataclass
from pathlib import Path

TUNING_PATH = Path(__file__).with_name("tuning.toml")

# キーの型。"seconds" は正の数、"delay_seconds" は0以上の数、
# "count" は1以上の整数。ここに無いセクション・キーは未知として
# 弾く（誤記で値が効かないまま動くのを防ぐ）。
_SPEC = {
    "web_search": {
        "timeout_seconds": "seconds",
        "max_attempts": "count",
        "retry_delay_seconds": "delay_seconds",
        "max_results": "count",
    },
    "web_fetch": {"timeout_seconds": "seconds"},
    "page_renderer": {"timeout_seconds": "seconds"},
    "pdf_converter": {"timeout_seconds": "seconds"},
    "jgb_yield": {"timeout_seconds": "seconds"},
    "ai_context": {"fetch_timeout_seconds": "seconds"},
    "edinet_financials": {
        "poll_timeout_seconds": "seconds",
        "poll_interval_seconds": "seconds",
    },
    "ai_connection": {"model_list_timeout_seconds": "seconds"},
    "quotations": {
        "crawl_timeout_seconds": "seconds",
        "convert_timeout_seconds": "seconds",
        "max_crawl_attempts": "count",
    },
    "trading_calendar": {"timeout_seconds": "seconds"},
    "edinet_index": {"timeout_seconds": "seconds"},
    "edinet_financial_jobs": {"timeout_seconds": "seconds"},
    "jquants": {
        "summary_timeout_seconds": "seconds",
        "daily_bars_timeout_seconds": "seconds",
        "master_timeout_seconds": "seconds",
        "failure_retry_seconds": "delay_seconds",
        "skipped_retry_seconds": "delay_seconds",
        "backfill_poll_seconds": "seconds",
    },
    "fetch_scheduler": {
        "batch_retry_delay_seconds": "delay_seconds",
        "poll_interval_seconds": "seconds",
        "error_retry_delay_seconds": "delay_seconds",
    },
    "analysis_index": {"restart_delay_seconds": "delay_seconds"},
}


@dataclass(frozen=True)
class _Section:
    """1セクション分の値。属性名は tuning.toml のキーそのまま。"""

    def __init__(self, values):
        for key, value in values.items():
            object.__setattr__(self, key, value)


@dataclass(frozen=True)
class Tuning:
    web_search: _Section
    web_fetch: _Section
    page_renderer: _Section
    pdf_converter: _Section
    jgb_yield: _Section
    ai_context: _Section
    edinet_financials: _Section
    ai_connection: _Section
    quotations: _Section
    trading_calendar: _Section
    edinet_index: _Section
    edinet_financial_jobs: _Section
    jquants: _Section
    fetch_scheduler: _Section
    analysis_index: _Section


def _validate_value(path, section, key, kind, value):
    where = f"{path} の [{section}] {key}"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where} は数値でなければなりません: {value!r}")
    if kind == "count":
        if not isinstance(value, int) or value < 1:
            raise ValueError(f"{where} は1以上の整数でなければなりません: {value!r}")
    elif kind == "seconds":
        if value <= 0:
            raise ValueError(f"{where} は正の数でなければなりません: {value!r}")
    elif value < 0:
        raise ValueError(f"{where} は0以上の数でなければなりません: {value!r}")
    return value


def load_tuning(path=None):
    """tuning.toml を読み、検証して Tuning を返す。不正なら ValueError。"""
    path = Path(path) if path is not None else TUNING_PATH
    try:
        with path.open("rb") as f:
            raw = tomllib.load(f)
    except FileNotFoundError:
        raise ValueError(f"チューニング設定ファイルがありません: {path}") from None
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"チューニング設定ファイルの形式が不正です: {path}: {e}") from e
    unknown_sections = sorted(set(raw) - set(_SPEC))
    if unknown_sections:
        raise ValueError(
            f"{path} に未知のセクションがあります: {unknown_sections}")
    sections = {}
    for section, keys in _SPEC.items():
        values = raw.get(section)
        if not isinstance(values, dict):
            raise ValueError(f"{path} に [{section}] がありません")
        unknown = sorted(set(values) - set(keys))
        if unknown:
            raise ValueError(
                f"{path} の [{section}] に未知のキーがあります: {unknown}")
        missing = sorted(set(keys) - set(values))
        if missing:
            raise ValueError(
                f"{path} の [{section}] にキーがありません: {missing}")
        sections[section] = _Section({
            key: _validate_value(path, section, key, kind, values[key])
            for key, kind in keys.items()
        })
    return Tuning(**sections)


TUNING = load_tuning()
