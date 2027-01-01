"""Issue #951: 事業等のリスクとMD&AをAI文脈へ供給する。

最新有報分だけを小節で出し、各4,000字上限で切り捨て、その旨を
明示する（経営方針の前例に合わせる）。既定の供給リスト
（SUPPLIED_QUALITATIVE_ITEM_KEYS、スクリーニングの常時文脈）
にも加える。他の文章ブロックは既定では供給せず、AI相談用に
拡張する（Issue #993、test_ai_qualitative_993.py）。
数値は架空、文面は合成。
"""
from datetime import date, datetime

from app import edinet_financial_items as items_module
from app.core.ai_qualitative_history import format_qualitative_history
from app.edinet_financial_items import SUPPLIED_QUALITATIVE_ITEM_KEYS


def _entry(key, text, year=2026):
    return {"item_key": key, "text": text, "shareholders": [],
            "period_start": date(year - 1, 4, 1),
            "period_end": date(year, 3, 31),
            "source": {"doc_id": "S100TEST",
                       "doc_description": "有価証券報告書",
                       "submit_datetime": datetime(year, 6, 25, 15, 0)}}


def test_default_supplied_keys_include_risks_and_mda_only():
    # #993: 既定（スクリーニング常時文脈）は従来7項目のまま。
    # 拡張項目は相談用リスト側にだけ入る。
    assert "business_risks" in SUPPLIED_QUALITATIVE_ITEM_KEYS
    assert "management_analysis" in SUPPLIED_QUALITATIVE_ITEM_KEYS
    consultation = getattr(
        items_module, "CONSULTATION_SUPPLIED_QUALITATIVE_ITEM_KEYS",
        ())
    for key in ("sustainability", "corporate_governance",
                "affiliated_entities", "employees"):
        assert key not in SUPPLIED_QUALITATIVE_ITEM_KEYS
        assert key in consultation, key


def test_risks_and_mda_sections_latest_only():
    history = [
        _entry("business_risks", "新しいリスクです。"),
        _entry("business_risks", "古いリスクです。", year=2025),
        _entry("management_analysis", "新しい分析です。"),
    ]
    text = "\n".join(format_qualitative_history(history))
    assert "## 事業等のリスク" in text
    assert "新しいリスクです" in text
    assert "古いリスクです" not in text
    assert "MD&A" in text
    assert "新しい分析です" in text
    assert "2026-06-25" in text


def test_risks_and_mda_truncated_at_4000():
    history = [
        _entry("business_risks", "あ" * 4000 + "リスク末尾です。"),
        _entry("management_analysis", "い" * 4000 + "分析末尾です。"),
    ]
    text = "\n".join(format_qualitative_history(history))
    assert "リスク末尾" not in text
    assert "分析末尾" not in text
    assert text.count("切り捨て") == 2
    assert "4,000" in text


def test_risks_absent_is_explicit():
    history = [_entry("business_risks", None),
               _entry("management_analysis", "分析です。")]
    text = "\n".join(format_qualitative_history(history))
    risks = text.split("## 事業等のリスク", 1)[1]
    assert "対象外" in risks.split("##", 1)[0]
