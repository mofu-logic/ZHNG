"""Issue #971: デッドコード小件の削除契約（#959 の棚卸し由来）。

- 未参照関数 sale_profit._derived_avg_before_event は削除する。
- 効いていない CSS セレクタ .kpi-card-move-head は削除する
  （見出しセルにクラスが無く、削除しても見え方は変わらない）。
  隣の .kpi-card-display-head の幅指定は残す。
- テストだけが使う関数5件は削除せず残す（残す理由は各定義に明示）。
"""
from pathlib import Path

from app.core import ai_consultation, ai_ir_check, derivation, sale_profit
from app import trading_calendar

CSS = (Path(__file__).resolve().parents[1]
       / "web" / "app" / "static" / "app.css").read_text()


def test_unreferenced_derived_avg_helper_is_removed():
    assert not hasattr(sale_profit, "_derived_avg_before_event")


def test_ineffective_kpi_card_move_head_selector_is_removed():
    assert ".kpi-card-move-head" not in CSS
    assert ".kpi-card-display-head" in CSS


def test_test_only_functions_are_kept():
    assert callable(ai_consultation._call_chat_completions)
    assert callable(ai_ir_check.parse_stage1)
    assert callable(ai_ir_check.check_one_stock)
    assert callable(derivation.rebuild_holdings)
    assert callable(trading_calendar.is_trading_day)
