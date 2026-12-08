"""注文追加ダイアログの「注文日」初期値（JSTの現在日）のテスト。

仕様（合意済み）:
- 注文と株式イベント画面（/orders-and-stock-events）の「買い注文を
  追加」「売り注文を追加」ダイアログで、「注文日」
  （name="order_start_date"）の初期値は、画面を表示した時点の
  現在日（JST基準、サーバ側で決定）になる。
- 対象は order_start_date のみ。約定日（name="executed_date"）など
  他の日付項目の初期値は変えない（空のまま）。

時刻の固定は tests/conftest.py の freeze_fetch_time と
tests/test_candidates_judgment_240.py の _freeze_candidate_clocks の
流儀（FrozenDateTime で now を差し替える）に倣う。実装がどの
モジュールの datetime を使うかは未定のため、画面ルート
（app.routes.pages.orders）が辿る経路上のモジュール群に対して
まとめて差し替える（属性が無いモジュールにも raising=False で
用意しておき、実装側が後から参照を足しても効くようにする）。

固定時刻は 2026-11-25 00:30 JST とする。この時刻は UTC では
2026-11-24 15:30 であり、JST の日付と UTC の日付がずれるため、
「ブラウザ／UTC ではなく JST の今日」が初期値になることを
検証できる。
"""
import importlib
import re
from datetime import date, datetime

from app.config import JST

PAGE = "/orders-and-stock-events"

FROZEN_MOMENT = datetime(2026, 11, 25, 0, 30, tzinfo=JST)
EXPECTED_TODAY = "2026-11-25"


def _freeze_orders_clocks(monkeypatch):
    """注文画面の経路上のモジュールの datetime / date を固定する。"""

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return FROZEN_MOMENT.replace(tzinfo=None)
            return FROZEN_MOMENT.astimezone(tz)

        @classmethod
        def today(cls):
            return FROZEN_MOMENT.replace(tzinfo=None)

    class FrozenDate(date):
        @classmethod
        def today(cls):
            return FROZEN_MOMENT.date()

    module_names = [
        "app.routes.pages.orders",
        "app.routes.pages.common",
        "app.routes.pages",
        "app.main",
        "app.services",
        "app.templating",
        "app.config",
        "app.core.trades",
        "app.core.judgments",
        "app.core.candidates",
        "app.core.benefits",
        "app.core.linkage",
    ]
    for name in module_names:
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        monkeypatch.setattr(module, "datetime", FrozenDateTime,
                            raising=False)
        monkeypatch.setattr(module, "date", FrozenDate, raising=False)


def _page(client):
    r = client.get(PAGE)
    assert r.status_code == 200, r.text[:400]
    return r.text


def _form_block(page, form_id):
    m = re.search(
        rf'<form[^>]*id="{form_id}"[^>]*>(.*?)</form>', page, re.S
    )
    assert m, form_id
    return m.group(1)


def _input_attrs(page, form_id, input_name):
    """フォーム内の name 指定 input の属性 dict を返す。"""
    block = _form_block(page, form_id)
    m = re.search(
        rf'<input[^>]*\bname="{input_name}"[^>]*>', block, re.S
    )
    assert m, f"input name={input_name!r} not found in {form_id!r}"
    return dict(re.findall(r'([\w-]+)="([^"]*)"', m.group(0)))


def test_buy_add_dialog_order_start_date_defaults_to_today_jst(
        client, db, monkeypatch):
    _freeze_orders_clocks(monkeypatch)
    attrs = _input_attrs(_page(client), "buy-form", "order_start_date")
    assert attrs.get("value") == EXPECTED_TODAY, attrs


def test_sell_add_dialog_order_start_date_defaults_to_today_jst(
        client, db, monkeypatch):
    _freeze_orders_clocks(monkeypatch)
    attrs = _input_attrs(_page(client), "sell-form", "order_start_date")
    assert attrs.get("value") == EXPECTED_TODAY, attrs


def test_add_dialogs_executed_date_stays_empty(client, db, monkeypatch):
    """対象外の約定日は初期値を入れない（従来どおり空）。"""
    _freeze_orders_clocks(monkeypatch)
    page = _page(client)
    for form_id in ("buy-form", "sell-form"):
        attrs = _input_attrs(page, form_id, "executed_date")
        assert attrs.get("value") in (None, ""), (form_id, attrs)
