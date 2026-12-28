"""画面仕様の一括寄せとドメイン仕様の切り出し（#692/#298）。

- 未寄せ9画面に型パラメータ表がある。
- ドメイン仕様は docs/domain/ が正典で、画面仕様側には
  参照だけが残る（同じ節が両方に無い）。
- 古い事実（費用の枠、購入候補のフィルタ形）が是正されている。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCREENS = ["assets", "expenses", "settings", "data-update", "logs",
           "stock-detail", "benefit-memos", "component-catalog",
           "ai-consultation"]


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def test_nine_screens_have_parameter_table():
    for name in SCREENS:
        text = _read(f"docs/screens/{name}.md")
        assert "## 型パラメータ表" in text, name
        assert "| 型 | この画面での決定 |" in text, name


def test_domain_specs_are_canonical_and_referenced():
    ai = _read("docs/domain/ai-consultation.md")
    for heading in ("## Web取得結果の外部保存と参照カード",
                    "## 計算ツール", "## AIモデル接続",
                    "## AIスキル", "## 要望テンプレート",
                    "## AI相談（銘柄詳細画面の節）"):
        assert heading in ai, heading
    logging = _read("docs/domain/logging.md")
    assert "## 記録の対象" in logging
    for screen in ("ai-consultation", "settings", "stock-detail"):
        text = _read(f"docs/screens/{screen}.md")
        assert "docs/domain/ai-consultation.md" in text, screen
    assert "docs/domain/logging.md" in _read("docs/screens/logs.md")
    # 移した節は画面仕様側に残らない（正典は1か所）。
    assert "## Web取得結果の外部保存と参照カード" not in _read(
        "docs/screens/ai-consultation.md")
    assert "## AIモデル接続" not in _read("docs/screens/settings.md")
    assert "## 記録の対象" not in _read("docs/screens/logs.md")


def test_stale_facts_corrected():
    expenses = _read("docs/screens/expenses.md")
    assert "白背景の枠" not in expenses
    candidates = _read("docs/screens/candidates.md")
    assert "上限・下限2行1枠" in candidates
