"""Issue #401: AI相談に計算ツール calculate を追加する。

仕様（Issue #401、合意済み）:
1. ツール名は ``calculate``。入力は計算式を文字列で1つ
   （パラメータ名 ``expression``）。
2. 範囲は四則演算・括弧・べき乗・sqrt 等の数学関数のみ。評価は
   ``eval`` を使わず AST ホワイトリストで安全に評価し、許可外の
   ノード・名前・属性アクセスは拒否する。
3. ツール有効（Web参照 ON）の接続でのみ提供する。OFF 時は
   プロンプト・ツール送信とも従来とバイト単位で同一。
4. テキスト形式ツールコールのヒーリング対象に含める
   （正は ``app.core.ai_tools.TOOL_DEFINITIONS``）。
5. ログ: ``ai_tool.calculate`` に相談ID・式・成否・理由・結果を
   記録する。
6. ベース指示へのガイダンス追加はツール有効時のみ
   （計算は calculate を使う旨）。

本ファイルが固定する命名・配置の契約（実装担当への引き渡し）:
    - 純粋関数の置き場所は新規モジュール
      ``web/app/core/ai_calculator.py`` の
      ``evaluate_expression(expression)``。正常な式では結果を
      文字列で返し、許可外・不正な式（ゼロ除算を含む）では
      ``ValueError`` を送出する。
    - 許可する数学関数は少なくとも ``sqrt`` / ``abs`` / ``min`` /
      ``max`` / ``pow``。属性アクセス経由（例: ``math.sqrt``）は
      許可しない。
    - ツール有効時の system プロンプトは現行の組み立て経路
      （``ai_consultation.run_consultation`` が
      ``BASE_INSTRUCTION + TOOL_CARD_GUIDANCE`` に差し替える）を
      維持し、calculate のガイダンスはその連結側（実質
      ``TOOL_CARD_GUIDANCE`` 側）に含める。``BASE_INSTRUCTION``
      自体には calculate のガイダンスを入れない（OFF 時の
      バイト単位同一を保つため）。
    - ``ai_tool.calculate`` イベントの成功時の属性は
      ``consultation_id`` / ``expression`` / ``success=True`` /
      ``result``（結果文字列）、失敗時は ``success=False`` と
      空でない ``reason`` を含む。

いずれも純粋関数・定数・フェイク境界だけを見るため DB は不要で、
実ネットワーク・実時刻にも依存しない。ログは
test_ai_search_region_retry_389.py の流儀で
``app.core.ai_tools.emit_event`` を monkeypatch で捕捉する。

Red の確認（想定）: 現行コードには ai_calculator モジュールも
TOOL_DEFINITIONS の calculate 定義も calculate のガイダンスも
無いため、各テストはモジュール不存在・定義不存在・ガイダンス
不在で失敗する想定。セットアップ由来のエラーでは失敗しないこと。
"""

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

import app.core.ai_tools as ai_tools
from app.core import ai_consultation as ac
from app.core.ai_tool_call_text import parse_text_tool_calls

SKILL = "# 分析手順\nスキル本文のマーカーです。"
CONTEXT = "## 銘柄の事実\n文脈のマーカーです。"
REQUEST = "配当利回りを計算してください"

ALLOWED_FUNCTIONS = {"sqrt", "abs", "min", "max", "pow"}


def _require_calculator():
    """ai_calculator モジュールと純粋関数の存在を明示的に失敗させる。"""
    try:
        import app.core.ai_calculator as calculator
    except Exception as e:
        raise AssertionError(
            "app.core.ai_calculator モジュールがありません"
            f"（純粋関数の置き場所の契約）: {e}")
    assert hasattr(calculator, "evaluate_expression"), (
        "app.core.ai_calculator に evaluate_expression がありません")
    return calculator.evaluate_expression


@pytest.fixture()
def captured_events(monkeypatch):
    """ai_tools.emit_event を捕捉し、イベント dict のリストを返す。"""
    events = []

    def fake_emit_event(event, severity="INFO", **attributes):
        events.append({"event": event, "severity": severity,
                       "attributes": dict(attributes)})

    monkeypatch.setattr(ai_tools, "emit_event", fake_emit_event)
    return events


def _calculate_events(events):
    return [e for e in events if e["event"] == "ai_tool.calculate"]


def _text_call(name, params):
    """(関数名, {パラメータ名: 値}) からテキスト形式を組み立てる。"""
    parts = ["<tool_call>", f"<function={name}>"]
    for key, value in params.items():
        parts.append(f"<parameter={key}>")
        parts.append(str(value))
        parts.append("</parameter>")
    parts.append("</function>")
    parts.append("</tool_call>")
    return "\n".join(parts)


# ------------------------------------------------- evaluate_expression 正常系

@pytest.mark.parametrize("expression,expected", [
    ("1+2*3", "7"),          # 演算子の優先順位
    ("(1+2)*3", "9"),        # 括弧
    ("2**10", "1024"),       # べき乗
    ("sqrt(16)", "4"),       # 数学関数
    ("10/4", "2.5"),         # 除算（小数結果）
    ("-5+3", "-2"),          # 単項マイナス
    ("-(2+3)", "-5"),        # 括弧への単項マイナス
    ("7-10", "-3"),          # 負の結果
    ("100", "100"),          # 数値単体
    (" 1 + 2 ", "3"),        # 前後の空白は許容
])
def test_evaluate_expression_exact_results(expression, expected):
    evaluate = _require_calculator()
    result = evaluate(expression)
    assert isinstance(result, str), (
        f"結果は文字列で返してください: {result!r}")
    assert result == expected


@pytest.mark.parametrize("expression,expected", [
    ("abs(-3)", 3),
    ("min(2, 3)", 2),
    ("max(2, 3)", 3),
    ("pow(2, 3)", 8),
    ("sqrt(2)", 2 ** 0.5),
])
def test_evaluate_expression_math_functions(expression, expected):
    evaluate = _require_calculator()
    result = evaluate(expression)
    assert isinstance(result, str)
    assert float(result) == pytest.approx(expected)


@pytest.mark.parametrize("expression,expected", [
    ("1.5*2", 3.0),
    ("0.1+0.2", 0.3),
    ("2.5*4", 10.0),
    ("1/3", 1 / 3),
])
def test_evaluate_expression_decimal_arithmetic(expression, expected):
    evaluate = _require_calculator()
    result = evaluate(expression)
    assert isinstance(result, str)
    assert float(result) == pytest.approx(expected)


# ------------------------------------------------- evaluate_expression 拒否系

@pytest.mark.parametrize("expression", [
    "x+1",                       # 未定義の名前
    "foo(1)",                    # 許可外の関数呼び出し
    "__import__('os')",          # 組み込み経由の持ち込み
    "__import__('os').system('ls')",  # 属性アクセス＋呼び出し
    "math.sqrt(16)",             # 属性アクセス（関数自体は許可でも不可）
    "'abc'",                     # 文字列リテラル
    "[1, 2][0]",                 # 添字アクセス
    "(1, 2)",                    # タプル
    "lambda: 1",                 # ラムダ
    "1 if True else 2",          # 条件式
    "",                          # 空文字
    "   ",                       # 空白のみ
    "1/0",                       # ゼロ除算
    "1%0",                       # ゼロでの剰余
    "2 +",                       # 構文エラー
    "hello",                     # 式でない入力（名前のみ）
    "import os",                 # 文は式でない
])
def test_evaluate_expression_rejects_disallowed_or_invalid(expression):
    evaluate = _require_calculator()
    with pytest.raises(ValueError):
        evaluate(expression)


# ------------------------------------------------------- TOOL_DEFINITIONS

def _calculate_definition():
    definitions = [d for d in ai_tools.TOOL_DEFINITIONS
                   if (d.get("function") or {}).get("name") == "calculate"]
    assert definitions, (
        "TOOL_DEFINITIONS に calculate の定義がありません: "
        f"{[ (d.get('function') or {}).get('name') for d in ai_tools.TOOL_DEFINITIONS ]}")
    assert len(definitions) == 1, "calculate の定義は1つだけにしてください"
    return definitions[0]


def test_tool_definitions_include_calculate():
    definition = _calculate_definition()
    assert definition.get("type") == "function"
    func = definition["function"]
    assert func.get("description"), "calculate に説明文が必要です"
    params = func.get("parameters") or {}
    assert params.get("type") == "object"
    properties = params.get("properties") or {}
    assert "expression" in properties, (
        f"calculate のパラメータに expression がありません: {properties}")
    assert properties["expression"].get("type") == "string"
    assert params.get("required") == ["expression"]


def test_tool_definitions_keep_existing_tools():
    names = {(d.get("function") or {}).get("name")
             for d in ai_tools.TOOL_DEFINITIONS}
    assert {"web_search", "web_fetch", "read_result"} <= names


# ------------------------------------------------------------ execute_tool

def test_execute_tool_calculate_returns_result_and_logs_success(
        captured_events):
    _require_calculator()
    out = ai_tools.execute_tool(
        "calculate", {"expression": "1+2"}, consultation_id=42)
    assert out == "3"
    events = _calculate_events(captured_events)
    assert events, "ai_tool.calculate イベントが記録されていません"
    attrs = events[-1]["attributes"]
    assert attrs.get("consultation_id") == 42, attrs
    assert attrs.get("expression") == "1+2", attrs
    assert attrs.get("success") in (True, "true"), attrs
    assert "result" in attrs, (
        f"成功時のログに結果（result）が記録されていません: {attrs}")
    assert str(attrs.get("result")) == "3", attrs


def test_execute_tool_calculate_accepts_json_string_arguments(
        captured_events):
    _require_calculator()
    out = ai_tools.execute_tool(
        "calculate", '{"expression": "2*3"}', consultation_id=7)
    assert out == "6"


@pytest.mark.parametrize("expression", ["1/0", "x+1", "__import__('os')"])
def test_execute_tool_calculate_failure_returns_error_and_logs_reason(
        captured_events, expression):
    _require_calculator()
    out = ai_tools.execute_tool(
        "calculate", {"expression": expression}, consultation_id=99)
    assert isinstance(out, str)
    assert "エラー" in out, out
    events = _calculate_events(captured_events)
    assert events, "失敗時も ai_tool.calculate イベントが必要です"
    attrs = events[-1]["attributes"]
    assert attrs.get("consultation_id") == 99, attrs
    assert attrs.get("expression") == expression, attrs
    assert attrs.get("success") in (False, "false"), attrs
    assert str(attrs.get("reason") or "").strip(), (
        f"失敗時のログに理由（reason）が必要です: {attrs}")


def test_execute_tool_calculate_missing_expression_is_error(
        captured_events):
    _require_calculator()
    out = ai_tools.execute_tool("calculate", {}, consultation_id=5)
    assert isinstance(out, str)
    assert "エラー" in out, out
    events = _calculate_events(captured_events)
    assert events, "パラメータ不足時も ai_tool.calculate イベントが必要です"
    assert events[-1]["attributes"].get("success") in (False, "false")


# --------------------------------------------------------------- ヒーリング

def test_healing_parses_calculate_text_call():
    content = _text_call("calculate", {"expression": "1+2*3"})
    result = parse_text_tool_calls(content)
    assert result == [
        {"name": "calculate", "arguments": {"expression": "1+2*3"}}]


def test_healing_parses_mixed_calls_in_order():
    content = (
        _text_call("web_search", {"query": "決算"})
        + "\n"
        + _text_call("calculate", {"expression": "10/4"}))
    result = parse_text_tool_calls(content)
    assert result == [
        {"name": "web_search", "arguments": {"query": "決算"}},
        {"name": "calculate", "arguments": {"expression": "10/4"}},
    ]


@pytest.mark.parametrize("content", [
    "<tool_call>\n<function=calculate>\n</function>\n</tool_call>",
    _text_call("calculate", {"expression": "   "}),
    _text_call("calculate", {"expression": ""}),
])
def test_healing_rejects_calculate_without_expression(content):
    with pytest.raises(ValueError):
        parse_text_tool_calls(content)


# --------------------------------------------------------------- ガイダンス

# 「計算は calculate を使う」旨の候補フレーズ（いずれか1つがあればよい）
GUIDANCE_PHRASES = (
    "calculate を使",
    "calculateツールを使",
    "calculate ツールを使",
    "calculate を使用",
    "calculate で計算",
    "計算は calculate",
    "計算には calculate",
    "計算に calculate",
)


def test_tools_disabled_prompt_is_byte_identical_to_base_instruction():
    # OFF 時は従来とバイト単位で同一: build_messages の system は
    # BASE_INSTRUCTION そのもので、calculate のガイダンスは
    # ベース指示自体にも user 側にも混ざらない。
    messages = ac.build_messages(SKILL, CONTEXT, REQUEST)
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == ac.BASE_INSTRUCTION
    assert "calculate" not in ac.BASE_INSTRUCTION
    assert "calculate" not in messages[1]["content"]


def test_tools_enabled_system_contains_calculate_guidance():
    # 有効時の組み立て経路（run_consultation）:
    # system = BASE_INSTRUCTION + TOOL_CARD_GUIDANCE。
    # その連結に calculate のガイダンスが含まれること。
    system = ac.BASE_INSTRUCTION + ac.TOOL_CARD_GUIDANCE
    assert "calculate" in system, (
        "ツール有効時の system プロンプトに calculate への言及が"
        f"ありません: {system!r}")
    assert "計算" in system
    assert any(p in system for p in GUIDANCE_PHRASES), (
        "「計算は calculate を使う」旨のガイダンスがありません"
        f"（候補 {GUIDANCE_PHRASES} のいずれも含まれません）: {system!r}")
    # ガイダンスはベース指示より後（ガイダンス側）にあること。
    assert system.index("calculate") >= len(ac.BASE_INSTRUCTION)


def test_calculate_guidance_is_in_guidance_not_base():
    assert "calculate" in ac.TOOL_CARD_GUIDANCE
    assert "calculate" not in ac.BASE_INSTRUCTION


# ------------------------------------------------- プロパティベースドテスト

@pytest.mark.property
@given(
    a=st.integers(min_value=-(10 ** 6), max_value=10 ** 6),
    b=st.integers(min_value=-(10 ** 6), max_value=10 ** 6),
    op=st.sampled_from(["+", "-", "*"]),
)
def test_property_generated_binary_operations_match_python(a, b, op):
    evaluate = _require_calculator()
    expected = {"+" : a + b, "-": a - b, "*": a * b}[op]
    assert float(evaluate(f"{a} {op} {b}")) == expected


@pytest.mark.property
@given(
    a=st.integers(min_value=-1000, max_value=1000),
    b=st.integers(min_value=-1000, max_value=1000),
    c=st.integers(min_value=-100, max_value=100),
)
def test_property_generated_parenthesized_expressions_match_python(a, b, c):
    evaluate = _require_calculator()
    assert float(evaluate(f"({a} + {b}) * {c}")) == (a + b) * c
    assert float(evaluate(f"{a} * ({b} + {c})")) == a * (b + c)


@pytest.mark.property
@given(
    base=st.integers(min_value=-12, max_value=12),
    exp=st.integers(min_value=0, max_value=6),
    divisor=st.integers(min_value=1, max_value=1000),
)
def test_property_generated_power_and_division_match_python(
        base, exp, divisor):
    evaluate = _require_calculator()
    assert float(evaluate(f"{base} ** {exp}")) == float(base ** exp)
    assert float(evaluate(f"{base} / {divisor}")) == (
        pytest.approx(base / divisor))


@pytest.mark.property
@given(
    name=st.text(
        alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=8),
)
def test_property_generated_disallowed_names_are_rejected(name):
    evaluate = _require_calculator()
    assume(name not in ALLOWED_FUNCTIONS)
    with pytest.raises(ValueError):
        evaluate(f"{name} + 1")
    with pytest.raises(ValueError):
        evaluate(f"{name}(1)")


# --------------------------------- 桁数上限と演算子範囲（レビュー要対応の回帰防止）

@pytest.mark.parametrize("expression", [
    "5%3",                        # 剰余は仕様範囲外
    "5//2",                       # 切り捨て除算は仕様範囲外
    "10%3",
    "-7//2",
])
def test_evaluate_expression_rejects_modulo_and_floor_division(expression):
    evaluate = _require_calculator()
    with pytest.raises(ValueError):
        evaluate(expression)


def test_evaluate_expression_large_result_within_limit_is_returned():
    # 上限の内側の大きな結果は、文字列化できて結果が返ること。
    evaluate = _require_calculator()
    assert evaluate("10**3999") == "1" + "0" * 3999


@pytest.mark.parametrize("expression", [
    "10**5000",                   # 自前上限超。内部上限（4300桁）にも当たる
    "10**4300",
    "9**9999",
])
def test_evaluate_expression_oversized_result_uses_own_reason(expression):
    # 上限超過はモジュール自身の理由で拒否し、Python 内部の
    # メッセージ（int_max_str_digits 等）を外に出さないこと。
    evaluate = _require_calculator()
    with pytest.raises(ValueError) as excinfo:
        evaluate(expression)
    message = str(excinfo.value)
    assert "Exceeds the limit" not in message
    assert "int_max_str_digits" not in message
    assert "digits" not in message


def test_execute_tool_calculate_oversized_result_has_no_internal_message(
        captured_events):
    _require_calculator()
    out = ai_tools.execute_tool(
        "calculate", {"expression": "10**5000"}, consultation_id=11)
    assert "エラー" in out, out
    assert "Exceeds the limit" not in out
    assert "int_max_str_digits" not in out
    events = _calculate_events(captured_events)
    assert events, "失敗時も ai_tool.calculate イベントが必要です"
    reason = str(events[-1]["attributes"].get("reason") or "")
    assert reason.strip(), "失敗時のログに理由（reason）が必要です"
    assert "Exceeds the limit" not in reason
    assert "int_max_str_digits" not in reason
