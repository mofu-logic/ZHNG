"""Issue #523: EDINET有報から1株配当の年次系列を抽出して文脈へ供給する。

仕様（Issue #523 本文と、着手前検証 Issue #395 コメント
「EDINET配当履歴のサンプル検証結果（2026-12-18）」）:

1. 既存の財務系列抽出（analysis-index）に ``dividend_per_share``
   （年間配当、特別配当込み）と ``interim_dividend_per_share``
   （中間配当）を項目追加する。標準タグは会計基準によらず
   ``jpcrp_cor:DividendPaidPerShareSummaryOfBusinessResults`` /
   ``jpcrp_cor:InterimDividendPaidPerShareSummaryOfBusinessResults``
   （経営指標等の表、単位 JPYPerShares、円銭の小数）。別テーブルは
   作らない。
2. 対応表の版上げで既存キャッシュを stale にし、再抽出で配当
   項目が埋まる。日本基準・IFRSのどちらでも。

修正（本番取り込みで判明、2026-12-18。Issue #523の修正PR）:

- 1株配当タグは提出会社（単体）の経営指標等の表にあり、
  コンテキストは CurrentYearDuration_NonConsolidatedMember 等の
  単体行だけである（7595有報S100YF23で実物確認：年間
  15.75/18.25/22.50/27.50/80.00、中間
  7.50/8.25/10.00/12.50/20.00、すべて単体行。連結行は無い）。
  当初の「EPSと同じく連結行優先・IFRSでは単体行で補わない」は
  誤りで、配当は発行済株式総数と同じ例外として、会計基準に
  よらず単体行を正として抽出する（窓も単体行から組み立てる）。
  単体行が無い期間・年度だけ、接尾辞なしの行で補う（単体のみの
  会社では接尾辞なしが単体のため）。単体行が「－」なら無配と
  して確定し、接尾辞なしの値で上書きしない。EPS等の既存の
  扱い（連結優先、IFRSで単体行で補わない）は変えない。
- 対応表の版を4から5へ上げ、版4以下のキャッシュを stale に
  して再抽出させる。
- 発行済株式総数が小数表記の書類（3139・3965・7811。例
  ``4896500.00``、REITの口数 ``2544.81``）で抽出全体が失敗
  していた。保持形は、整数値なら従来どおり int（既存キャッシュ
  ・表示・計算の形を変えない）、端数がある場合だけ float で
  保持する。表示（財務系列表・計算済み指標の株数）でも端数を
  切り捨てず、時価総額・BPSの計算は端数込みの値を使う。
3. 系列化は文脈側で行う。有報1件の経営指標等には当期＋過去4期の
   5年窓があるため、書類ごとの窓を保持し、重なりを調整して
   株式分割を跨いでも繋がる系列にする（最新有報優先、重なり
   部分の比率でそれ以前を調整）。無配年の「－」は0と断定しない。
   REITは様式が違うため対象外を明示する。四半期配当会社では
   中間タグの意味がずれる可能性を注記する。特別配当はタグ値に
   含まれるため分離せず「特別配当込み」と明示する。
4. AI相談の文脈に配当履歴の節を入れ、年度・年間配当（特別配当
   込み）・中間配当・出典（EDINET有報、提出日）を明示する。
   docs/data-sources.md 等の実態合わせと、保有・購入候補への
   取り込み実行、スキル前置きの追随判断は実装担当の範囲とし、
   本ファイルでは固定しない（振る舞い中心）。

本ファイルが固定する命名・配置の契約（実装担当への引き渡し）:

- ``parse_financial_csv`` の結果に ``dividend_window`` を足す。
  有報（年度系）では当期＋過去4期の5件を古い順に並べた list で、
  各要素は ``{"years_ago": 4..0, "dividend_per_share": float|None,
  "interim_dividend_per_share": float|None,
  "absent_items": [行の無い項目キー]}``。コンテキストは
  CurrentYearDuration / Prior1YearDuration / Prior2YearDuration /
  Prior3YearDuration / Prior4YearDuration（単体は
  _NonConsolidatedMember 接尾辞）。値「－」は行ありの None、
  行自体が無い項目は absent_items に入れる（無配と行なしを
  区別する）。半期報告書（中間期系）では ``dividend_window`` は
  空 list。窓の行は当期・前期の ``current`` / ``prior`` の
  dividend 項目とも一致する。窓以外の項目（EPS等）の
  Prior2YearDuration 以前の行は当期・前期を汚さない。
- ``get_cached_series`` の annual 期間dictに、その期間の有報の
  ``dividend_window`` を持たせる（保存先は既存テーブルの
  values jsonb 等でよく、別テーブルは作らない。保存の内部形は
  固定しない）。旧キャッシュの期間dictに ``dividend_window`` が
  無い形でも整形は落ちない。
- 系列化の純粋関数は
  ``app.core.ai_edinet_financials.build_dividend_history(annual)``
  とする。annual は get_cached_series の annual 期間dict列。
  返却は古い順の list で、各要素は
  ``{"period_end": date, "dividend_per_share": float|None,
  "interim_dividend_per_share": float|None,
  "absent_items": [行の無い項目キー],
  "source": {"doc_id", "doc_description", "submit_datetime"}}``。
  period_end は窓を持つ有報の期末から years_ago 年引いた日付。
  重なる年度は新しい有報の値を優先する（行なしの項目だけ古い
  有報で補い、「－」は無配として確定し古い値で上書きしない）。
  ``source`` は年間配当の値を供給した有報のもの（年間が行なしで
  中間だけある年度は中間を供給した有報のもの）。
  新しい有報の窓より前の年度は、重なり年度の年間配当の比率
  （新しい値÷古い値。無配・行なし・0の年度は比率の材料に
  しない）の中央値で年間・中間とも調整して繋ぐ。比率の材料が
  1つも無い場合は、水準を確認できないためそれ以前の年度を
  系列に含めない。配当の行がどの窓にも無い場合は空 list。
- 配当履歴の節は ``format_financial_series`` の出力内の小節
  ``## 配当履歴`` とする（文脈はこのテキストをそのまま埋め込む
  ため文脈の節として機能し、ツール結果でも同じ）。表の列は
  決算期・年間配当（特別配当込み、円）・中間配当（円）・
  出典（有価証券報告書、提出日）で、決算期セルは期末日
  （YYYY-MM-DD）単独、配当セルは数値単独（単位は列見出しで
  示す。EPSと同じく末尾の0は落とす）。無配は「－」、行なしは
  「行なし」と示し0と断定しない。注記に、特別配当込みである
  こと、株式分割を跨ぐ場合は重なりの比率で調整した水準である
  こと、四半期配当の会社では中間配当の意味が異なる場合が
  あることを含める。配当の行が無い銘柄（REIT等）では表を
  出さず対象外である旨を明示し、旧キャッシュで窓自体が無い
  場合は不足として明示する（対象外と断定しない）。
- ツール説明・ガイダンスの列挙に配当履歴を足す（文脈／ツール
  結果に含まれていることがモデルに分かる形にする、#472と同じ）。

既存テストへの影響: tests/test_edinet_financials_432.py /
test_edinet_financials_ifrs_437.py のフィクスチャは配当行を
実物形（単体行）へ是正済み。値dictの等値を固定する既存テストは
修正が入るまで赤になる（それが本修正の再現）。

実時刻・実ネットワークには依存しない。フィクスチャは検証で
確認した実物の形（タグ名・単位・コンテキスト）に沿って合成する。

Red の確認（想定、修正PR）: 現行コードは配当を連結行前提で
拾うため、単体行だけの実物形では配当が入らず（窓も空）、
版4キャッシュが stale にならず、小数表記の発行済株式総数で
抽出が失敗する。セットアップ由来のエラーでは失敗しないこと。
"""
from datetime import date, datetime
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.core import ai_context
from app.core.ai_prompt import TOOL_CARD_GUIDANCE
from app.core.ai_tool_definitions import TOOL_DEFINITIONS
from conftest import DB_AVAILABLE
from test_edinet_financials_432 import (
    CURRENT_VALUES,
    PRIOR_VALUES,
    SUMMARY_ELEMENTS,
    _FakeDocumentHttp,
    _FakeResponse,
    _analysis_test_db_url,
    _annual_rows,
    _csv_row,
    _ensure_analysis_test_db,
    _financial_csv_bytes,
    _interim_rows,
    _request_and_process,
    _require_financials_module,
    _require_tool_module,
    _seed_document,
    _series_result,
    _zip_bytes,
)
from test_edinet_financials_ifrs_437 import (
    IFRS_PRIOR_VALUES,
    IFRS_VALUES,
    _ifrs_rows,
    _non_consolidated_trap_rows,
)

DIVIDEND_KEYS = ["dividend_per_share", "interim_dividend_per_share"]
# 窓のコンテキスト（当期＋過去4期）と相対年度の表示。
WINDOW_CONTEXTS = [
    (4, "Prior4YearDuration", "4期前"),
    (3, "Prior3YearDuration", "3期前"),
    (2, "Prior2YearDuration", "2期前"),
    (1, "Prior1YearDuration", "前期"),
    (0, "CurrentYearDuration", "当期"),
]


def _parse(rows):
    module = _require_financials_module()
    return module.parse_financial_csv(_financial_csv_bytes(rows))


def _window_rows(window, *, suffix="_NonConsolidatedMember",
                 basis="個別"):
    """窓（years_ago -> (年間, 中間)。Noneは「－」、"absent"は行なし）
    の配当行を作る。当期・前期は _annual_rows 側でも出るため、
    ここでは過去2〜4期だけを出す。既定は実物形の単体行。"""
    rows = []
    for years_ago, context, rel in WINDOW_CONTEXTS:
        if years_ago < 2 or years_ago not in window:
            continue
        annual, interim = window[years_ago]
        for key, value in (("dividend_per_share", annual),
                           ("interim_dividend_per_share", interim)):
            if value == "absent":
                continue
            rows.append(_csv_row(
                SUMMARY_ELEMENTS[key], context + suffix,
                "－" if value is None else value,
                basis=basis, relative=rel, kind="期間",
                unit="JPYPerShares"))
    return rows


def _dividend_row(key, context, value, *, basis="個別",
                  relative="当期", unit="JPYPerShares"):
    return _csv_row(
        SUMMARY_ELEMENTS[key], context, value, basis=basis,
        relative=relative, kind="期間", unit=unit)


def _require_build():
    tool = _require_tool_module()
    func = getattr(tool, "build_dividend_history", None)
    assert callable(func), (
        "app.core.ai_edinet_financials.build_dividend_history が"
        "ありません（系列化の入口）")
    return func


def _period(end_year, window, *, submit=None, absent=()):
    """annual 期間dict。window は古い順の (年間, 中間) 5件か、
    years_ago -> (年間, 中間) の dict。absent は
    (years_ago, 項目キー) の組で、その項目を行なしにする。"""
    if not isinstance(window, dict):
        window = {4 - i: pair for i, pair in enumerate(window)}
    entries = []
    for years_ago in (4, 3, 2, 1, 0):
        annual, interim = window.get(years_ago, ("absent", "absent"))
        absent_items = [
            key for key, value in
            (("dividend_per_share", annual),
             ("interim_dividend_per_share", interim))
            if value == "absent" or (years_ago, key) in absent]
        entries.append({
            "years_ago": years_ago,
            "dividend_per_share":
                None if annual == "absent" else annual,
            "interim_dividend_per_share":
                None if interim == "absent" else interim,
            "absent_items": absent_items,
        })
    return {
        "period_start": date(end_year - 1, 4, 1),
        "period_end": date(end_year, 3, 31),
        "basis": "consolidated", "accounting_standard": "japanese",
        "values": dict(CURRENT_VALUES), "absent_items": [],
        "dividend_window": entries,
        "source": {
            "doc_id": f"S100{end_year}",
            "doc_description":
                f"有価証券報告書－第{end_year - 1926}期",
            "submit_datetime": submit or datetime(end_year, 6, 25, 15, 0),
        },
    }


# ------------------------------------------------- 解析用テストDB
# 432／437と同じ形（fixtureはimportでは登録されないため定義する）。

@pytest.fixture()
def analysis_db():
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    _ensure_analysis_test_db()
    conn = psycopg.connect(_analysis_test_db_url(), row_factory=dict_row)
    try:
        from app import edinet_index
        edinet_index.ensure_schema(conn)
        conn.commit()
    except Exception:
        conn.rollback()
    existing = {
        row["table_name"] for row in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'").fetchall()
    }
    for table in ("edinet_documents", "edinet_index_progress",
                  "edinet_financial_series",
                  "edinet_financial_extractions",
                  "edinet_financial_jobs"):
        if table in existing:
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
    conn.commit()
    yield conn
    conn.close()


@pytest.fixture()
def financial_env(monkeypatch):
    try:
        from app import edinet_financials
    except Exception:
        edinet_financials = None
    http = _FakeDocumentHttp()
    events = []
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    if edinet_financials is not None:
        monkeypatch.setattr(
            edinet_financials, "httpx", http.namespace())
        monkeypatch.setattr(
            edinet_financials, "emit_event",
            lambda event, severity="INFO", **attrs: events.append(
                {"event": event, "severity": severity,
                 "attributes": dict(attrs)}))
    monkeypatch.delenv("EDINET_API_KEY", raising=False)
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    return SimpleNamespace(http=http, events=events, sleeps=sleeps,
                           sleep=fake_sleep)


def _seed_csv(env, conn, doc_id, rows, **doc_overrides):
    _seed_document(conn, doc_id, **doc_overrides)
    env.http.responses[doc_id] = _FakeResponse(
        content=_zip_bytes(_financial_csv_bytes(rows)))


# ------------------------------------------------- 抽出: 日本基準

def test_parse_dividend_current_and_prior():
    result = _parse(_annual_rows(CURRENT_VALUES, PRIOR_VALUES))
    for key in DIVIDEND_KEYS:
        assert result["current"][key] == CURRENT_VALUES[key], key
        assert result["prior"][key] == PRIOR_VALUES[key], key
        assert key not in result["absent_items"], key
        assert key not in result["prior_absent_items"], key


def test_parse_dividend_decimal_yen_sen():
    """配当は円銭の小数（EPSと同じ float）で保持する。"""
    values = {**CURRENT_VALUES, "dividend_per_share": 82.5,
              "interim_dividend_per_share": 31.25}
    result = _parse(_annual_rows(values))
    assert result["current"]["dividend_per_share"] == 82.5
    assert result["current"]["interim_dividend_per_share"] == 31.25


def test_parse_dividend_window_five_years():
    """有報の5年窓（当期＋過去4期）を古い順に保持する。

    無配年の「－」は行ありの None、中間だけ行が無い年は
    absent_items で区別する。窓以外の項目の過去期行は
    当期・前期を汚さない。
    """
    window = {4: (40.0, 15.0), 3: (None, None), 2: (50.0, "absent")}
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _window_rows(window)
    # EPSの過去期行（経営指標等の表には同じく5年分ある）。
    rows.append(_csv_row(
        SUMMARY_ELEMENTS["basic_eps"], "Prior2YearDuration", "111.11",
        relative="2期前", kind="期間", unit="JPYPerShares"))
    result = _parse(rows)
    assert result["dividend_window"] == [
        {"years_ago": 4, "dividend_per_share": 40.0,
         "interim_dividend_per_share": 15.0, "absent_items": []},
        {"years_ago": 3, "dividend_per_share": None,
         "interim_dividend_per_share": None, "absent_items": []},
        {"years_ago": 2, "dividend_per_share": 50.0,
         "interim_dividend_per_share": None,
         "absent_items": ["interim_dividend_per_share"]},
        {"years_ago": 1, "dividend_per_share": 70.0,
         "interim_dividend_per_share": 25.0, "absent_items": []},
        {"years_ago": 0, "dividend_per_share": 80.0,
         "interim_dividend_per_share": 30.0, "absent_items": []},
    ]
    # 当期・前期の項目値と窓が一致し、EPSは過去期行に汚されない。
    assert result["current"]["dividend_per_share"] == 80.0
    assert result["prior"]["dividend_per_share"] == 70.0
    assert result["current"]["basic_eps"] == \
        CURRENT_VALUES["basic_eps"]
    assert result["prior"]["basic_eps"] == PRIOR_VALUES["basic_eps"]


def test_parse_dividend_window_absent_years():
    """上場直後などで過去期の行が無い年は行なしとして保持する。"""
    result = _parse(_annual_rows(CURRENT_VALUES, PRIOR_VALUES))
    window = result["dividend_window"]
    assert [entry["years_ago"] for entry in window] == [4, 3, 2, 1, 0]
    for entry in window[:3]:
        assert entry["dividend_per_share"] is None
        assert sorted(entry["absent_items"]) == sorted(DIVIDEND_KEYS)


def test_parse_dividend_real_shape_non_consolidated_only():
    """実物形（7595有報S100YF23）: 配当は単体行だけにあり、
    連結行は無い。連結期間でも当期・前期・5年窓へ入る。

    EPSは従来どおり連結行の値で、配当だけが例外として単体行を
    使うことを併せて固定する。
    """
    annual = [15.75, 18.25, 22.50, 27.50, 80.00]
    interim = [7.50, 8.25, 10.00, 12.50, 20.00]
    rows = _annual_rows(
        CURRENT_VALUES, PRIOR_VALUES, omit=tuple(DIVIDEND_KEYS))
    for (years_ago, context, rel), annual_value, interim_value in \
            zip(WINDOW_CONTEXTS, annual, interim):
        rows.append(_dividend_row(
            "dividend_per_share",
            context + "_NonConsolidatedMember", annual_value,
            relative=rel))
        rows.append(_dividend_row(
            "interim_dividend_per_share",
            context + "_NonConsolidatedMember", interim_value,
            relative=rel))
    result = _parse(rows)
    assert result["basis"] == "consolidated"
    assert result["current"]["dividend_per_share"] == 80.00
    assert result["current"]["interim_dividend_per_share"] == 20.00
    assert result["prior"]["dividend_per_share"] == 27.50
    assert result["prior"]["interim_dividend_per_share"] == 12.50
    for key in DIVIDEND_KEYS:
        assert key not in result["absent_items"], key
        assert key not in result["prior_absent_items"], key
    assert [entry["dividend_per_share"]
            for entry in result["dividend_window"]] == annual
    assert [entry["interim_dividend_per_share"]
            for entry in result["dividend_window"]] == interim
    assert all(entry["absent_items"] == []
               for entry in result["dividend_window"])
    # EPSは連結行が正のまま（配当の例外に引きずられない）。
    assert result["current"]["basic_eps"] == \
        CURRENT_VALUES["basic_eps"]


def test_parse_dividend_non_consolidated_wins_over_plain_row():
    """単体行と接尾辞なしの行が両方あれば単体行を正とする。

    窓も同じで、単体行の無い年度だけ接尾辞なしの行で補う。
    """
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    for key in DIVIDEND_KEYS:
        rows.append(_dividend_row(
            key, "CurrentYearDuration", "11.0", basis="連結"))
        rows.append(_dividend_row(
            key, "Prior1YearDuration", "12.0", basis="連結",
            relative="前期"))
    # 窓: 2期前は単体行と接尾辞なしが競合、3期前は接尾辞なしだけ。
    rows += _window_rows({2: (50.0, 20.0)})
    rows += _window_rows({2: (99.0, 99.0), 3: (40.0, 15.0)},
                         suffix="", basis="連結")
    result = _parse(rows)
    assert result["basis"] == "consolidated"
    assert result["current"]["dividend_per_share"] == 80.0
    assert result["current"]["interim_dividend_per_share"] == 30.0
    assert result["prior"]["dividend_per_share"] == 70.0
    window = {entry["years_ago"]: entry
              for entry in result["dividend_window"]}
    assert window[2]["dividend_per_share"] == 50.0
    assert window[2]["interim_dividend_per_share"] == 20.0
    assert window[3]["dividend_per_share"] == 40.0
    assert window[3]["interim_dividend_per_share"] == 15.0


def test_parse_dividend_plain_row_only_fallback():
    """接尾辞なしの行しか無い書類でも配当を取る。

    単体のみの会社では接尾辞なしが単体であり、単体行
    （_NonConsolidatedMember）が無い期間はそちらで補う。
    期間ごとに補う（当期は単体行・前期は接尾辞なし、も可）。
    """
    rows = _annual_rows(
        CURRENT_VALUES, PRIOR_VALUES, omit=tuple(DIVIDEND_KEYS))
    rows.append(_dividend_row(
        "dividend_per_share", "CurrentYearDuration", "80.0",
        basis="連結"))
    rows.append(_dividend_row(
        "interim_dividend_per_share", "CurrentYearDuration", "30.0",
        basis="連結"))
    rows.append(_dividend_row(
        "dividend_per_share", "Prior1YearDuration", "70.0",
        basis="連結", relative="前期"))
    rows.append(_dividend_row(
        "interim_dividend_per_share", "Prior1YearDuration", "25.0",
        basis="連結", relative="前期"))
    result = _parse(rows)
    assert result["current"]["dividend_per_share"] == 80.0
    assert result["prior"]["dividend_per_share"] == 70.0
    window = {entry["years_ago"]: entry
              for entry in result["dividend_window"]}
    assert window[0]["interim_dividend_per_share"] == 30.0
    assert window[1]["interim_dividend_per_share"] == 25.0

    mixed = _annual_rows(
        CURRENT_VALUES, PRIOR_VALUES, omit=tuple(DIVIDEND_KEYS))
    mixed.append(_dividend_row(
        "dividend_per_share",
        "CurrentYearDuration_NonConsolidatedMember", "80.0"))
    mixed.append(_dividend_row(
        "dividend_per_share", "Prior1YearDuration", "70.0",
        basis="連結", relative="前期"))
    result = _parse(mixed)
    assert result["current"]["dividend_per_share"] == 80.0
    assert result["prior"]["dividend_per_share"] == 70.0


def test_parse_dividend_non_consolidated_dash_is_definitive():
    """単体行が「－」（無配）なら接尾辞なしの値で上書きしない。"""
    rows = _annual_rows(CURRENT_VALUES, omit=tuple(DIVIDEND_KEYS))
    rows.append(_dividend_row(
        "dividend_per_share",
        "CurrentYearDuration_NonConsolidatedMember", "－"))
    rows.append(_dividend_row(
        "dividend_per_share", "CurrentYearDuration", "80.0",
        basis="連結"))
    result = _parse(rows)
    assert result["current"]["dividend_per_share"] is None
    assert "dividend_per_share" not in result["absent_items"]
    window = {entry["years_ago"]: entry
              for entry in result["dividend_window"]}
    assert window[0]["dividend_per_share"] is None
    assert "dividend_per_share" not in window[0]["absent_items"]


def test_parse_dividend_non_consolidated_only_company():
    """単体しか無い会社では単体行の配当と窓を取る（従来どおり）。"""
    individual = _parse(_annual_rows(
        CURRENT_VALUES, PRIOR_VALUES, basis="個別",
        extra_rows=_window_rows({2: (50.0, 20.0)})))
    assert individual["basis"] == "non_consolidated"
    assert individual["current"]["dividend_per_share"] == 80.0
    entry = individual["dividend_window"][2]  # years_ago=2
    assert entry["dividend_per_share"] == 50.0
    assert entry["interim_dividend_per_share"] == 20.0


def test_parse_dividend_unit_and_segment_rows_ignored():
    """単位が JPYPerShares でない行とセグメント別行は拾わない。"""
    rows = _annual_rows(
        CURRENT_VALUES, omit=tuple(DIVIDEND_KEYS))
    rows.append(_dividend_row(
        "dividend_per_share",
        "CurrentYearDuration_NonConsolidatedMember", "999000000",
        unit="JPY"))
    rows.append(_csv_row(
        SUMMARY_ELEMENTS["dividend_per_share"],
        "CurrentYearDuration_AutomobileSegmentMember", "999.0",
        unit="JPYPerShares"))
    result = _parse(rows)
    assert result["current"]["dividend_per_share"] is None
    assert "dividend_per_share" in result["absent_items"]


def test_parse_dividend_window_conflicting_duplicate_fails():
    """窓の同一コンテキストで値が食い違う重複は抽出を失敗させる。"""
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _window_rows({3: (40.0, 15.0)})
    rows.append(_dividend_row(
        "dividend_per_share",
        "Prior3YearDuration_NonConsolidatedMember", "41.0",
        relative="3期前"))
    with pytest.raises(ValueError):
        _parse(rows)


def test_parse_interim_document_has_no_dividend_window():
    """半期報告書では配当の5年窓を持たない（有報の表が正）。

    当期・前期の配当項目自体は単体行から取る。
    """
    result = _parse(_interim_rows(CURRENT_VALUES, PRIOR_VALUES))
    assert result["dividend_window"] == []
    assert result["current"]["dividend_per_share"] == 80.0
    assert result["prior"]["dividend_per_share"] == 70.0


# ------------------------------------------------- 抽出: IFRS

def test_parse_ifrs_dividend_from_non_consolidated_row():
    """IFRSでも配当は提出会社（単体）の表の行が正。

    同居する単体（日本基準）行のうち、配当と発行済株式総数だけは
    例外として拾い、EPS・売上高等はIFRS連結行のまま単体行で
    補わない。窓も単体行から組み立てる。
    """
    rows = _ifrs_rows(IFRS_VALUES, IFRS_PRIOR_VALUES)
    rows += _non_consolidated_trap_rows()
    rows += _window_rows({2: (75.0, 28.0)})
    result = _parse(rows)
    assert result["accounting_standard"] == "ifrs"
    assert result["basis"] == "consolidated"
    assert result["current"]["dividend_per_share"] == 90.0
    assert result["current"]["interim_dividend_per_share"] == 35.0
    assert result["prior"]["dividend_per_share"] == 85.0
    assert result["prior"]["interim_dividend_per_share"] == 30.0
    entry = result["dividend_window"][2]  # years_ago=2
    assert entry["dividend_per_share"] == 75.0
    assert entry["interim_dividend_per_share"] == 28.0
    # 配当以外の単体行は拾わない（既存の振る舞い）。
    assert result["current"]["basic_eps"] == IFRS_VALUES["basic_eps"]
    assert result["current"]["net_sales"] == IFRS_VALUES["net_sales"]


def test_parse_ifrs_dividend_exception_but_eps_not_supplemented():
    """IFRSで配当の単体行だけがあっても取り、EPSは単体で補わない。

    配当が例外であることと、EPSの既存ガードが残ることを
    同じ書類で固定する。
    """
    rows = _ifrs_rows(
        IFRS_VALUES, omit=tuple(DIVIDEND_KEYS) + ("basic_eps",))
    rows.append(_dividend_row(
        "dividend_per_share",
        "CurrentYearDuration_NonConsolidatedMember", "90.0"))
    rows.append(_csv_row(
        SUMMARY_ELEMENTS["basic_eps"],
        "CurrentYearDuration_NonConsolidatedMember", "111.11",
        basis="個別", unit="JPYPerShares"))
    result = _parse(rows)
    assert result["current"]["dividend_per_share"] == 90.0
    assert "dividend_per_share" not in result["absent_items"]
    assert result["current"]["basic_eps"] is None
    assert "basic_eps" in result["absent_items"]


def test_parse_ifrs_dividend_plain_row_fallback_and_priority():
    """IFRSでも単体行が正で、無ければ接尾辞なしの行で補う。"""
    plain_only = _ifrs_rows(IFRS_VALUES, omit=tuple(DIVIDEND_KEYS))
    plain_only.append(_dividend_row(
        "dividend_per_share", "CurrentYearDuration", "91.0",
        basis="その他"))
    result = _parse(plain_only)
    assert result["current"]["dividend_per_share"] == 91.0

    both = _ifrs_rows(IFRS_VALUES, omit=tuple(DIVIDEND_KEYS))
    both.append(_dividend_row(
        "dividend_per_share", "CurrentYearDuration", "91.0",
        basis="その他"))
    both.append(_dividend_row(
        "dividend_per_share",
        "CurrentYearDuration_NonConsolidatedMember", "90.0"))
    result = _parse(both)
    assert result["current"]["dividend_per_share"] == 90.0


# ------------------------------------------------- 既存キャッシュの版上げ

def _seed_series(conn, standard):
    conn.execute(
        "INSERT INTO edinet_financial_series"
        "(stock_code, period_kind, period_start, period_end, basis,"
        " accounting_standard, values, absent_items, source_doc_id,"
        " source_doc_description, source_submit_datetime)"
        " VALUES (%s, 'annual', %s, %s, 'consolidated', %s, %s, %s,"
        " 'S100TEST1', '有価証券報告書－第100期', %s)",
        ("9999", date(2025, 4, 1), date(2026, 3, 31), standard,
         Jsonb(CURRENT_VALUES), Jsonb([]),
         datetime(2026, 6, 25, 15, 0)))
    conn.commit()


def _seed_extraction(conn, mapping_version):
    conn.execute(
        "INSERT INTO edinet_financial_extractions"
        "(stock_code, status, reason, source_doc_ids, mapping_version)"
        " VALUES (%s, 'ok', NULL, %s, %s)",
        ("9999", Jsonb(["S100TEST1"]), mapping_version))
    conn.commit()


@pytest.mark.parametrize("standard", ["japanese", "ifrs"])
@pytest.mark.parametrize("mapping_version", [4, 3])
def test_cache_before_dividend_fix_mapping_is_stale(
        analysis_db, standard, mapping_version):
    """単体行修正前（対応表の版4以下）のキャッシュは再抽出が必要。

    版4のキャッシュは配当が連結行前提で空になっているため、
    日本基準・IFRSのどちらでも stale にする。
    """
    module = _require_financials_module()
    _seed_document(analysis_db)
    module.ensure_financial_schema(analysis_db)
    _seed_series(analysis_db, standard)
    _seed_extraction(analysis_db, mapping_version)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "stale"
    assert result["reason"]
    assert result["annual"]  # 古いキャッシュは併せて返す


def test_reextraction_fills_dividend_and_window(
        analysis_db, financial_env):
    """再抽出後は配当項目と5年窓がキャッシュに入り、版が上がる。"""
    module = _require_financials_module()
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += _window_rows({4: (40.0, 15.0), 3: (50.0, 20.0),
                          2: (60.0, 22.0)})
    _seed_csv(financial_env, analysis_db, "S100TEST1", rows)
    module.ensure_financial_schema(analysis_db)
    _seed_series(analysis_db, "japanese")
    _seed_extraction(analysis_db, 4)
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    latest = result["annual"][-1]
    assert latest["values"]["dividend_per_share"] == 80.0
    assert latest["values"]["interim_dividend_per_share"] == 30.0
    assert [entry["dividend_per_share"]
            for entry in latest["dividend_window"]] == \
        [40.0, 50.0, 60.0, 70.0, 80.0]
    version = analysis_db.execute(
        "SELECT mapping_version FROM edinet_financial_extractions"
        " WHERE stock_code = '9999'").fetchone()["mapping_version"]
    assert version == 6


# ------------------------------------------------- 発行済株式総数の小数表記

def _issued_shares_row(value, *, prior=False):
    context = ("Prior1YearInstant" if prior
               else "CurrentYearInstant") + "_NonConsolidatedMember"
    return _csv_row(
        SUMMARY_ELEMENTS["issued_shares"], context, value,
        basis="個別", relative="前期" if prior else "当期",
        kind="時点", unit="shares")


def _rows_with_issued_shares(current, prior=None):
    rows = _annual_rows(
        CURRENT_VALUES, PRIOR_VALUES, omit=("issued_shares",))
    rows.append(_issued_shares_row(current))
    if prior is not None:
        rows.append(_issued_shares_row(prior, prior=True))
    return rows


def test_parse_issued_shares_decimal_integral_kept_as_int():
    """小数表記でも整数値なら従来どおり int で保持する。

    実例 ``4896500.00``（3139等）。抽出全体が失敗せず、他の
    項目（配当含む）も従来どおり入る。
    """
    result = _parse(_rows_with_issued_shares(
        "4896500.00", prior="4800000.00"))
    assert result["current"]["issued_shares"] == 4_896_500
    assert isinstance(result["current"]["issued_shares"], int)
    assert result["prior"]["issued_shares"] == 4_800_000
    assert isinstance(result["prior"]["issued_shares"], int)
    assert "issued_shares" not in result["absent_items"]
    assert result["current"]["net_sales"] == \
        CURRENT_VALUES["net_sales"]
    assert result["current"]["dividend_per_share"] == 80.0


def test_parse_issued_shares_fractional_kept_as_float():
    """端数のある口数（REITの ``2544.81``）は float で保持する。

    切り捨て・丸めで水準を変えず、抽出全体も失敗しない。
    """
    result = _parse(_rows_with_issued_shares("2544.81"))
    assert result["current"]["issued_shares"] == 2544.81
    assert isinstance(result["current"]["issued_shares"], float)
    assert "issued_shares" not in result["absent_items"]
    assert result["current"]["net_sales"] == \
        CURRENT_VALUES["net_sales"]
    assert result["current"]["dividend_per_share"] == 80.0


def test_parse_issued_shares_same_value_other_notation_deduped():
    """同じ値の別表記（整数と小数表記）の重複は食い違いにしない。"""
    rows = _annual_rows(CURRENT_VALUES)
    rows.append(_issued_shares_row(
        f"{CURRENT_VALUES['issued_shares']}.00"))
    result = _parse(rows)
    assert result["current"]["issued_shares"] == \
        CURRENT_VALUES["issued_shares"]


def test_parse_issued_shares_fractional_conflict_rejected():
    """端数同士でも値が食い違う重複は従来どおり失敗させる。"""
    rows = _rows_with_issued_shares("2544.81")
    rows.append(_issued_shares_row("2544.82"))
    with pytest.raises(ValueError) as excinfo:
        _parse(rows)
    assert "重複" in str(excinfo.value)


def test_format_and_indicator_fractional_issued_shares_not_truncated():
    """端数のある発行済株式総数を表示で切り捨てない。

    財務系列表で ``2,544.81`` の水準を保つ。計算済み指標の時価総額は
    Issue #584 で日次スナップショット保存値をそのまま使うため、
    端数のある保存値254.481百万円も切り捨てずに出す。
    """
    from app.core.ai_context_indicators import build_indicator_section

    period = _period(2026, [(40.0, 15.0), (50.0, 20.0),
                             (60.0, 22.0), (70.0, 25.0),
                             (80.0, 30.0)])
    period["values"] = {**CURRENT_VALUES, "issued_shares": 2544.81}
    assert "2,544.81" in _format([period])

    price = {"value": 100_000, "as_of": date(2026, 12, 18),
             "source": "現在値（夜間取得）"}
    try:
        section = build_indicator_section(
            price, None, [period],
            saved_indicators={
                "pbr": None, "pbr_disc_date": None,
                "equity_ratio": None, "equity_ratio_disc_date": None,
                "market_cap_m": 254.481,
                "market_cap_disc_date": date(2026, 2, 12),
                "roe": None, "roe_disc_date": None})
    except TypeError as error:
        # #584 実装前は saved_indicators 未対応（従来呼び方へ落とす）
        if "unexpected keyword" not in str(error) \
                or "saved_indicators" not in str(error):
            raise
        section = build_indicator_section(price, None, [period])
    market_cap = next(
        line for line in section.splitlines()
        if line.startswith("- 時価総額:"))
    assert "254.481百万円" in market_cap, market_cap
    assert "保存値" in market_cap, market_cap


# ------------------------------------------------- 系列化（文脈側）

def test_build_history_split_adjustment_and_latest_priority():
    """株式分割（1対4）を跨いでも重なりの比率で繋がる。

    2025年有報から過去期が分割調整済み（1/4）で記載される。
    2020年は2024年有報にしか無いため、重なり（2021〜2024年）の
    比率 1/4 で調整する。中間配当も同じ比率で調整する。
    """
    annual = [
        _period(2024, [(40.0, 16.0), (44.0, 18.0), (48.0, 20.0),
                       (52.0, 22.0), (56.0, 24.0)]),
        _period(2025, [(11.0, 4.5), (12.0, 5.0), (13.0, 5.5),
                       (14.0, 6.0), (16.0, 7.0)]),
        _period(2026, [(12.0, 5.0), (13.0, 5.5), (14.0, 6.0),
                       (16.0, 7.0), (20.0, 8.0)]),
    ]
    history = _require_build()(annual)
    assert [entry["period_end"] for entry in history] == [
        date(year, 3, 31) for year in range(2020, 2027)]
    assert [entry["dividend_per_share"] for entry in history] == \
        pytest.approx([10.0, 11.0, 12.0, 13.0, 14.0, 16.0, 20.0])
    assert [entry["interim_dividend_per_share"]
            for entry in history] == \
        pytest.approx([4.0, 4.5, 5.0, 5.5, 6.0, 7.0, 8.0])
    # 出典は各年度の値を供給した有報（2020年は2024年有報）。
    assert history[0]["source"]["doc_id"] == "S1002024"
    assert history[-1]["source"]["doc_id"] == "S1002026"
    assert history[-1]["source"]["submit_datetime"] == \
        datetime(2026, 6, 25, 15, 0)


def test_build_history_ten_documents_fourteen_years():
    """有報10件の5年窓を繋ぐと14年分になる（検証事実の形）。"""
    annual = []
    for end_year in range(2017, 2027):
        window = [(float(year - 2000), float(year - 2000) / 2)
                  for year in range(end_year - 4, end_year + 1)]
        annual.append(_period(end_year, window))
    history = _require_build()(annual)
    assert len(history) == 14
    assert history[0]["period_end"] == date(2013, 3, 31)
    assert history[-1]["period_end"] == date(2026, 3, 31)
    assert [entry["dividend_per_share"] for entry in history] == \
        pytest.approx([float(year - 2000)
                       for year in range(2013, 2027)])


def test_build_history_no_dividend_year_stays_dash():
    """無配年（「－」）は0にせず、比率の材料にもしない。"""
    annual = [
        _period(2025, [(40.0, 16.0), (44.0, 18.0), (None, None),
                       (52.0, 22.0), (56.0, 24.0)]),
        _period(2026, [(11.0, 4.5), (None, None), (13.0, 5.5),
                       (14.0, 6.0), (20.0, 8.0)]),
    ]
    history = _require_build()(annual)
    by_year = {entry["period_end"].year: entry for entry in history}
    # 2021年は重なりの比率（2022・2024・2025年で 1/4）で調整。
    assert by_year[2021]["dividend_per_share"] == pytest.approx(10.0)
    assert by_year[2023]["dividend_per_share"] is None
    assert by_year[2023]["interim_dividend_per_share"] is None
    assert "dividend_per_share" not in by_year[2023]["absent_items"]


def test_build_history_absent_filled_but_dash_is_definitive():
    """行なしは古い有報で補い、「－」は無配として確定する。"""
    older = _period(2025, [(40.0, 16.0), (44.0, 18.0), (48.0, 20.0),
                           (52.0, 22.0), (56.0, 24.0)])
    newer = _period(
        2026, [(11.0, 4.5), ("absent", "absent"), (None, None),
               (14.0, 6.0), (20.0, 8.0)])
    history = _require_build()([older, newer])
    by_year = {entry["period_end"].year: entry for entry in history}
    # 2023年は新しい有報に行が無いため古い有報の値を調整して使う。
    assert by_year[2023]["dividend_per_share"] == pytest.approx(12.0)
    assert by_year[2023]["source"]["doc_id"] == "S1002025"
    # 2024年は新しい有報が「－」のため無配として確定する。
    assert by_year[2024]["dividend_per_share"] is None
    assert by_year[2024]["source"]["doc_id"] == "S1002026"


def test_build_history_without_overlap_ratio_stops():
    """重なりが全て無配で比率を取れない場合、それ以前は含めない。

    水準を確認できないまま繋ぐと、分割を跨いだときに誤った
    水準の系列を渡してしまうため。
    """
    annual = [
        _period(2025, [(40.0, 16.0), (None, None), (None, None),
                       (None, None), (None, None)]),
        _period(2026, [(None, None)] * 4 + [(20.0, 8.0)]),
    ]
    history = _require_build()(annual)
    assert [entry["period_end"].year for entry in history] == \
        [2022, 2023, 2024, 2025, 2026]
    assert history[-1]["dividend_per_share"] == 20.0


def test_build_history_no_dividend_rows_is_empty():
    """配当の行がどの窓にも無い銘柄（REIT等）は空の系列。"""
    annual = [_period(2026, [("absent", "absent")] * 5)]
    assert _require_build()(annual) == []
    # 旧キャッシュ（窓自体が無い）でも落ちない。
    legacy = _period(2026, [(80.0, 30.0)] * 5)
    del legacy["dividend_window"]
    assert _require_build()([legacy]) == []


def test_build_history_february_leap_year_not_duplicated():
    """2月決算のうるう年で同じ年度が2行に重複しない。

    うるう年の期末は2月29日、その前後の年は2月28日のため、
    窓の年度を日付の完全一致で重ねると2020年・2024年が
    28日と29日の2行になる（PR #524レビュー要対応）。
    年度は（年・月）で重ね、決算期は実期末日（うるう年は
    29日）を表示する。
    """
    annual = []
    for end, window in (
            (date(2023, 2, 28),
             [(10.0, 5.0), (11.0, 5.0), (12.0, 6.0),
              (13.0, 6.0), (14.0, 7.0)]),
            (date(2024, 2, 29),
             [(11.0, 5.0), (12.0, 6.0), (13.0, 6.0),
              (14.0, 7.0), (15.0, 7.0)]),
            (date(2025, 2, 28),
             [(12.0, 6.0), (13.0, 6.0), (14.0, 7.0),
              (15.0, 7.0), (16.0, 8.0)])):
        period = _period(end.year, window)
        period["period_end"] = end
        annual.append(period)
    history = _require_build()(annual)
    assert [entry["period_end"] for entry in history] == [
        date(2019, 2, 28), date(2020, 2, 29), date(2021, 2, 28),
        date(2022, 2, 28), date(2023, 2, 28), date(2024, 2, 29),
        date(2025, 2, 28)]
    assert [entry["dividend_per_share"] for entry in history] == \
        pytest.approx([10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0])
    assert [entry["interim_dividend_per_share"]
            for entry in history] == \
        pytest.approx([5.0, 5.0, 6.0, 6.0, 7.0, 7.0, 8.0])


# ------------------------------------------------- 整形（文脈の節）

def _dividend_section(text):
    assert "## 配当履歴" in text, text
    return text.split("## 配当履歴", 1)[1]


def _dividend_rows(text):
    """配当履歴の表の行を決算期（YYYY-MM-DD）-> セル列で返す。"""
    rows = {}
    for line in _dividend_section(text).splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|")
                 .split("|")]
        if len(cells) >= 4 and len(cells[0]) == 10 and \
                cells[0][4] == "-":
            rows[cells[0]] = cells
    return rows


def _format(annual):
    tool = _require_tool_module()
    result = _series_result(annual=annual)
    return tool.format_financial_series(result)


def test_format_dividend_history_section():
    """配当履歴の節に年度・年間（特別配当込み）・中間・出典を出す。"""
    annual = [
        _period(2025, [(11.0, 4.5), (12.0, 5.0), (13.0, 5.5),
                       (14.0, 6.0), (16.0, 7.0)]),
        _period(2026, [(12.0, 5.0), (13.0, 5.5), (14.0, 6.0),
                       (16.0, 7.0), (20.0, 8.0)]),
    ]
    text = _format(annual)
    section = _dividend_section(text)
    assert "年間配当" in section and "特別配当込み" in section
    assert "中間配当" in section
    # 注記: 特別配当込み・分割調整の水準・四半期配当の意味ずれ。
    assert "特別配当" in section
    assert "分割" in section
    assert "四半期配当" in section
    rows = _dividend_rows(text)
    assert sorted(rows) == [f"{year}-03-31"
                            for year in range(2021, 2027)]
    assert rows["2026-03-31"][1] == "20"
    assert rows["2026-03-31"][2] == "8"
    assert rows["2021-03-31"][1] == "11"
    # 出典はEDINET有報と提出日を年度ごとに示す。
    assert "有価証券報告書" in rows["2026-03-31"][3]
    assert "2026-06-25" in rows["2026-03-31"][3]
    assert "2025-06-25" in rows["2021-03-31"][3]
    assert "EDINET" in section


def test_format_dividend_history_dash_and_absent():
    """無配は「－」、行なしは「行なし」と示し0と断定しない。"""
    annual = [_period(2026, [(40.0, 15.0), (None, None),
                             (50.0, "absent"), (70.0, 25.0),
                             (80.0, 30.0)])]
    rows = _dividend_rows(_format(annual))
    assert rows["2023-03-31"][1] == "－"
    assert rows["2023-03-31"][2] == "－"
    assert rows["2024-03-31"][1] == "50"
    assert rows["2024-03-31"][2] == "行なし"


def test_format_dividend_history_adjusted_value_rounded_to_sen():
    """比率調整後の配当は円銭（小数2桁）へ丸めて表示する。

    重なり比率（10/30）で調整した2021年は 31/3=10.333... と
    なり、実在しない精度の長い小数をそのまま出さない
    （PR #524レビュー推奨）。
    """
    annual = [
        _period(2025, [(31.0, 15.0)] + [(30.0, 15.0)] * 4),
        _period(2026, [(10.0, 5.0)] * 5),
    ]
    rows = _dividend_rows(_format(annual))
    assert rows["2021-03-31"][1] == "10.33"


def test_format_dividend_history_reit_out_of_scope():
    """配当の行が無い銘柄（REIT等）は対象外を明示し表を出さない。"""
    annual = [_period(2026, [("absent", "absent")] * 5)]
    section = _dividend_section(_format(annual))
    assert "対象外" in section
    assert "REIT" in section
    assert _dividend_rows(_format(annual)) == {}


def test_format_dividend_history_legacy_cache_missing():
    """旧キャッシュ（窓が無い）は対象外と断定せず不足を明示する。"""
    legacy = _period(2026, [(80.0, 30.0)] * 5)
    del legacy["dividend_window"]
    section = _dividend_section(_format([legacy]))
    assert "不足" in section
    assert "対象外" not in section


def test_context_includes_dividend_history_section():
    """相談文脈（append_context_values）に配当履歴の節が入る。"""
    annual = [_period(2026, [(40.0, 15.0), (50.0, 20.0),
                             (60.0, 22.0), (70.0, 25.0),
                             (80.0, 30.0)])]
    tool = _require_tool_module()
    edinet_text = tool.format_financial_series(
        _series_result(annual=annual))

    def edinet_fetcher(code, **kwargs):
        return {"status": "ok", "stock_code": code,
                "text": edinet_text, "reason": None,
                "series": {"annual": annual, "interim": None}}

    def jgb_fetcher(*args, **kwargs):
        return {"reference_date": date(2026, 12, 10),
                "yield_percent": 1.234,
                "source_url": "https://example.invalid/jgb.csv",
                "fallback": False}

    ctx = ai_context.append_context_values(
        "## 基本情報\n銘柄名: テスト銘柄", "9999",
        jgb_fetcher=jgb_fetcher, edinet_fetcher=edinet_fetcher,
        jquants_fetcher=lambda code, **kwargs: {
            "status": "missing", "text": "業績予想はありません。",
            "reason": "未蓄積", "forecast": None})
    section = _dividend_section(ctx)
    assert "特別配当込み" in section
    assert "2026-03-31" in section and "80" in section


def test_tool_description_and_guidance_mention_dividend_history():
    """ツール説明・ガイダンスに配当履歴が含まれることを示す。"""
    descriptions = [
        tool["function"]["description"] for tool in TOOL_DEFINITIONS
        if tool["function"]["name"] == "get_edinet_financial_series"]
    assert descriptions and "配当履歴" in descriptions[0]
    assert "配当履歴" in TOOL_CARD_GUIDANCE
