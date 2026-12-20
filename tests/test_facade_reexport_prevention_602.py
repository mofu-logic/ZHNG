"""ファサード再エクスポートの再発防止（Issue #602）のテスト。

過去に未使用の再エクスポートを212件削除して0件にした状態を、
文章のルールではなく機械的なチェックで保つための仕様:

- 主要モジュール（再エクスポートを持つファサード的モジュールと
  入口モジュール）は ``__all__`` で公開面を明示する。再エクスポート
  しているのにモジュール内で使っていない名前は、公開面として
  ``__all__`` に載っていること。``__all__`` の項目は実在する
  トップレベル名であること（消えた名前の残骸を残さない）。
- ``tools/check_unused_reexports.py [ROOT]`` が、未使用の
  再エクスポートを検出して失敗する（終了コード1）。ROOT は
  リポジトリルート（既定はカレントディレクトリ）で、検査対象は
  ``ROOT/web/app`` 配下、利用側として ``ROOT/web/app``・
  ``ROOT/tests``・``ROOT/tests_e2e``（存在するもの）を見る。
  違反が無ければ終了コード0。違反メッセージにはモジュール名・
  名前・直し方（再エクスポートの削除、または公開面として
  ``__all__`` へ載せること）を含める。
- 「再エクスポート」とは、意図的な再公開として書かれた
  トップレベルの import を指す: ``from X import name as name``、
  ``import x as x``、``# noqa: F401`` 付き import。素の未使用
  import は既存の ruff（F401）の担当なのでここでは扱わない。
- 次のいずれかなら未使用ではない: モジュール内で使っている、
  ``__all__`` に載っている、他モジュール（テストを含む）が
  ``from app.mod import name`` / モジュール属性
  （``alias.name``）/ 文字列参照
  （``monkeypatch.setattr("app.mod.name", ...)`` や
  ``getattr(alias, "name")``）で使っている。
- このチェックは CI（.github/workflows/ci.yml）で実行され、
  ルールと強制手段の対応表
  （.agents/skills/pr-pipeline/SKILL.md）にも載る。

画面変更は無い。
"""
import ast
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOL_PATH = REPO_ROOT / "tools" / "check_unused_reexports.py"

# 主要モジュール: 再エクスポートを持つファサード的モジュール
# （services は71件、core/ai_consultation・core/ai_tools・
# core/benefits・core/corrections・edinet_financials・
# edinet_index・fetch_service は分割先への入口、config は
# JST の再公開、routes/pages は _prev_trading_date の再公開）と、
# 入口モジュール（main・analysis_index）。
# quotations/parse と jquants_daily_bars は既に __all__ がある
# 先行例で、同じ物差しで回帰を防ぐ。
MAJOR_MODULES = [
    "web/app/services.py",
    "web/app/main.py",
    "web/app/analysis_index.py",
    "web/app/config.py",
    "web/app/fetch_service.py",
    "web/app/edinet_index.py",
    "web/app/edinet_financials.py",
    "web/app/core/ai_consultation.py",
    "web/app/core/ai_tools.py",
    "web/app/core/ai_consultation_runner.py",
    "web/app/core/ai_edinet_financials.py",
    "web/app/core/benefits.py",
    "web/app/core/corrections.py",
    "web/app/routes/pages/__init__.py",
    "web/app/quotations/parse.py",
    "web/app/jquants_daily_bars.py",
]


def _run_tool(root):
    assert TOOL_PATH.is_file(), f"検査ツールが存在しない: {TOOL_PATH}"
    return subprocess.run(
        [sys.executable, str(TOOL_PATH), str(root)],
        capture_output=True,
        text=True,
    )


def _write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _make_repo(tmp_path, files):
    """web/app を持つ最小のリポジトリ形を作る。"""
    _write(tmp_path, "web/app/__init__.py", "")
    _write(
        tmp_path,
        "web/app/impl.py",
        "used_name = 1\nunused_name = 2\npublic_name = 3\n"
        "_helper = 4\nother_name = 5\n",
    )
    for rel, text in files.items():
        _write(tmp_path, rel, text)
    return tmp_path


# ---------------------------------------------------------- ツール本体


def test_current_repository_has_no_unused_reexports():
    # 現在は未使用0件のはずなので、実リポジトリで緑になること。
    result = _run_tool(REPO_ROOT)
    assert result.returncode == 0, result.stdout + result.stderr


def test_unused_reexport_fails_with_fix_guidance(tmp_path):
    # 過去の実例の再現: 誰も使わない再エクスポートを1件足すと赤。
    root = _make_repo(tmp_path, {
        "web/app/facade.py":
        "from app.impl import unused_name as unused_name\n",
    })
    result = _run_tool(root)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "app.facade" in output
    assert "unused_name" in output
    # 直し方が分かること: 削除するか、公開面として __all__ に載せる。
    assert "__all__" in output


def test_all_unused_reexports_are_reported(tmp_path):
    root = _make_repo(tmp_path, {
        "web/app/facade.py": (
            "from app.impl import unused_name as unused_name\n"
            "from app.impl import other_name as other_name\n"
        ),
    })
    result = _run_tool(root)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "unused_name" in output
    assert "other_name" in output


def test_reexport_used_by_from_import_passes(tmp_path):
    root = _make_repo(tmp_path, {
        "web/app/facade.py":
        "from app.impl import used_name as used_name\n",
        "web/app/consumer.py":
        "from app.facade import used_name\n\nvalue = used_name\n",
    })
    result = _run_tool(root)
    assert result.returncode == 0, result.stdout + result.stderr


def test_reexport_used_via_module_attribute_passes(tmp_path):
    root = _make_repo(tmp_path, {
        "web/app/facade.py": (
            "from app.impl import used_name as used_name\n"
            "from app.impl import other_name as other_name\n"
        ),
        "web/app/consumer.py": (
            "import app.facade\n"
            "from app import facade as facade_alias\n\n"
            "a = app.facade.used_name\n"
            "b = facade_alias.other_name\n"
        ),
    })
    result = _run_tool(root)
    assert result.returncode == 0, result.stdout + result.stderr


def test_reexport_used_only_from_tests_passes(tmp_path):
    # テストが差し替え・参照する境界も利用として数える
    # （既存の再エクスポートの多くはテスト経由で使われている）。
    root = _make_repo(tmp_path, {
        "web/app/facade.py":
        "from app.impl import used_name as used_name\n",
        "tests/test_consumer.py":
        "from app.facade import used_name\n\n"
        "def test_it():\n    assert used_name == 1\n",
    })
    result = _run_tool(root)
    assert result.returncode == 0, result.stdout + result.stderr


def test_reexport_listed_in_all_passes_without_caller(tmp_path):
    # __all__ に載せた名前は、現在の呼び出し側が無くても
    # 明示された公開面として通る。
    root = _make_repo(tmp_path, {
        "web/app/facade.py": (
            "from app.impl import public_name as public_name\n\n"
            '__all__ = ["public_name"]\n'
        ),
    })
    result = _run_tool(root)
    assert result.returncode == 0, result.stdout + result.stderr


def test_internally_used_reexport_passes(tmp_path):
    root = _make_repo(tmp_path, {
        "web/app/facade.py": (
            "from app.impl import used_name as used_name\n\n\n"
            "def current():\n    return used_name\n"
        ),
    })
    result = _run_tool(root)
    assert result.returncode == 0, result.stdout + result.stderr


def test_noqa_f401_unused_reexport_fails(tmp_path):
    # config.JST / routes.pages._prev_trading_date の形。
    root = _make_repo(tmp_path, {
        "web/app/facade.py":
        "from app.impl import unused_name  # noqa: F401\n",
    })
    result = _run_tool(root)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "unused_name" in output


def test_private_unused_reexport_fails(tmp_path):
    root = _make_repo(tmp_path, {
        "web/app/facade.py":
        "from app.impl import _helper as _helper\n",
    })
    result = _run_tool(root)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "_helper" in output


def test_relative_import_unused_reexport_fails(tmp_path):
    root = _make_repo(tmp_path, {
        "web/app/pkg/__init__.py": "",
        "web/app/pkg/impl.py": "unused_name = 2\n",
        "web/app/pkg/facade.py":
        "from .impl import unused_name as unused_name\n",
    })
    result = _run_tool(root)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "unused_name" in output
    assert "app.pkg.facade" in output


def test_string_references_count_as_use(tmp_path):
    # monkeypatch の文字列指定と getattr の文字列指定は、
    # 静的な import・属性参照には現れない利用。
    root = _make_repo(tmp_path, {
        "web/app/facade.py": (
            "from app.impl import used_name as used_name\n"
            "from app.impl import other_name as other_name\n"
        ),
        "tests/test_consumer.py": (
            "from app import facade\n\n\n"
            "def test_it(monkeypatch):\n"
            '    monkeypatch.setattr("app.facade.used_name", 9)\n'
            '    assert getattr(facade, "other_name") == 5\n'
        ),
    })
    result = _run_tool(root)
    assert result.returncode == 0, result.stdout + result.stderr


def test_chain_reexport_used_at_the_end_passes(tmp_path):
    # services -> core.benefits -> benefit_memos のような連鎖。
    root = _make_repo(tmp_path, {
        "web/app/middle.py":
        "from app.impl import used_name as used_name\n",
        "web/app/facade.py":
        "from app.middle import used_name as used_name\n",
        "web/app/consumer.py":
        "from app.facade import used_name\n\nvalue = used_name\n",
    })
    result = _run_tool(root)
    assert result.returncode == 0, result.stdout + result.stderr


def test_stale_all_entry_fails(tmp_path):
    # __all__ に実在しない名前が残っているのも公開面の残骸。
    root = _make_repo(tmp_path, {
        "web/app/facade.py": (
            "def own():\n    return 1\n\n\n"
            '__all__ = ["own", "missing_name"]\n'
        ),
    })
    result = _run_tool(root)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "missing_name" in output


def test_all_entry_for_own_definition_passes(tmp_path):
    root = _make_repo(tmp_path, {
        "web/app/facade.py": (
            "def own():\n    return 1\n\n\n"
            '__all__ = ["own"]\n'
        ),
    })
    result = _run_tool(root)
    assert result.returncode == 0, result.stdout + result.stderr


# ------------------------------------------------- 主要モジュールの公開面


def _module_surface(path):
    """( __all__ の項目 or None, トップレベル名, 再エクスポート名,
    モジュール内で使う名前 ) を静的に読む。import はしない
    （main 等は import 時に副作用を持つため）。"""
    text = path.read_text()
    lines = text.splitlines()
    tree = ast.parse(text)
    all_names = None
    bound = set()
    reexports = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__all__"
            for t in node.targets
        ):
            value = ast.literal_eval(node.value)
            assert isinstance(value, (list, tuple)), path
            assert all(isinstance(v, str) for v in value), path
            all_names = list(value)
            bound.add("__all__")
        elif isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            bound.add(node.name)
        elif isinstance(node, ast.Assign):
            bound.update(
                t.id for t in node.targets if isinstance(t, ast.Name)
            )
        elif isinstance(node, ast.AnnAssign) and isinstance(
            node.target, ast.Name
        ):
            bound.add(node.target.id)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                bound.add(local)
                if alias.asname and alias.asname == alias.name:
                    reexports.add(local)
        elif isinstance(node, ast.ImportFrom):
            noqa = "noqa: F401" in lines[node.lineno - 1]
            for alias in node.names:
                local = alias.asname or alias.name
                bound.add(local)
                if alias.asname == alias.name or noqa:
                    reexports.add(local)
    used_inside = {
        n.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
    }
    return all_names, bound, reexports, used_inside


@pytest.mark.parametrize("rel", MAJOR_MODULES)
def test_major_module_declares_public_surface(rel):
    path = REPO_ROOT / rel
    all_names, bound, reexports, used_inside = _module_surface(path)
    assert all_names is not None, f"{rel} に __all__ が無い"
    assert len(all_names) == len(set(all_names)), (
        f"{rel} の __all__ に重複がある: {all_names}"
    )
    stale = [name for name in all_names if name not in bound]
    assert stale == [], f"{rel} の __all__ に実在しない名前: {stale}"
    # 再エクスポートしていて自分では使わない名前は、公開面として
    # __all__ に明示されていること（黙って再公開しない）。
    undeclared = sorted(
        name
        for name in reexports
        if name not in used_inside and name not in all_names
    )
    assert undeclared == [], (
        f"{rel} で __all__ に無い再エクスポート: {undeclared}"
    )


def test_main_public_surface_includes_app():
    # uvicorn 等が app.main:app で触る入口は公開面に含める。
    all_names, _bound, _reexports, _used = _module_surface(
        REPO_ROOT / "web/app/main.py"
    )
    assert all_names is not None and "app" in all_names


# ------------------------------------------------------------ CI への組込


def test_check_runs_in_ci():
    ci = (REPO_ROOT / ".github/workflows/ci.yml").read_text()
    assert "check_unused_reexports.py" in ci


def test_check_is_registered_in_rule_enforcement_table():
    skill = (
        REPO_ROOT / ".agents/skills/pr-pipeline/SKILL.md"
    ).read_text()
    assert "check_unused_reexports" in skill
