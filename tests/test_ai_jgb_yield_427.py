"""Issue #427: AI相談ツールに日本国債10年利回りの取得を追加する。

仕様（Issue #427 と、テスト作成時に固定した振る舞い）:

1. ツール名は ``get_jgb_10y_yield``。用途は「日本国債10年利回りの
   最新値の取得」だけに絞り、引数は持たない（年限・基準日・取得先を
   モデルに選ばせない）。
2. トグルは新設せず、既存の接続ごとの「Webの情報を参照する」
   （``tools_enabled``）に相乗りする。外部（財務省サイト）へ取得に
   行くため。OFF 時は従来どおり tools もガイダンスも送らない。
   利用者向け文言に内部のツール名は出さない。
3. 取得元は財務省「国債金利情報」の当月分CSV
   ``https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv``
   を第一候補とする。実物（2026-12-11 確認）の形式:
   Shift-JIS、1行目は題名（単位 : %）、2行目がヘッダ
   （基準日,1年,…,10年,…,40年）、基準日は和暦（例 R8.12.10）、
   末尾に空行（カンマのみ）と「※…」の注記行がある。欠測は ``-``。
4. 月初など当月分に有効な行（10年列が数値の行）が無い場合は、
   全期間CSV ``.../interest_rate/data/jgbcm_all.csv`` へ
   フォールバックしてその最新値を返す。ただし当月分の取得自体が
   失敗した場合（HTTPエラー・接続エラー・形式不正・リダイレクト）
   はフォールバックせず、失敗として返す（古い値を最新のように
   見せないため。基準日は常に明示するが、障害を隠さない）。
5. 返却文字列には、日本国債10年利回りであること・値（%）・
   基準日（ISO形式）・出典（財務省「国債金利情報」と実際に
   取得したURL）を明示する。
6. 取得失敗時は、理由と「不足として明示し、推測で補わない」旨を
   含む文字列をモデルへ返す（相談自体は失敗にしない。既存ツールの
   流儀どおり ``execute_tool`` は例外を投げず文字列で返す）。
7. キャッシュは Issue #638 でファイル保存キャッシュに変更した
   （次の営業日9時30分まで保持）。詳細は
   tests/test_ai_jgb_yield_cache_638.py が固定する。
8. 最終フェーズ（往復上限到達後）には提供しない。最終フェーズの
   ツールは従来どおり calculate のみ。
9. ログは既存ツール実行ログの型に合わせ、イベント
   ``ai_tool.get_jgb_10y_yield`` に consultation_id・success を
   記録する。成功時は result_chars・reference_date（ISO文字列）・
   yield_percent（数値）・source_url（実際に取得したURL）・
   fallback（全期間CSVへ落としたか）も記録し、失敗時は
   severity=ERROR と空でない reason を記録する。

本ファイルが固定する命名・配置の契約（実装担当への引き渡し）:
    - 実体は新規モジュール ``web/app/core/ai_jgb_yield.py``。
      純粋関数 ``parse_latest_jgb_10y_yield(content: bytes)`` は
      Shift-JIS のCSVバイト列から最新（基準日が最大）の有効行を
      ``{"reference_date": datetime.date, "yield_percent": float}``
      で返す。有効行が無ければ ``None``（フォールバックの合図）。
      ヘッダに「基準日」または「10年」が無い、復号できない等の
      形式不正は ``ValueError``（フォールバックしない合図）。
      10年列はヘッダ名で特定し、列位置に依存しない。和暦は
      昭和・平成・令和（S/H/R）に対応する。
    - HTTP取得の差し替え境界は ``app.core.ai_jgb_yield.httpx``
      （既存 web_fetch と同じく ``httpx.Client(timeout=…,
      follow_redirects=False)`` のコンテキストマネージャ経由。
      タイムアウトは既存ツールと同じ30秒以内）。取得先は上記2つの
      固定URLのみで、リダイレクトは追わない（モデル入力が無いため
      SSRF対策のURL検証は不要だが、宛先は固定する）。
    - ディスパッチとログ記録は ``app.core.ai_tools.execute_tool``
      側に置き、イベント記録は既存の差し替え境界
      ``app.core.ai_tools.emit_event`` を通す（calculate と同じ型）。
    - ツール定義の正は ``app.core.ai_tool_definitions
      .TOOL_DEFINITIONS``（テキスト形式ツールコールの解釈も
      ここから引くため、ヒーリング対象に自動で入る）。
    - ガイダンスはツール有効時のみ付く ``TOOL_CARD_GUIDANCE`` 側に
      入れ、``BASE_INSTRUCTION`` には入れない（OFF時のプロンプトを
      従来とバイト単位で同一に保つ）。

実ネットワーク・実時刻には依存しない。CSVは実物の形式を写した
フィクスチャを Shift-JIS で符号化して使う。

Red の確認（想定）: 現行コードには ai_jgb_yield モジュールも
TOOL_DEFINITIONS の定義もガイダンスも無いため、各テストは
モジュール不存在・定義不存在・ガイダンス不在・不明なツールで
失敗する想定（OFF時プロンプトとテンプレート文言のガード2件だけは
現行でも合格する回帰ガード）。セットアップ由来のエラーでは失敗しないこと。
"""

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import app.core.ai_tools as ai_tools
from app.core import ai_consultation as ac
from app.core.ai_tool_call_text import parse_text_tool_calls

TOOL_NAME = "get_jgb_10y_yield"
CURRENT_URL = (
    "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv")
ALL_URL = (
    "https://www.mof.go.jp/jgbs/reference/interest_rate/"
    "data/jgbcm_all.csv")

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"

# 実物のヘッダ（2026-12-11 確認）。
HEADER = [
    "基準日", "1年", "2年", "3年", "4年", "5年", "6年", "7年",
    "8年", "9年", "10年", "15年", "20年", "25年", "30年", "40年",
]
FOOTER_NOTE = (
    "※最新のcsvデータがダウンロードできない場合、ご利用の"
    "ブラウザにおいてキャッシュの削除を実施し再度ダウンロード"
    "ください。")


def _row(wareki_date, yield_10y, header=HEADER):
    """ヘッダ順に合わせた1行分のセル列を作る（10年以外はダミー）。"""
    cells = []
    for name in header:
        if name == "基準日":
            cells.append(wareki_date)
        elif name == "10年":
            cells.append(str(yield_10y))
        else:
            cells.append("1.000")
    return cells


def _csv_bytes(rows, header=HEADER, title="国債金利情報 (令和8年12月)"):
    """実物の形式（題名行・ヘッダ行・データ行・空行・注記行）を写す。"""
    lines = [title + "," * (len(header) - 2) + ",(単位 : %)",
             ",".join(header)]
    lines += [",".join(row) for row in rows]
    lines.append("," * (len(header) - 1))
    lines.append(FOOTER_NOTE + "," * (len(header) - 1))
    return ("\r\n".join(lines) + "\r\n").encode("shift_jis")


# 当月分（2026年12月）の実物に近いフィクスチャ。最新は12月10日。
CURRENT_CSV = _csv_bytes([
    _row("R8.12.8", "2.720"),
    _row("R8.12.9", "2.694"),
    _row("R8.12.10", "2.681"),
])
# 全期間分の末尾（2026年11月末）に近いフィクスチャ。
ALL_CSV = _csv_bytes(
    [_row("R8.11.27", "2.709"), _row("R8.11.30", "2.710")],
    title="国債金利情報")
# 月初など、当月分にデータ行がまだ無い形。
EMPTY_CURRENT_CSV = _csv_bytes([])
# データ行はあるが10年列がすべて欠測（-）の形。
MISSING_CURRENT_CSV = _csv_bytes([
    _row("R8.12.1", "-"), _row("R8.12.2", "-")])


def _require_jgb_module():
    """ai_jgb_yield モジュールと純粋関数の存在を明示的に失敗させる。"""
    try:
        import app.core.ai_jgb_yield as jgb
    except Exception as e:
        raise AssertionError(
            "app.core.ai_jgb_yield モジュールがありません"
            f"（実体の置き場所の契約）: {e}")
    assert hasattr(jgb, "parse_latest_jgb_10y_yield"), (
        "app.core.ai_jgb_yield に parse_latest_jgb_10y_yield が"
        "ありません")
    return jgb


# ------------------------------------------------------------- フェイク境界

class _FakeResponse:
    def __init__(self, status_code=200, content=b"", headers=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}

    @property
    def text(self):
        return self.content.decode("shift_jis", errors="replace")


class _FakeHttp:
    """ai_jgb_yield.httpx の差し替え。URLごとの応答／例外を返す。"""

    def __init__(self):
        self.responses = {}       # url -> _FakeResponse | Exception
        self.requested_urls = []
        self.client_kwargs = []

    def client_factory(self):
        fake = self

        class _FakeClient:
            def __init__(self, **kwargs):
                fake.client_kwargs.append(kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get(self, url, headers=None, **kwargs):
                fake.requested_urls.append(str(url))
                outcome = fake.responses[str(url)]
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

        return _FakeClient

    def namespace(self):
        return SimpleNamespace(
            Client=self.client_factory(),
            HTTPError=httpx.HTTPError,
            RequestError=httpx.RequestError,
            TimeoutException=httpx.TimeoutException,
            ConnectError=httpx.ConnectError,
        )


@pytest.fixture()
def jgb_env(monkeypatch):
    """httpx と emit_event を差し替え、取得とログを捕捉する。"""
    # モジュール不在はフィクスチャの ERROR ではなく、各テスト本体の
    # _require_jgb_module() で失敗させる（赤の理由を明確にする）。
    try:
        import app.core.ai_jgb_yield as jgb
    except Exception:
        jgb = None
    http = _FakeHttp()
    http.responses[CURRENT_URL] = _FakeResponse(content=CURRENT_CSV)
    http.responses[ALL_URL] = _FakeResponse(content=ALL_CSV)
    if jgb is not None:
        monkeypatch.setattr(jgb, "httpx", http.namespace())
    events = []

    def fake_emit_event(event, severity="INFO", **attributes):
        events.append({"event": event, "severity": severity,
                       "attributes": dict(attributes)})

    monkeypatch.setattr(ai_tools, "emit_event", fake_emit_event)
    return SimpleNamespace(http=http, events=events)


def _jgb_events(events):
    return [e for e in events if e["event"] == f"ai_tool.{TOOL_NAME}"]


def _assert_failure_output(out, reason_marker=None):
    """失敗返却の型: 理由＋不足明示の指示を含み、値を捏造しない。"""
    assert isinstance(out, str)
    assert "取得できませんでした" in out, out
    assert "不足" in out, (
        f"モデルが不足として明示できる文言がありません: {out}")
    assert "推測" in out, (
        f"推測で補わない旨の指示がありません: {out}")
    if reason_marker is not None:
        assert reason_marker in out, (
            f"失敗理由（{reason_marker}）が返却にありません: {out}")


def _assert_failure_log(events, consultation_id):
    rows = _jgb_events(events)
    assert rows, f"ai_tool.{TOOL_NAME} イベントが記録されていません"
    last = rows[-1]
    assert last["severity"] == "ERROR", last
    attrs = last["attributes"]
    assert attrs.get("consultation_id") == consultation_id, attrs
    assert attrs.get("success") in (False, "false"), attrs
    assert str(attrs.get("reason") or "").strip(), (
        f"失敗時のログに理由（reason）が必要です: {attrs}")
    return attrs


# ------------------------------------------------- parse_latest_jgb_10y_yield

def test_parse_returns_latest_row():
    parse = _require_jgb_module().parse_latest_jgb_10y_yield
    result = parse(CURRENT_CSV)
    assert result is not None
    assert result["reference_date"] == date(2026, 12, 10)
    assert result["yield_percent"] == pytest.approx(2.681)


@pytest.mark.parametrize("wareki,expected", [
    ("R8.12.10", date(2026, 12, 10)),   # 令和
    ("R1.5.7", date(2019, 5, 7)),       # 令和元年
    ("H31.4.30", date(2019, 4, 30)),    # 平成（全期間CSVに含まれる）
    ("S49.9.24", date(1974, 9, 24)),    # 昭和（全期間CSVの先頭）
])
def test_parse_converts_wareki_dates(wareki, expected):
    parse = _require_jgb_module().parse_latest_jgb_10y_yield
    result = parse(_csv_bytes([_row(wareki, "1.234")]))
    assert result is not None
    assert result["reference_date"] == expected
    assert result["yield_percent"] == pytest.approx(1.234)


def test_parse_finds_10y_column_by_header_name():
    # 列位置に依存しない: 10年列を先頭側へ移しても正しく拾う。
    header = ["基準日", "10年", "1年", "20年"]
    parse = _require_jgb_module().parse_latest_jgb_10y_yield
    result = parse(_csv_bytes(
        [_row("R8.12.10", "2.681", header=header)], header=header))
    assert result is not None
    assert result["yield_percent"] == pytest.approx(2.681)


def test_parse_skips_missing_latest_and_footer_lines():
    # 最新行の10年が欠測（-）なら、直前の有効行を最新値とする。
    # 末尾の空行・注記行はデータ行として扱わない。
    parse = _require_jgb_module().parse_latest_jgb_10y_yield
    result = parse(_csv_bytes([
        _row("R8.12.9", "2.694"), _row("R8.12.10", "-")]))
    assert result is not None
    assert result["reference_date"] == date(2026, 12, 9)
    assert result["yield_percent"] == pytest.approx(2.694)


def test_parse_accepts_negative_yield():
    # 過去には10年利回りが負だった時期がある。欠測の「-」と
    # 負の数値を取り違えない。
    parse = _require_jgb_module().parse_latest_jgb_10y_yield
    result = parse(_csv_bytes([_row("H28.7.27", "-0.123")]))
    assert result is not None
    assert result["reference_date"] == date(2016, 7, 27)
    assert result["yield_percent"] == pytest.approx(-0.123)


@pytest.mark.parametrize("yield_text", [
    "nan", "NaN", "inf", "-inf", "Infinity", "1_0",
])
def test_parse_rejects_non_finite_or_underscored_yield(yield_text):
    # float() は nan / inf や下線区切り（1_0）も受理するが、CSVの
    # 利回り表記ではない。有効行として成功返却せず、欠測と同じく
    # その行を飛ばす（レビュー Y1 の回帰テスト）。
    parse = _require_jgb_module().parse_latest_jgb_10y_yield
    assert parse(_csv_bytes([_row("R8.12.10", yield_text)])) is None


@pytest.mark.parametrize("yield_text", ["nan", "inf", "1_0"])
def test_parse_skips_invalid_latest_yield_and_uses_previous(yield_text):
    # 最新行の利回りが nan / inf / 1_0 なら、その行を飛ばして
    # 直前の有効行を最新値とする。
    parse = _require_jgb_module().parse_latest_jgb_10y_yield
    result = parse(_csv_bytes([
        _row("R8.12.9", "2.694"), _row("R8.12.10", yield_text)]))
    assert result is not None
    assert result["reference_date"] == date(2026, 12, 9)
    assert result["yield_percent"] == pytest.approx(2.694)


def test_parse_picks_max_date_even_if_rows_out_of_order():
    parse = _require_jgb_module().parse_latest_jgb_10y_yield
    result = parse(_csv_bytes([
        _row("R8.12.10", "2.681"),
        _row("R8.12.8", "2.720"),
        _row("R8.12.9", "2.694"),
    ]))
    assert result is not None
    assert result["reference_date"] == date(2026, 12, 10)
    assert result["yield_percent"] == pytest.approx(2.681)


@pytest.mark.parametrize("content", [EMPTY_CURRENT_CSV,
                                     MISSING_CURRENT_CSV])
def test_parse_returns_none_when_no_valid_row(content):
    # 有効行が無いのは形式不正ではなく「まだデータが無い」。
    # None が全期間CSVへのフォールバックの合図になる。
    parse = _require_jgb_module().parse_latest_jgb_10y_yield
    assert parse(content) is None


@pytest.mark.parametrize("content", [
    # ヘッダに10年列が無い（形式が変わった等）
    _csv_bytes([["R8.12.10", "1.0"]], header=["基準日", "1年"]),
    # ヘッダに基準日が無い
    _csv_bytes([["2.681"]], header=["10年"]),
    # Shift-JISとして復号できない
    b"\xff\xff\xff",
    # 空
    b"",
])
def test_parse_raises_value_error_on_malformed_csv(content):
    parse = _require_jgb_module().parse_latest_jgb_10y_yield
    with pytest.raises(ValueError):
        parse(content)


# ------------------------------------------------------- TOOL_DEFINITIONS

def _jgb_definition():
    definitions = [d for d in ai_tools.TOOL_DEFINITIONS
                   if (d.get("function") or {}).get("name") == TOOL_NAME]
    assert definitions, (
        f"TOOL_DEFINITIONS に {TOOL_NAME} の定義がありません: "
        f"{[(d.get('function') or {}).get('name') for d in ai_tools.TOOL_DEFINITIONS]}")
    assert len(definitions) == 1, f"{TOOL_NAME} の定義は1つだけにしてください"
    return definitions[0]


def test_tool_definitions_include_jgb_yield_without_parameters():
    definition = _jgb_definition()
    assert definition.get("type") == "function"
    func = definition["function"]
    description = func.get("description") or ""
    # 用途を細かく区切る: 何の・どの年限の・どこからかが分かる説明。
    assert "日本国債" in description, description
    assert "10年" in description, description
    assert "財務省" in description, description
    params = func.get("parameters") or {}
    assert params.get("type") == "object"
    # 引数なし。年限・基準日・取得先をモデルに選ばせない。
    assert not (params.get("properties") or {}), params
    assert not (params.get("required") or []), params


def test_tool_definitions_are_existing_plus_jgb_yield():
    names = {(d.get("function") or {}).get("name")
             for d in ai_tools.TOOL_DEFINITIONS}
    assert names == {"web_search", "web_fetch", "read_result",
                     "calculate", TOOL_NAME,
                     "get_edinet_financial_series",
                     "search_edinet_documents",
                     "get_edinet_document"}


def test_jgb_yield_not_offered_in_final_phase():
    # 最終フェーズのツールは calculate のみ（従来どおり）。
    _jgb_definition()
    final_names = {(d.get("function") or {}).get("name")
                   for d in ai_tools.CALCULATE_TOOL_DEFINITIONS}
    assert final_names == {"calculate"}


def test_healing_parses_jgb_yield_text_call():
    content = (f"<tool_call>\n<function={TOOL_NAME}>\n"
               "</function>\n</tool_call>")
    result = parse_text_tool_calls(content)
    assert result == [{"name": TOOL_NAME, "arguments": {}}]


# ------------------------------------------------- トグル・ガイダンス・文言

def test_tools_disabled_prompt_has_no_jgb_yield_guidance():
    # OFF 時は従来とバイト単位で同一: ベース指示にも user 側にも
    # このツールへの言及が混ざらない。
    messages = ac.build_messages("# 手順", "文脈", "要望")
    assert messages[0]["content"] == ac.BASE_INSTRUCTION
    assert TOOL_NAME not in ac.BASE_INSTRUCTION
    assert TOOL_NAME not in messages[1]["content"]


def test_tools_enabled_guidance_mentions_jgb_yield():
    # 有効時の組み立て経路（run_consultation）:
    # system = ベース指示 + TOOL_CARD_GUIDANCE。ガイダンス側に
    # 「日本国債10年利回りはこのツールで取得する」旨が要る。
    assert TOOL_NAME in ac.TOOL_CARD_GUIDANCE, (
        "ツール有効時のガイダンスに get_jgb_10y_yield への言及が"
        f"ありません: {ac.TOOL_CARD_GUIDANCE!r}")
    assert "日本国債" in ac.TOOL_CARD_GUIDANCE
    assert "10年" in ac.TOOL_CARD_GUIDANCE
    assert TOOL_NAME not in ac.BASE_INSTRUCTION


def test_user_facing_templates_do_not_show_internal_tool_name():
    # 回帰ガード（現行でも合格）: 利用者向け文言は既存トグルの
    # 「Webの情報を参照する」のままで、内部名は画面に出さない。
    texts = {p.name: p.read_text(encoding="utf-8")
             for p in TEMPLATES_DIR.rglob("*.html")}
    joined = "\n".join(texts.values())
    assert "Webの情報を参照する" in joined
    assert TOOL_NAME not in joined


# ------------------------------------------------------------ execute_tool

def test_execute_tool_returns_latest_yield_with_date_and_source(jgb_env):
    _require_jgb_module()
    out = ai_tools.execute_tool(TOOL_NAME, {}, consultation_id=42)
    assert isinstance(out, str)
    assert "日本国債" in out and "10年" in out, out
    assert "2.681" in out and "%" in out, out
    assert "基準日" in out and "2026-12-10" in out, out
    assert "出典" in out and "財務省" in out, out
    assert CURRENT_URL in out, out
    # 当月分だけで足りる場合は全期間CSVを取りに行かない。
    assert jgb_env.http.requested_urls == [CURRENT_URL]
    rows = _jgb_events(jgb_env.events)
    assert rows, f"ai_tool.{TOOL_NAME} イベントが記録されていません"
    attrs = rows[-1]["attributes"]
    assert attrs.get("consultation_id") == 42, attrs
    assert attrs.get("success") in (True, "true"), attrs
    assert attrs.get("result_chars") == len(out), attrs
    assert str(attrs.get("reference_date")) == "2026-12-10", attrs
    assert float(attrs.get("yield_percent")) == pytest.approx(2.681)
    assert attrs.get("source_url") == CURRENT_URL, attrs
    assert attrs.get("fallback") in (False, "false"), attrs


def test_execute_tool_uses_timeout_and_does_not_follow_redirects(jgb_env):
    _require_jgb_module()
    ai_tools.execute_tool(TOOL_NAME, {}, consultation_id=1)
    assert jgb_env.http.client_kwargs, "httpx.Client が使われていません"
    for kwargs in jgb_env.http.client_kwargs:
        timeout = kwargs.get("timeout")
        assert timeout is not None, (
            f"取得にタイムアウトが設定されていません: {kwargs}")
        seconds = getattr(timeout, "connect", timeout)
        assert 0 < float(seconds) <= 30, kwargs
        assert kwargs.get("follow_redirects", False) is False, kwargs


@pytest.mark.parametrize("arguments", [None, "{}", {}])
def test_execute_tool_accepts_no_arguments(jgb_env, arguments):
    _require_jgb_module()
    out = ai_tools.execute_tool(
        TOOL_NAME, arguments, consultation_id=None)
    assert "2.681" in out, out
    rows = _jgb_events(jgb_env.events)
    assert rows[-1]["attributes"].get("consultation_id") is None


@pytest.mark.parametrize("current_csv", [EMPTY_CURRENT_CSV,
                                         MISSING_CURRENT_CSV])
def test_execute_tool_falls_back_to_all_csv_at_month_start(
        jgb_env, current_csv):
    # 月初など当月分に有効行が無ければ、全期間CSVの最新値を返し、
    # 出典URLと基準日でそれが分かるようにする。
    _require_jgb_module()
    jgb_env.http.responses[CURRENT_URL] = _FakeResponse(
        content=current_csv)
    out = ai_tools.execute_tool(TOOL_NAME, {}, consultation_id=7)
    assert "2.71" in out and "%" in out, out
    assert "2026-11-30" in out, out
    assert "財務省" in out and ALL_URL in out, out
    assert jgb_env.http.requested_urls == [CURRENT_URL, ALL_URL]
    attrs = _jgb_events(jgb_env.events)[-1]["attributes"]
    assert attrs.get("success") in (True, "true"), attrs
    assert str(attrs.get("reference_date")) == "2026-11-30", attrs
    assert attrs.get("source_url") == ALL_URL, attrs
    assert attrs.get("fallback") in (True, "true"), attrs


def test_execute_tool_errors_when_both_csvs_have_no_valid_row(jgb_env):
    _require_jgb_module()
    jgb_env.http.responses[CURRENT_URL] = _FakeResponse(
        content=EMPTY_CURRENT_CSV)
    jgb_env.http.responses[ALL_URL] = _FakeResponse(
        content=EMPTY_CURRENT_CSV)
    out = ai_tools.execute_tool(TOOL_NAME, {}, consultation_id=8)
    _assert_failure_output(out)
    assert jgb_env.http.requested_urls == [CURRENT_URL, ALL_URL]
    _assert_failure_log(jgb_env.events, 8)


def test_execute_tool_http_error_does_not_fall_back(jgb_env):
    # 取得自体の失敗では古い全期間CSVへ落とさず、理由を返す。
    _require_jgb_module()
    jgb_env.http.responses[CURRENT_URL] = _FakeResponse(status_code=503)
    out = ai_tools.execute_tool(TOOL_NAME, {}, consultation_id=9)
    _assert_failure_output(out, reason_marker="503")
    assert jgb_env.http.requested_urls == [CURRENT_URL]
    attrs = _assert_failure_log(jgb_env.events, 9)
    assert "503" in str(attrs.get("reason")), attrs


def test_execute_tool_connection_error_returns_reason(jgb_env):
    _require_jgb_module()
    request = httpx.Request("GET", CURRENT_URL)
    jgb_env.http.responses[CURRENT_URL] = httpx.ConnectError(
        "接続できませんでしたマーカー", request=request)
    out = ai_tools.execute_tool(TOOL_NAME, {}, consultation_id=10)
    _assert_failure_output(out, reason_marker="接続できませんでしたマーカー")
    assert jgb_env.http.requested_urls == [CURRENT_URL]
    _assert_failure_log(jgb_env.events, 10)


def test_execute_tool_malformed_csv_does_not_fall_back(jgb_env):
    _require_jgb_module()
    jgb_env.http.responses[CURRENT_URL] = _FakeResponse(
        content=_csv_bytes([["R8.12.10", "1.0"]],
                           header=["基準日", "1年"]))
    out = ai_tools.execute_tool(TOOL_NAME, {}, consultation_id=11)
    _assert_failure_output(out)
    assert jgb_env.http.requested_urls == [CURRENT_URL]
    _assert_failure_log(jgb_env.events, 11)


def test_execute_tool_does_not_follow_redirect_to_other_host(jgb_env):
    # 宛先は固定URLのみ。リダイレクト先へは取りに行かず失敗とする。
    _require_jgb_module()
    jgb_env.http.responses[CURRENT_URL] = _FakeResponse(
        status_code=302,
        headers={"Location": "https://evil.example.test/jgbcm.csv"})
    out = ai_tools.execute_tool(TOOL_NAME, {}, consultation_id=12)
    _assert_failure_output(out)
    assert jgb_env.http.requested_urls == [CURRENT_URL]
    _assert_failure_log(jgb_env.events, 12)


def test_execute_tool_caches_between_calls(jgb_env):
    # ファイル保存キャッシュ（Issue #638）: 期限内の2回目は
    # 取得に行かず、ファイルの値を返す。
    _require_jgb_module()
    first = ai_tools.execute_tool(TOOL_NAME, {}, consultation_id=13)
    second = ai_tools.execute_tool(TOOL_NAME, {}, consultation_id=13)
    assert "2.681" in first and "2.681" in second
    assert jgb_env.http.requested_urls == [CURRENT_URL]
    assert len(_jgb_events(jgb_env.events)) == 2
