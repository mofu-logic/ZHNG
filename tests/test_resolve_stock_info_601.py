"""銘柄解決の改名と差し替え接点の整理（Issue #601）。

仕様:
- 実体 ``app.stock_resolve.fetch_one_quote`` を、実態（銘柄名・市場・
  業種・価格・指標の解決）に合わせて ``resolve_stock_info`` に改名する。
  旧名は残さない（別名・互換シムなし）。
- ``routes/master.py`` が所有して分割先へ getter で渡す注入を廃止し、
  解決を使う各ルートが実体を直接参照する。
- テストの差し替え接点は実体側 ``app.stock_resolve.resolve_stock_info``
  に寄せる。つまり各ルートは呼び出し時点で実体モジュールの属性を
  引く形（モジュール参照経由）でなければならず、関数を自モジュールへ
  束縛する ``from app.stock_resolve import resolve_stock_info`` では
  実体側の差し替えが効かない。
- ``main.py`` の再エクスポート（テスト接点として残していたもの）を消す。
- 振る舞い（引数・戻り値・例外）は変えない。振る舞い自体は既存の
  解決系テスト（test_stock_resolve_502.py 等、改名に追随した形）が
  担保し、このファイルは改名後の形だけを固定する。DB は不要。

Red / Green の区別（実装前の現行コードに対する結果）:
- 全テストが Red（旧名の存在・getter 注入・再エクスポート・
  束縛 import が現行の形そのもののため）。
"""
import ast
import inspect
from pathlib import Path

from app import main, stock_resolve
from app.routes import (
    holdings,
    master,
    master_benefits,
    master_candidates,
    trades,
)

APP_DIR = Path(__file__).resolve().parents[1] / "web" / "app"

# 銘柄解決を呼び出すルートモジュール。
# master_benefits は #956 で登録入口（POST）が無くなり解決を呼ばない。
_CALLING_ROUTES = (holdings, trades, master_candidates)


def _stock_resolve_imported_names(path):
    """path のファイルが app.stock_resolve から束縛 import する名前。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in (
                "app.stock_resolve", ".stock_resolve"):
            names.update(alias.name for alias in node.names)
    return names


def test_resolve_stock_info_exists_with_unchanged_signature():
    func = getattr(stock_resolve, "resolve_stock_info", None)
    assert func is not None, "app.stock_resolve.resolve_stock_info が無い"
    assert inspect.iscoroutinefunction(func)
    params = inspect.signature(func).parameters
    assert list(params) == ["code", "allow_no_price"]
    assert params["allow_no_price"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["allow_no_price"].default is False


def test_fetch_one_quote_name_is_gone():
    # 実体側に旧名（別名含む）を残さない。
    assert not hasattr(stock_resolve, "fetch_one_quote")
    # アプリコードのどこにも旧名・旧 getter 名が残らない
    # （コメント・docstring 含む。改名の取りこぼし防止）。
    offenders = [
        str(path.relative_to(APP_DIR))
        for path in sorted(APP_DIR.rglob("*.py"))
        if "fetch_one_quote" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_main_and_master_do_not_reexport_resolver():
    # main.py の再エクスポートを消す（__all__ にも載せない）。
    assert "fetch_one_quote" not in getattr(main, "__all__", [])
    assert "resolve_stock_info" not in getattr(main, "__all__", [])
    assert not hasattr(main, "resolve_stock_info")
    # main.py / routes/master.py は解決関数を import して所有しない。
    for path in (APP_DIR / "main.py",
                 APP_DIR / "routes" / "master.py"):
        imported = _stock_resolve_imported_names(path)
        assert "fetch_one_quote" not in imported, path
        assert "resolve_stock_info" not in imported, path
    assert not hasattr(master, "resolve_stock_info")


def test_master_subrouters_have_no_getter_injection():
    # 分割先 router の組み立てに getter 注入が無い。module-level の
    # router でも、引数なし make_router でもよい。
    for module in (master_benefits, master_candidates):
        make_router = getattr(module, "make_router", None)
        if make_router is not None:
            params = inspect.signature(make_router).parameters
            assert list(params) == [], module.__name__
        assert hasattr(module, "router") or make_router is not None
    source = (APP_DIR / "routes" / "master.py").read_text(
        encoding="utf-8")
    assert "get_fetch_one_quote" not in source
    assert "get_resolve_stock_info" not in source


def test_calling_routes_reference_entity_module():
    # 差し替え接点は実体側 app.stock_resolve.resolve_stock_info。
    # 各ルートが実体モジュールへの参照を持ち（呼び出し時点で属性を
    # 引ける形）、解決関数そのものを束縛 import していないこと。
    for module in _CALLING_ROUTES:
        assert stock_resolve in vars(module).values(), module.__name__
        path = Path(inspect.getfile(module))
        imported = _stock_resolve_imported_names(path)
        assert "fetch_one_quote" not in imported, module.__name__
        assert "resolve_stock_info" not in imported, module.__name__
