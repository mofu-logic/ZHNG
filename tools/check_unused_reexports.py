#!/usr/bin/env python3
"""未使用のファサード再エクスポートを検出する（Issue #602）。

過去に未使用の再エクスポートを212件削除して0件にした状態を、
文章のルールではなく CI の機械的なチェックで保つ。

「再エクスポート」とは、意図的な再公開として書かれた
``web/app`` 配下モジュールのトップレベル import を指す:
``from X import name as name``、``import x as x``、
``# noqa: F401`` 付き import。素の未使用 import は ruff（F401）
の担当なのでここでは扱わない。

次のいずれかなら未使用ではない:
- モジュール内で使っている
- ``__all__``（文字列リテラルの list／tuple）に載っている
  （現在の呼び出し側が無くても、明示された公開面として通る）
- 他モジュール（``web/app``・``tests``・``tests_e2e``）が
  ``from app.mod import name``、モジュール属性
  （``alias.name``）、文字列参照
  （``monkeypatch.setattr("app.mod.name", ...)`` や
  ``getattr(alias, "name")``）で使っている

再エクスポートの連鎖（services -> core.benefits -> 実体）では、
中間の再エクスポート自体が使われていなければ、その先への
import だけでは「使われている」と数えない。最後の利用が消えた
ときに連鎖全体を一度に指摘するためである。

あわせて、``__all__`` に実在しないトップレベル名が残っている
（消えた名前の残骸）場合も失敗する。

使い方: check_unused_reexports.py [ROOT]
  ROOT はリポジトリルート（既定はカレントディレクトリ）。
  違反があれば直し方付きで列挙して終了コード1、無ければ0、
  検査自体を実行できなければ2。
"""
import argparse
import ast
import sys
from dataclasses import dataclass, field
from pathlib import Path

# getattr 系の第2引数の文字列は属性名の参照として数える。
_ATTR_REF_FUNCS = frozenset({"getattr", "setattr", "hasattr", "delattr"})

_FIX_GUIDANCE = (
    "直し方: 再エクスポートを削除するか、公開面として"
    "モジュールの __all__ に載せること。"
)


@dataclass
class ModuleInfo:
    name: str
    bound: set = field(default_factory=set)
    all_names: list = field(default_factory=list)
    reexports: list = field(default_factory=list)
    used_inside: set = field(default_factory=set)


def _module_name(web_dir, path):
    parts = list(path.relative_to(web_dir).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _target_names(target):
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        names = set()
        for elt in target.elts:
            names.update(_target_names(elt))
        return names
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return set()


def _bound_names(statements):
    """モジュール直下で束縛される名前（if／try 等の中も含む）。"""
    bound = set()
    for node in statements:
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            bound.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                bound.update(_target_names(target))
        elif isinstance(node, ast.AnnAssign):
            bound.update(_target_names(node.target))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bound.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    bound.add(alias.asname or alias.name)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            bound.update(_target_names(node.target))
            bound.update(_bound_names(node.body))
            bound.update(_bound_names(node.orelse))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    bound.update(_target_names(item.optional_vars))
            bound.update(_bound_names(node.body))
        elif isinstance(node, (ast.If, ast.While)):
            bound.update(_bound_names(node.body))
            bound.update(_bound_names(node.orelse))
        elif isinstance(node, ast.Try):
            bound.update(_bound_names(node.body))
            for handler in node.handlers:
                if handler.name:
                    bound.add(handler.name)
                bound.update(_bound_names(handler.body))
            bound.update(_bound_names(node.orelse))
            bound.update(_bound_names(node.finalbody))
    return bound


def _literal_str_list(node):
    try:
        value = ast.literal_eval(node)
    except (ValueError, SyntaxError):
        return None
    if isinstance(value, (list, tuple)) and all(
        isinstance(item, str) for item in value
    ):
        return list(value)
    return None


def _is_noqa_f401(lines, node):
    first = lines[node.lineno - 1]
    last = lines[(node.end_lineno or node.lineno) - 1]
    return "noqa: F401" in first or "noqa: F401" in last


def _parse_candidate(name, path):
    text = path.read_text()
    lines = text.splitlines()
    tree = ast.parse(text)
    info = ModuleInfo(name=name)
    info.bound = _bound_names(tree.body)
    info.used_inside = {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in node.targets
        ):
            info.all_names = _literal_str_list(node.value) or []
        elif (
            isinstance(node, ast.AugAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "__all__"
        ):
            info.all_names += _literal_str_list(node.value) or []
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname and alias.asname == alias.name:
                    info.reexports.append(alias.asname)
        elif isinstance(node, ast.ImportFrom):
            noqa = _is_noqa_f401(lines, node)
            for alias in node.names:
                if alias.name == "*":
                    continue
                if alias.asname == alias.name or noqa:
                    info.reexports.append(alias.asname or alias.name)
    # 順序を保って重複を除く。
    info.reexports = list(dict.fromkeys(info.reexports))
    return info


def _resolve_from(package, level, module):
    """相対 import を絶対モジュール名へ。解決できなければ None。"""
    if level == 0:
        return module
    if package is None:
        return None
    parts = package.split(".") if package else []
    if level - 1 > len(parts):
        return None
    base = parts[: len(parts) - (level - 1)]
    if module:
        base = base + module.split(".")
    return ".".join(base) or None


def _dotted_chain(node):
    """属性参照を [根の名前, 属性, ...] に。根が名前でなければ None。"""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return list(reversed(parts))


def _resolve_chain(chain, aliases):
    """最長一致するモジュール別名と、残りの属性列を返す。"""
    for end in range(len(chain), 0, -1):
        module = aliases.get(".".join(chain[:end]))
        if module is not None:
            return module, chain[end:]
    return None, chain


class _ConsumerScan:
    """利用側ファイル群から、再エクスポートの利用を集める。"""

    def __init__(self, candidates):
        self.candidates = candidates
        self.direct = set()
        # (対象モジュール, 名前, 経由モジュール, 経由名):
        # 経由側の再エクスポートが使われて初めて利用と数える。
        self.conditional = []
        self._dotted = {
            f"{module}.{name}": (module, name)
            for module, info in candidates.items()
            for name in info.reexports
        }

    def scan(self, path, package, own_module):
        tree = ast.parse(path.read_text())
        aliases = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self._scan_import(node, aliases)
            elif isinstance(node, ast.ImportFrom):
                self._scan_import_from(
                    node, package, own_module, aliases
                )
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                chain = _dotted_chain(node)
                if chain:
                    module, rest = _resolve_chain(chain, aliases)
                    if module is not None and rest:
                        self.direct.add((module, rest[0]))
            elif isinstance(node, ast.Call):
                self._scan_attr_ref_call(node, aliases)
            elif isinstance(node, ast.Constant) and isinstance(
                node.value, str
            ):
                hit = self._dotted.get(node.value)
                if hit is not None:
                    self.direct.add(hit)

    def _scan_import(self, node, aliases):
        for alias in node.names:
            if alias.asname:
                aliases[alias.asname] = alias.name
            else:
                parts = alias.name.split(".")
                for end in range(1, len(parts) + 1):
                    prefix = ".".join(parts[:end])
                    aliases[prefix] = prefix

    def _scan_import_from(self, node, package, own_module, aliases):
        module = _resolve_from(package, node.level, node.module)
        if module is None:
            return
        own = self.candidates.get(own_module) if own_module else None
        for alias in node.names:
            if alias.name == "*":
                info = self.candidates.get(module)
                if info is not None:
                    for name in info.reexports:
                        self.direct.add((module, name))
                continue
            local = alias.asname or alias.name
            aliases[local] = f"{module}.{alias.name}"
            # 自モジュールが同名を再エクスポートしていて、自分では
            # 使わず __all__ にも無い場合は、連鎖の途中として扱う。
            if (
                own is not None
                and local == alias.name
                and local in own.reexports
                and local not in own.used_inside
                and local not in own.all_names
                and module != own_module
            ):
                self.conditional.append(
                    (module, alias.name, own_module, local)
                )
            else:
                self.direct.add((module, alias.name))

    def _scan_attr_ref_call(self, node, aliases):
        func = node.func
        if isinstance(func, ast.Name):
            func_name = func.id
        elif isinstance(func, ast.Attribute):
            func_name = func.attr
        else:
            return
        if func_name not in _ATTR_REF_FUNCS or len(node.args) < 2:
            return
        chain = _dotted_chain(node.args[0])
        name_arg = node.args[1]
        if not chain or not (
            isinstance(name_arg, ast.Constant)
            and isinstance(name_arg.value, str)
        ):
            return
        module, rest = _resolve_chain(chain, aliases)
        if module is not None and not rest:
            self.direct.add((module, name_arg.value))


def _used_reexports(candidates, scan):
    used = set(scan.direct)
    for module, info in candidates.items():
        for name in info.reexports:
            if name in info.used_inside or name in info.all_names:
                used.add((module, name))
    changed = True
    while changed:
        changed = False
        for module, name, via_module, via_name in scan.conditional:
            if (via_module, via_name) in used and (
                module,
                name,
            ) not in used:
                used.add((module, name))
                changed = True
    return used


def find_violations(root):
    """(違反文の一覧, 検査した再エクスポート件数) を返す。"""
    web_dir = root / "web"
    app_dir = web_dir / "app"
    if not app_dir.is_dir():
        raise ValueError(f"検査対象がありません: {app_dir}")
    candidates = {}
    for path in sorted(app_dir.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        name = _module_name(web_dir, path)
        candidates[name] = _parse_candidate(name, path)

    scan = _ConsumerScan(candidates)
    consumer_dirs = [app_dir, root / "tests", root / "tests_e2e"]
    for base in consumer_dirs:
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            if base == app_dir:
                own_module = _module_name(web_dir, path)
                package = (
                    own_module
                    if path.name == "__init__.py"
                    else own_module.rpartition(".")[0]
                )
            else:
                own_module = None
                package = None
            scan.scan(path, package, own_module)

    used = _used_reexports(candidates, scan)
    violations = []
    checked = 0
    for module in sorted(candidates):
        info = candidates[module]
        for name in info.all_names:
            if name not in info.bound:
                violations.append(
                    f"{module}.__all__: 実在しない名前 \"{name}\" が"
                    "載っています。直し方: __all__ から外すか、"
                    "名前の実体を戻すこと。"
                )
        for name in info.reexports:
            checked += 1
            if (module, name) not in used:
                violations.append(
                    f"{module}.{name}: 未使用の再エクスポートです。"
                    f"{_FIX_GUIDANCE}"
                )
    return violations, checked


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="未使用のファサード再エクスポートを検査する"
    )
    parser.add_argument(
        "root",
        nargs="?",
        default=".",
        help="リポジトリルート（既定はカレントディレクトリ）",
    )
    args = parser.parse_args(argv)
    try:
        violations, checked = find_violations(Path(args.root))
    except (ValueError, SyntaxError, OSError) as exc:
        print(
            f"未使用再エクスポートチェックを実行できません: {exc}",
            file=sys.stderr,
        )
        return 2
    if violations:
        print(
            "未使用再エクスポートチェックに失敗しました:",
            file=sys.stderr,
        )
        for violation in violations:
            print(f"- {violation}", file=sys.stderr)
        return 1
    print(f"未使用再エクスポートチェック合格: {checked} 件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
