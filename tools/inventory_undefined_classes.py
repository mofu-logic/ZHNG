#!/usr/bin/env python3
"""未定義クラス等の機械的な棚卸し（Issue #788 束4）。

テンプレートとJSが使うクラス名のうち、app.cssに定義が無いものを
列挙する。CIで落とすためのものではなく、まず結果を出して例外を
決めるための棚卸し。例外として決めたものは下の EXCEPTIONS に
理由付きで載せ、未分類のものだけが新たに判断の要るものとして
残る形にする。

使い方: inventory_undefined_classes.py [ROOT]
"""
import re
import sys
from collections import defaultdict
from pathlib import Path

# 例外として決めた未定義クラス（2026-12-28、#788束4の棚卸し）。
# 見た目を持たず、JSの目印か構造の識別だけに使うもの。
EXCEPTIONS = {
    # base.html の共通スクリプトが読む目印（吹き出しの幅・寄せ方向）
    "memo-tip-wide": "JSの目印",
    "tip-right": "JSの目印",
    # 銘柄詳細の操作フォームの配線の目印
    "stock-op-form": "JSの目印",
    "stock-correction-form": "JSの目印",
    "stock-align-form": "JSの目印",
    # 複合フィルタ項目の行ラベル（見た目は親の項目が持つ）
    "filter-row-label": "構造フック",
    # 資産画面の分類節（枠なし。見出し＋インデントの構造識別）
    "asset-section": "構造フック",
    # 費用画面の単位セレクト（行内の入力の識別）
    "expense-period": "構造フック",
}

CLASS_ATTR = re.compile(r'class="([^"]*)"')
CLASSNAME_JS = re.compile(r"className\s*=\s*'([^']*)'")
CLASSLIST_JS = re.compile(
    r"classList\.(?:add|remove|toggle|contains)\('([^']*)'\)")
CSS_CLASS = re.compile(r"\.([A-Za-z_][A-Za-z0-9_-]*)")
INLINE_STYLE = re.compile(r'style="')


def used_classes(template_dir):
    used = defaultdict(set)
    inline_styles = defaultdict(int)
    for path in sorted(template_dir.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        inline_styles[path.name] = len(INLINE_STYLE.findall(text))
        names = []
        for attr in CLASS_ATTR.findall(text):
            # Jinja式を含む属性は式の外の名前だけ拾う。
            attr = re.sub(r"\{\{.*?\}\}|\{%.*?%\}", " ", attr, flags=re.S)
            names.extend(attr.split())
        for group in (CLASSNAME_JS.findall(text)
                      + CLASSLIST_JS.findall(text)):
            names.extend(group.split())
        for name in names:
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", name):
                used[name].add(path.name)
    return used, inline_styles


def defined_classes(css_path):
    text = css_path.read_text(encoding="utf-8")
    # コメントの中の .名前 は定義ではない。
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return set(CSS_CLASS.findall(text))


def main():
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    used, inline_styles = used_classes(root / "web" / "app" / "templates")
    defined = defined_classes(root / "web" / "app" / "static" / "app.css")
    undefined = {name: files for name, files in sorted(used.items())
                 if name not in defined}
    exceptions = {n: f for n, f in undefined.items() if n in EXCEPTIONS}
    unclassified = {n: f for n, f in undefined.items()
                    if n not in EXCEPTIONS}
    print(f"使用クラス {len(used)}件 / app.css定義 {len(defined)}件 / "
          f"未定義 {len(undefined)}件"
          f"（例外 {len(exceptions)}件・未分類 {len(unclassified)}件）")
    print("未分類（判断が要るもの）:")
    for name, files in unclassified.items():
        print(f"- {name}: {', '.join(sorted(files))}")
    if not unclassified:
        print("- なし")
    print("例外（決めたもの）:")
    for name, files in exceptions.items():
        print(f"- {name}（{EXCEPTIONS[name]}）: "
              f"{', '.join(sorted(files))}")
    total_inline = sum(inline_styles.values())
    print(f"インラインスタイル {total_inline}件")
    for name, count in sorted(inline_styles.items(),
                              key=lambda kv: -kv[1]):
        if count:
            print(f"- {name}: {count}件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
