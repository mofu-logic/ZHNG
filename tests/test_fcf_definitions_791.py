"""Issue #791: AI相談文脈のFCF定義を分け、簡易FCFを供給する。

仕様（Issue #791 本文＋決定記録コメント）:

- フリーキャッシュフロー（営業CF＋投資CF）の年次系列は維持し、
  ラベルに定義を入れる。
- 簡易FCF（営業CF－設備投資：有形＋無形固定資産取得支出）の
  年次系列を追加する。IFRSで合算行がある年は合算行だけを使い、
  有形・無形と二重に足さない。
- 1株当たりも両定義をラベルで分けて渡す（既存を消さず、
  1株当たり簡易FCFを追加する）。ミラーの「1株当たりFCFが
  1株当たり配当を上回るか」は簡易FCF側で判定できる形にする。
- 設備投資の行なしの扱い: 有形・無形のどちらか一方だけ行が
  無い年はその区分を0として計算し定義文に明示する。すべて
  行が無い年は0と断定せず系列から除き、そろう年が無ければ
  不足として明示する。行があって「－」の年も0と断定せず除く。
- 入力が欠ける行は落とさず不足として理由付きで明示する。

数値は架空。実時刻・実ネットワークには依存しない。
"""

from datetime import date

from app.core.ai_context_indicators import build_indicator_section

PRICE = {"value": 2000, "as_of": date(2026, 12, 11),
         "source": "現在値（株式相場表の終値）"}
DIVIDEND = {"value": 40, "source": "配当マスタ（会社予想）"}
SHARES = 100_000_000
M = 1_000_000

FCF_PREFIX = "- フリーキャッシュフロー（営業CF＋投資CF）:"
SIMPLE_PREFIX = "- 簡易FCF（営業CF－設備投資）:"
FCF_PS_PREFIX = "- 1株当たりフリーキャッシュフロー（営業CF＋投資CF）:"
SIMPLE_PS_PREFIX = "- 1株当たり簡易FCF（営業CF－設備投資）:"


def _period(year, *, values=None, absent=(), standard="japanese"):
    # 営業CF100,000百万円・投資CF-700,000百万円でFCFは
    # -600,000百万円。設備投資は有形70,000＋無形10,000百万円の
    # 支出（符号はマイナス）で簡易FCFは20,000百万円。
    merged = {
        "operating_cash_flow": 100_000 * M,
        "investing_cash_flow": -700_000 * M,
        "capex_tangible": -70_000 * M,
        "capex_intangible": -10_000 * M,
        "issued_shares": SHARES,
    }
    merged.update(values or {})
    return {
        "period_start": date(year - 1, 4, 1),
        "period_end": date(year, 3, 31),
        "basis": "consolidated",
        "accounting_standard": standard,
        "values": merged,
        "absent_items": list(absent),
    }


def _section(annual):
    return build_indicator_section(PRICE, DIVIDEND, annual)


def _line(section, prefix):
    for line in section.splitlines():
        if line.startswith(prefix):
            return line
    raise AssertionError(f"「{prefix}」の行がありません:\n{section}")


def _assert_missing(section, prefix, *reason_words):
    line = _line(section, prefix)
    assert "不足" in line or "算出不可" in line, line
    for word in reason_words:
        assert word in line, line
    return line


def test_both_series_with_distinct_labels_and_values():
    section = _section([_period(2025), _period(2026)])
    fcf = _line(section, FCF_PREFIX)
    assert "2025-03-31 -600,000百万円" in fcf, fcf
    assert "2026-03-31 -600,000百万円" in fcf, fcf
    assert "EDINET" in fcf, fcf
    simple = _line(section, SIMPLE_PREFIX)
    assert "2025-03-31 20,000百万円" in simple, simple
    assert "2026-03-31 20,000百万円" in simple, simple
    for word in ("有形固定資産取得支出", "無形固定資産取得支出",
                 "EDINET"):
        assert word in simple, simple


def test_simple_fcf_absent_one_component_counts_as_zero_with_note():
    # 無形の行が無い年は無形を0として含め、その旨を明示する。
    annual = [_period(2025, absent=("capex_intangible",)),
              _period(2026)]
    simple = _line(_section(annual), SIMPLE_PREFIX)
    assert "2025-03-31 30,000百万円" in simple, simple
    assert "2026-03-31 20,000百万円" in simple, simple
    assert "行が無い年はその区分を0として計算" in simple, simple
    # 有形の行が無く無形だけある年も同じ扱い。
    annual = [_period(2026, absent=("capex_tangible",))]
    simple = _line(_section(annual), SIMPLE_PREFIX)
    assert "2026-03-31 90,000百万円" in simple, simple


def test_simple_fcf_all_capex_absent_year_is_excluded():
    annual = [_period(2025, absent=("capex_tangible",
                                     "capex_intangible")),
              _period(2026)]
    simple = _line(_section(annual), SIMPLE_PREFIX)
    assert "2025-03-31" not in simple, simple
    assert "2026-03-31 20,000百万円" in simple, simple
    # そろう年が無ければ不足として明示する。
    annual = [_period(2026, absent=("capex_tangible",
                                     "capex_intangible"))]
    _assert_missing(_section(annual), SIMPLE_PREFIX, "不足", "設備投資")


def test_simple_fcf_dash_capex_year_is_excluded():
    annual = [_period(2025, values={"capex_intangible": None}),
              _period(2026)]
    simple = _line(_section(annual), SIMPLE_PREFIX)
    assert "2025-03-31" not in simple, simple
    assert "2026-03-31 20,000百万円" in simple, simple
    assert "「－」" in simple, simple


def test_simple_fcf_ifrs_combined_not_double_counted():
    # 合算行（支出80,000百万円）がある年は合算行だけを使う。
    # 有形・無形も値がある形でも二重に足さない。
    annual = [_period(2026, standard="ifrs",
                      values={"capex_combined": -80_000 * M})]
    simple = _line(_section(annual), SIMPLE_PREFIX)
    assert "2026-03-31 20,000百万円" in simple, simple
    assert "合算行" in simple, simple
    # 合算行が無く有形・無形がある年はその合計を使う。
    annual = [_period(2026, standard="ifrs",
                      absent=("capex_combined",))]
    simple = _line(_section(annual), SIMPLE_PREFIX)
    assert "2026-03-31 20,000百万円" in simple, simple
    # 合算行だけある年も計算できる。
    annual = [_period(2026, standard="ifrs",
                      values={"capex_combined": -80_000 * M},
                      absent=("capex_tangible", "capex_intangible"))]
    simple = _line(_section(annual), SIMPLE_PREFIX)
    assert "2026-03-31 20,000百万円" in simple, simple


def test_per_share_both_definitions():
    section = _section([_period(2026)])
    fcf_ps = _line(section, FCF_PS_PREFIX)
    # -600,000百万円÷100,000,000株＝-6,000円。
    assert "-6,000円" in fcf_ps, fcf_ps
    assert "-600,000百万円" in fcf_ps, fcf_ps
    simple_ps = _line(section, SIMPLE_PS_PREFIX)
    # 20,000百万円÷100,000,000株＝200円。
    assert "200円" in simple_ps, simple_ps
    for word in ("20,000百万円", "100,000,000株", "自己株式を含む",
                 "2026-03-31", "EDINET", "営業CF", "設備投資"):
        assert word in simple_ps, simple_ps


def test_per_share_simple_absent_one_component_counts_as_zero():
    annual = [_period(2026, absent=("capex_intangible",))]
    simple_ps = _line(_section(annual), SIMPLE_PS_PREFIX)
    # 簡易FCF30,000百万円÷100,000,000株＝300円。
    assert "300円" in simple_ps, simple_ps
    assert "0として計算" in simple_ps, simple_ps


def test_per_share_simple_missing_reasons():
    # 設備投資の行がすべて無い直近年度は不足。FCF側は出る。
    annual = [_period(2026, absent=("capex_tangible",
                                     "capex_intangible"))]
    section = _section(annual)
    _assert_missing(section, SIMPLE_PS_PREFIX, "不足", "設備投資",
                    "0と断定")
    assert "-6,000円" in _line(section, FCF_PS_PREFIX)
    # 「－」も0と断定せず不足。
    annual = [_period(2026, values={"capex_tangible": None})]
    _assert_missing(_section(annual), SIMPLE_PS_PREFIX,
                    "不足", "「－」", "0と断定")
    # 営業CFが無ければ不足。
    annual = [_period(2026, absent=("operating_cash_flow",))]
    _assert_missing(_section(annual), SIMPLE_PS_PREFIX,
                    "不足", "営業CF")
    # 発行済株式総数が無い・0以下。
    annual = [_period(2026, absent=("issued_shares",))]
    _assert_missing(_section(annual), SIMPLE_PS_PREFIX,
                    "発行済株式総数")
    annual = [_period(2026, values={"issued_shares": 0})]
    _assert_missing(_section(annual), SIMPLE_PS_PREFIX, "算出不可")


def test_all_fcf_lines_present_without_annual():
    section = _section([])
    for prefix in (FCF_PREFIX, SIMPLE_PREFIX,
                   FCF_PS_PREFIX, SIMPLE_PS_PREFIX):
        _assert_missing(section, prefix, "不足")
    # 節の冒頭で両方の1株当たりの単位（円）を明示する。
    assert "1株当たり簡易FCFは円" in section, section
