"""Issue #584: AI文脈の指標を日次スナップショット保存値に寄せ、正を1つにする。

仕様（合意済み）:

1. AI相談文脈の計算済み指標のうち PBR・自己資本比率・時価総額・ROE は、
   EDINET財務系列からの再計算ではなく、日次スナップショット保存値の
   読み口 current_indicators（fetch_indicators）の値をそのまま使う。
   項目ごとの開示日と出典を文脈に明示する（出典は#585で
   EDINET財務系列の直近年度から計算した値に変わった）。
   保存値が無い項目は不足として理由
   付きで明示し、EDINET再計算へフォールバックしない。時価総額の
   自己株式の扱いは画面側保存値（自己株式を除く、ADR 022）を正とする。
2. P/S（株価売上高倍率）の時価総額も同じ保存値を使う（売上高は
   EDINET直近年度のまま）。現在値・発行済株式総数は P/S の入力に
   使わない。
3. collect_indicator_inputs が保存指標を集めて build_indicator_section
   へ渡す（既存の price／dividend／trading_days と同じ経路）。
   indicator_inputs が無い既存の呼び方でも落ちず、不足を明示する。
4. 候補画面の「PER」は予想であることを明示する。表見出し・フィルタ
   ラベル・CSVヘッダーを「PER（会社予想）」にし、画面仕様
   docs/screens/stock-list.md も追随させる。
5. ADR 022 の「本 ADR で決定しないこと」のAI文脈との定義統一は解消
   されるため、規約E-2（docs/adr/adr-authoring.md）に従い参照を足す
   （決定本文は書き換えない）。ARCHITECTURE.md・docs/data-sources.md
   等でAI文脈の指標定義に触れる記述も追随させる。

本ファイルが固定する命名・形の契約（実装担当への引き渡し）:

- ``build_indicator_section(price, dividend, annual, ...,``
  ``saved_indicators=None)`` が保存指標を受け取る。saved_indicators は
  current_indicators の行と同じ列名の dict
  ``{"pbr", "pbr_disc_date", "equity_ratio", "equity_ratio_disc_date",``
  ``"market_cap_m", "market_cap_disc_date", "roe", "roe_disc_date"}``
  （自己資本比率・ROE は%値、時価総額は百万円、開示日は date）か None。
  項目の値が None の場合はその項目だけ不足として明示する。
- ``collect_indicator_inputs(conn, code)`` は既存の price／dividend／
  trading_days に加えて ``"saved_indicators"`` を返し、値は
  fetch_indicators の行から作った上記 dict、行が無ければ None とする。
  append_context_values は indicator_inputs の saved_indicators を
  build_indicator_section へ渡す。indicator_inputs 自体が無い／
  saved_indicators キーが無い呼び方でも落ちず、4指標と P/S は
  保存値が無い不足として明示する。
- 保存値の行は、値・項目ごとの開示日（無ければ「開示日は未記録」）・
  日次スナップショット保存値であること・出典がEDINET財務系列の
  直近年度から計算した値であることを含む（#585追随）。時価総額と
  P/S の行は自己株式を除く旨を含む。

フィクスチャの数値は架空。保存値は EDINET 再計算の結果
（PBR 1.60倍・自己資本比率 40.00%・ROE 8.00%・時価総額
160,000百万円）とは意図的にずらし、保存値をそのまま使っていることと
フォールバックしていないことを値で区別できるようにする。
実時刻・実ネットワークには依存しない。
"""
import csv
import io
import re
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from app.core import ai_context
from app.core.ai_context_indicators import build_indicator_section

CODE = "9999"
REPO_ROOT = Path(__file__).resolve().parents[1]

PRICE = {"value": 2000, "as_of": date(2026, 12, 11),
         "source": "現在値（株式相場表の終値）"}
DIVIDEND = {"value": 50, "source": "日次スナップショット（会社予想）"}

# 保存値（架空）。EDINET 再計算値とはずらしてある（docstring 参照）。
SAVED = {
    "pbr": 1.23,
    "pbr_disc_date": date(2026, 2, 10),
    "equity_ratio": 45.67,
    "equity_ratio_disc_date": date(2026, 2, 11),
    "market_cap_m": 150_000,
    "market_cap_disc_date": date(2026, 2, 12),
    "roe": 9.87,
    "roe_disc_date": date(2026, 2, 13),
}


def _period(end_year, absent=(), **values):
    base = {
        "net_sales": 120_000_000_000,
        "operating_income": 12_000_000_000,
        "profit_attributable_to_owners": 8_000_000_000,
        "shareholders_equity": 100_000_000_000,
        "total_assets": 250_000_000_000,
        "basic_eps": 100,
        "issued_shares": 80_000_000,
    }
    base.update(values)
    return {
        "period_start": date(end_year - 1, 4, 1),
        "period_end": date(end_year, 3, 31),
        "basis": "consolidated",
        "accounting_standard": "japanese",
        "values": base,
        "absent_items": list(absent),
        "source": {"doc_id": "S100TEST",
                   "doc_description": "有価証券報告書",
                   "submit_datetime": datetime(
                       end_year, 6, 25, tzinfo=timezone.utc)},
    }


def _annual():
    return [_period(2025), _period(2026)]


def _section(price=PRICE, dividend=DIVIDEND, annual=None,
             saved=SAVED):
    try:
        return build_indicator_section(
            price, dividend, _annual() if annual is None else annual,
            saved_indicators=saved)
    except TypeError as error:
        if "saved_indicators" in str(error):
            pytest.fail(
                "build_indicator_section が saved_indicators を"
                f"受け取りません: {error}")
        raise


def _line(section, prefix):
    marker = "## 計算済み指標"
    if marker in section:
        section = section.split(marker, 1)[1]
    for line in section.splitlines():
        if line.startswith(prefix):
            return line
    raise AssertionError(f"「{prefix}」の行がありません:\n{section}")


def _assert_saved_source(line, disc_date):
    assert disc_date.isoformat() in line, line
    for word in ("日次スナップショット", "保存値", "EDINET"):
        assert word in line, line
    assert "J-Quants" not in line, line


def _assert_missing_saved(line, *forbidden_values):
    assert "不足" in line, line
    assert "保存値" in line, line
    for value in forbidden_values:
        assert value not in line, line


# ------------------------------------------------- 保存値をそのまま使う

def test_saved_indicators_used_verbatim_with_disc_date_and_source():
    section = _section()
    pbr = _line(section, "- PBR:")
    assert "1.23倍" in pbr, pbr
    assert "1.60" not in pbr, pbr  # EDINET 再計算値ではない
    _assert_saved_source(pbr, SAVED["pbr_disc_date"])

    ratio = _line(section, "- 自己資本比率:")
    assert "45.67%" in ratio, ratio
    assert "40.00%" not in ratio, ratio
    _assert_saved_source(ratio, SAVED["equity_ratio_disc_date"])

    roe = _line(section, "- ROE:")
    assert "9.87%" in roe, roe
    assert "8.00%" not in roe, roe
    _assert_saved_source(roe, SAVED["roe_disc_date"])

    cap = _line(section, "- 時価総額:")
    assert "150,000百万円" in cap, cap
    assert "160,000" not in cap, cap
    # 自己株式の扱いは画面側保存値（自己株式を除く、ADR 022）が正
    assert "自己株式を除く" in cap, cap
    assert "自己株式を含む" not in cap, cap
    _assert_saved_source(cap, SAVED["market_cap_disc_date"])


def test_saved_indicators_do_not_need_price_or_annual():
    # 保存値があれば、現在値も EDINET 財務系列も無くても4指標は出す。
    # P/S だけは売上高（EDINET直近年度）が無いため不足になる。
    section = _section(price=None, annual=[])
    assert "1.23倍" in _line(section, "- PBR:")
    assert "45.67%" in _line(section, "- 自己資本比率:")
    assert "9.87%" in _line(section, "- ROE:")
    assert "150,000百万円" in _line(section, "- 時価総額:")
    ps = _line(section, "- P/S")
    assert "不足" in ps and "売上高" in ps, ps


def test_saved_value_without_disc_date_says_unrecorded():
    saved = dict(SAVED, pbr_disc_date=None)
    pbr = _line(_section(saved=saved), "- PBR:")
    assert "1.23倍" in pbr, pbr
    assert "開示日は未記録" in pbr, pbr
    assert "None" not in pbr, pbr


# ------------------------------------------- 保存値が無いときの不足明示

@pytest.mark.parametrize("saved", [None, {}])
def test_missing_saved_indicators_are_missing_without_edinet_fallback(
        saved):
    # EDINET 財務系列がそろっていても、保存値が無ければ再計算しない
    section = _section(saved=saved)
    _assert_missing_saved(_line(section, "- PBR:"), "1.60")
    _assert_missing_saved(_line(section, "- 自己資本比率:"), "40.00%")
    _assert_missing_saved(_line(section, "- ROE:"), "8.00%")
    _assert_missing_saved(_line(section, "- 時価総額:"), "160,000")
    _assert_missing_saved(_line(section, "- P/S"), "1.33", "2.00")
    # 保存値に依存しない指標は従来どおり計算する
    assert "20.00" in _line(section, "- PER（実績）:")
    assert "2.50%" in _line(section, "- 配当利回り:")


def test_omitted_saved_indicators_kwarg_is_missing_not_error():
    # 既存の呼び方（saved_indicators なし）でも落ちず不足を明示する
    section = build_indicator_section(PRICE, DIVIDEND, _annual())
    _assert_missing_saved(_line(section, "- PBR:"), "1.60")
    _assert_missing_saved(_line(section, "- ROE:"), "8.00%")


@pytest.mark.parametrize("key,prefix,present", [
    ("pbr", "- PBR:", "9.87%"),
    ("equity_ratio", "- 自己資本比率:", "1.23倍"),
    ("roe", "- ROE:", "1.23倍"),
    ("market_cap_m", "- 時価総額:", "1.23倍"),
])
def test_single_missing_saved_item_marks_only_that_item(
        key, prefix, present):
    saved = dict(SAVED, **{key: None})
    section = _section(saved=saved)
    _assert_missing_saved(_line(section, prefix))
    # 他の保存指標はそのまま出す
    assert present in section, section


# ------------------------------------------------------------------ P/S

def test_price_to_sales_uses_saved_market_cap_and_edinet_sales():
    # 保存時価総額150,000百万円 ÷ 直近年度売上高120,000百万円 = 1.25倍
    # （現在値×発行済株式総数なら160,000百万円で1.33倍になる）
    line = _line(_section(), "- P/S")
    assert "1.25倍" in line, line
    assert "150,000百万円" in line, line
    assert "120,000百万円" in line, line
    assert "80,000,000" not in line, line  # 発行済株式総数は使わない
    assert "自己株式を除く" in line, line
    assert "自己株式を含む" not in line, line
    _assert_saved_source(line, SAVED["market_cap_disc_date"])
    # 売上高は EDINET 直近年度のままで、期と出典を明示する
    assert "2026-03-31" in line and "EDINET" in line, line


def test_price_to_sales_does_not_need_price_or_issued_shares():
    annual = _annual()
    annual[-1] = _period(2026, absent=("issued_shares",))
    line = _line(_section(price=None, annual=annual), "- P/S")
    assert "1.25倍" in line, line


@pytest.mark.parametrize("sales", [None, 0, -1_000_000_000])
def test_price_to_sales_missing_or_nonpositive_sales(sales):
    annual = _annual()
    if sales is None:
        annual[-1] = _period(2026, absent=("net_sales",))
    else:
        annual[-1] = _period(2026, net_sales=sales)
    line = _line(_section(annual=annual), "- P/S")
    assert any(w in line for w in ("不足", "算出不可")), line
    assert "売上高" in line, line
    assert "1.25倍" not in line, line


# ------------------------------------------- DB からの入力収集と文脈経路

def _seed_snapshot(db, snap_date, close=None, volume=None, **indicators):
    columns = ["code", "snap_date", "close_price", "volume"]
    values = [CODE, snap_date, close, volume]
    for key, value in indicators.items():
        columns.append(key)
        values.append(value)
    placeholders = ", ".join(["%s"] * len(values))
    db.execute(
        f"INSERT INTO daily_snapshots({', '.join(columns)})"
        f" VALUES ({placeholders})", tuple(values))


def _seed_saved_rows(db):
    # 項目ごとに値のある直近行がずれる形（current_indicators の読み口）
    _seed_snapshot(
        db, "2026-12-15", close=1900, volume=1000,
        equity_ratio=45.67, equity_ratio_disc_date="2026-02-11",
        market_cap_m=150000, market_cap_disc_date="2026-02-12")
    _seed_snapshot(
        db, "2026-12-17", close=2000, volume=2000,
        pbr=1.23, pbr_disc_date="2026-02-10",
        roe=9.87, roe_disc_date="2026-02-13")
    # 相場表取り込み直後の行（終値だけ）でも保存指標は消えない
    _seed_snapshot(db, "2026-12-18", close=2100, volume=3000)
    db.commit()


def test_collect_inputs_gathers_saved_indicators_per_item(db):
    _seed_saved_rows(db)
    inputs = ai_context.collect_indicator_inputs(db, CODE)
    # 既存の経路はそのまま
    assert float(inputs["price"]["value"]) == 2100
    assert "dividend" in inputs and "trading_days" in inputs
    saved = inputs["saved_indicators"]
    assert saved is not None, inputs
    assert float(saved["pbr"]) == 1.23
    assert saved["pbr_disc_date"] == date(2026, 2, 10)
    assert float(saved["equity_ratio"]) == 45.67
    assert saved["equity_ratio_disc_date"] == date(2026, 2, 11)
    assert float(saved["market_cap_m"]) == 150000
    assert saved["market_cap_disc_date"] == date(2026, 2, 12)
    assert float(saved["roe"]) == 9.87
    assert saved["roe_disc_date"] == date(2026, 2, 13)


def test_collect_inputs_without_snapshots_saved_is_none(db):
    inputs = ai_context.collect_indicator_inputs(db, CODE)
    assert inputs["saved_indicators"] is None


def _jgb_ok():
    return lambda: {"reference_date": date(2026, 12, 10),
                    "yield_percent": 1.234,
                    "source_url": "https://www.mof.go.jp/jgbs/reference/"
                                  "interest_rate/jgbcm.csv",
                    "fallback": False}


def _edinet_ok(code, **kwargs):
    return {"status": "ok", "stock_code": code,
            "text": "銘柄コード 9999 の開示書類の財務系列",
            "reason": None,
            "series": {"annual": _annual(), "interim": None}}


def test_append_passes_saved_indicators_to_section():
    ctx = ai_context.append_context_values(
        "## 基本情報", CODE, jgb_fetcher=_jgb_ok(),
        edinet_fetcher=_edinet_ok,
        indicator_inputs={"price": PRICE, "dividend": DIVIDEND,
                          "saved_indicators": SAVED})
    assert "1.23倍" in _line(ctx, "- PBR:")
    assert "9.87%" in _line(ctx, "- ROE:")
    assert "1.25倍" in _line(ctx, "- P/S")


@pytest.mark.parametrize("indicator_inputs", [
    None,
    {"price": PRICE, "dividend": DIVIDEND},  # saved キーが無い既存形
])
def test_append_without_saved_indicators_marks_missing(
        indicator_inputs):
    ctx = ai_context.append_context_values(
        "## 基本情報", CODE, jgb_fetcher=_jgb_ok(),
        edinet_fetcher=_edinet_ok,
        indicator_inputs=indicator_inputs)
    assert "## 計算済み指標" in ctx, ctx
    _assert_missing_saved(_line(ctx, "- PBR:"), "1.60")
    _assert_missing_saved(_line(ctx, "- ROE:"), "8.00%")
    _assert_missing_saved(_line(ctx, "- 時価総額:"), "160,000")


def test_collect_then_append_end_to_end(db):
    _seed_saved_rows(db)
    inputs = ai_context.collect_indicator_inputs(db, CODE)
    ctx = ai_context.append_context_values(
        "## 基本情報", CODE, jgb_fetcher=_jgb_ok(),
        edinet_fetcher=_edinet_ok, indicator_inputs=inputs)
    assert "1.23倍" in _line(ctx, "- PBR:")
    assert "45.67%" in _line(ctx, "- 自己資本比率:")
    assert "150,000百万円" in _line(ctx, "- 時価総額:")
    assert "9.87%" in _line(ctx, "- ROE:")
    assert "1.25倍" in _line(ctx, "- P/S")


# ------------------------------------------------- 候補画面の PER 明示

def test_candidates_page_labels_per_as_company_forecast(client, db):
    page = client.get("/candidates").text
    assert ">PER（会社予想）</th>" in page, page
    # 数値フィルタは2行1枠（#788）: 項目名は1行目、上限・下限は
    # aria-label で項目名と結ぶ。
    assert "<span>PER（会社予想）</span>" in page, page
    assert 'aria-label="PER（会社予想）下限"' in page, page
    assert 'aria-label="PER（会社予想）上限"' in page, page
    assert ">PER</th>" not in page, page
    assert "PER 下限" not in page and "PER 上限" not in page, page


def test_candidates_csv_header_labels_per_as_company_forecast(
        client, db):
    r = client.get("/stocks/candidates/export.csv")
    assert r.status_code == 200, r.text
    rows = list(csv.reader(io.StringIO(
        r.content.decode("utf-8-sig"))))
    assert rows, "CSV が空です"
    assert "PER（会社予想）" in rows[0], rows[0]
    assert "PER" not in rows[0], rows[0]


# ------------------------------------------------------------------ 文書

def _read(relative):
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


def test_candidates_screen_spec_labels_per_as_company_forecast():
    spec = _read("docs/screens/stock-list.md")
    assert "| PER（会社予想） |" in spec, spec
    assert "| PER |" not in spec, spec
    # フィルタの条件列挙も予想であることが分かる形にする
    filter_section = spec.split("## フィルタ", 1)[1]
    assert "PER（会社予想）" in filter_section, spec


def test_adr022_undecided_item_references_resolving_adr():
    adr = _read("docs/adr/022-jquants-indicators.md")
    undecided = adr.split("### 本 ADR で決定しないこと", 1)[1]
    ai_item = undecided.split("- 日経平均", 1)[0]
    # 規約E-2: 未決定が解消したら該当項目から解消した ADR へ参照を足す
    # （項目内の「本ADR」という自称ではなく、番号付きの参照であること）
    assert re.search(r"ADR[ -]?\d{3}", ai_item), ai_item
    # 一覧（README）の備考にも参照を書く
    readme = _read("docs/adr/README.md")
    row022 = next(line for line in readme.splitlines()
                  if line.startswith("| 022 |"))
    assert re.search(r"ADR[ -]?\d{3}", row022.split("|")[5]), row022
    # 解消を決めた ADR が実在し、AI文脈の4指標を保存値に寄せる決定を
    # 含む（ADR 022 自身と配当の ADR 029 では満たさない）
    resolving = []
    for path in sorted((REPO_ROOT / "docs/adr").glob("0*.md")):
        if path.name.startswith(("022-", "029-")):
            continue
        text = path.read_text(encoding="utf-8")
        if all(word in text for word in
               ("AI相談", "PBR", "ROE", "時価総額", "自己株式を除く")) \
                and ("保存値" in text or "current_indicators" in text):
            resolving.append(path.name)
    assert resolving, "AI文脈の指標統一を決めた ADR がありません"


def test_architecture_and_data_sources_follow_saved_indicators():
    architecture = _read("ARCHITECTURE.md")
    # AI文脈の時価総額が自己株式を含む発行済株式総数ベースという
    # 旧定義の記述を残さない
    assert "時価総額（自己株式を含む発行済株式総数ベース）" \
        not in architecture
    ai_section = architecture.split("## 8. AI相談", 1)[1]
    assert ("current_indicators" in ai_section
            or "日次スナップショット保存値" in ai_section), ai_section

    sources = _read("docs/data-sources.md")
    assert "定義が食い違う。統一するかどうかは別途判断する" \
        not in sources
    assert "AI相談文脈のROEはEDINET財務系列から計算" not in sources
    indicator_row = next(
        line for line in sources.splitlines()
        if line.startswith("| PBR・自己資本比率・時価総額・ROE |"))
    assert "AI相談" in indicator_row, indicator_row
    assert ("保存値" in indicator_row
            or "current_indicators" in indicator_row), indicator_row
