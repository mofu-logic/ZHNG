"""メンテナンス第3回（#441）: 固定文言の定数連動。

設定値の表示・選択肢は定数を正とし、テンプレートや別モジュールに
リテラルを複写しない。描画結果が定数と一致することを固定する。
"""

import re

from app.config import TRADE_STATUSES
from app.core.ai_settings import (
    DEFAULT_TIMEOUT_SECONDS,
    TIMEOUT_SECONDS_MAX,
    TIMEOUT_SECONDS_MIN,
)
from app.settings import DEFAULT_TAX_RATE, settings_view


def test_settings_page_timeout_uses_constants(client, db):
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200
    m = re.search(
        r'name="timeout_seconds" min="(\d+)" max="(\d+)"'
        r' step="1" value="(\d+)"',
        r.text,
    )
    assert m, "タイムアウト入力欄が見つかりません"
    assert (int(m.group(1)), int(m.group(2)), int(m.group(3))) == (
        TIMEOUT_SECONDS_MIN, TIMEOUT_SECONDS_MAX, DEFAULT_TIMEOUT_SECONDS)
    assert f"{TIMEOUT_SECONDS_MIN}〜{TIMEOUT_SECONDS_MAX}秒" in r.text


def test_orders_status_options_use_trade_statuses(client, db):
    r = client.get("/orders-and-stock-events")
    assert r.status_code == 200
    selects = re.findall(
        r'<select name="status">(.*?)</select>', r.text, re.S)
    assert len(selects) == 2
    for options_html in selects:
        options = re.findall(r"<option>([^<]+)</option>", options_html)
        assert options == list(TRADE_STATUSES)


def test_tax_rate_default_is_single_source():
    # 設定が無いときの税率は DEFAULT_TAX_RATE を引く。
    view = settings_view({})
    assert view["tax_rate_pct"] == DEFAULT_TAX_RATE * 100
