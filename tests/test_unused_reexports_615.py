"""利用者ゼロの再エクスポート削除（Issue #615）のテスト。

振る舞い不変のリファクタリング。テスト側の参照を実体モジュールへ
寄せたうえで、次の9件の再エクスポートを入口モジュールから削除し、
``__all__`` からも外すことを固定する:

- ``app.edinet_index``: ``ADVISORY_LOCK_KEY``・
  ``DEFAULT_INTERVAL_SECONDS``・``DOCUMENTS_URL``
  （実体は ``app.edinet_index_fetch``）、``next_daily_sync_at``
  （実体は ``app.edinet_index_serve``）
- ``app.edinet_financials``: ``FINANCIAL_LOCK_KEY``
  （実体は ``app.edinet_financial_jobs``）、``extract_main_csv``・
  ``parse_financial_csv``（実体は ``app.edinet_financial_csv``）、
  ``select_target_documents``
  （実体は ``app.edinet_financial_selection``）
- ``app.core.ai_edinet_financials``: ``build_dividend_history``
  （実体は ``app.core.ai_dividend_history``）

既存の振る舞いテストは実体モジュールを直接参照する形へ寄せ済み
なので、新規の振る舞いテストは要らない。本ファイルは削除そのもの
を固定する。CI の ``tools/check_unused_reexports.py`` は
``__all__`` に載っている名前を公開面として通すため、この9件が
残っていても緑になる。だから不在の固定はここで行う。

「再エクスポートが無い」は、入口モジュールの属性として存在せず、
``__all__`` にも載っていないこととする。入口モジュール内部で
使う名前（``edinet_index`` の既定間隔など）は、非公開の別名で
import して属性として残さないこと。実体モジュール側の名前は
残ること（振る舞い不変の錨）。

画面変更は無い。
"""
import importlib

import pytest

# (入口モジュール, 名前, 実体モジュール)
REMOVED_REEXPORTS = [
    ("app.edinet_index", "ADVISORY_LOCK_KEY",
     "app.edinet_index_fetch"),
    ("app.edinet_index", "DEFAULT_INTERVAL_SECONDS",
     "app.edinet_index_fetch"),
    ("app.edinet_index", "DOCUMENTS_URL",
     "app.edinet_index_fetch"),
    ("app.edinet_index", "next_daily_sync_at",
     "app.edinet_index_serve"),
    ("app.edinet_financials", "FINANCIAL_LOCK_KEY",
     "app.edinet_financial_jobs"),
    ("app.edinet_financials", "extract_main_csv",
     "app.edinet_financial_csv"),
    ("app.edinet_financials", "parse_financial_csv",
     "app.edinet_financial_csv"),
    ("app.edinet_financials", "select_target_documents",
     "app.edinet_financial_selection"),
    ("app.core.ai_edinet_financials", "build_dividend_history",
     "app.core.ai_dividend_history"),
]


@pytest.mark.parametrize(
    "facade_name,name,entity_name",
    REMOVED_REEXPORTS,
    ids=[f"{facade}.{name}" for facade, name, _ in REMOVED_REEXPORTS],
)
def test_unused_reexport_is_removed(facade_name, name, entity_name):
    facade = importlib.import_module(facade_name)
    assert not hasattr(facade, name), (
        f"{facade_name}.{name} の再エクスポートが残っています"
        f"（実体は {entity_name}.{name}）")
    assert name not in getattr(facade, "__all__", []), (
        f"{facade_name}.__all__ に {name} が残っています")
    entity = importlib.import_module(entity_name)
    assert hasattr(entity, name), (
        f"実体 {entity_name}.{name} がありません")
