"""AI相談の計算ツール（calculate）用の安全な数式評価器（Issue #401）。

eval は使わず、AST のホワイトリストで許可したノード・演算子・
関数だけを評価する。許可外のノード・名前・属性アクセスはすべて
拒否する。evaluate_expression は正常な式では結果を文字列で返し、
許可外・不正な式（ゼロ除算を含む）では ValueError を送出する。
"""
import ast
import math

MAX_EXPRESSION_LENGTH = 500
MAX_NODES = 100
MAX_RESULT_BITS = 33219  # 10進で約10,000桁に相当する上限
MAX_POW_DIGITS = 10000

_BINARY_OPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod,
               ast.FloorDiv, ast.Pow)
_UNARY_OPS = (ast.UAdd, ast.USub)
_FUNCTIONS = {"sqrt", "abs", "min", "max", "pow"}


def _format_result(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return repr(value) if isinstance(value, float) else str(value)


def _check_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("数値でない値は許可されていません")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("計算結果が有限ではありません")
    if isinstance(value, int) and value.bit_length() > MAX_RESULT_BITS:
        raise ValueError("計算結果が大きすぎます")
    return value


def _safe_pow(base, exponent):
    if (isinstance(base, int) and isinstance(exponent, int)
            and exponent >= 0 and abs(base) > 1
            and exponent * math.log10(abs(base)) > MAX_POW_DIGITS):
        raise ValueError("べき乗の結果が大きすぎます")
    try:
        result = base ** exponent
    except (OverflowError, ZeroDivisionError) as e:
        raise ValueError(f"べき乗を計算できません: {e}") from e
    if isinstance(result, complex):
        raise ValueError("複素数の結果は許可されていません")
    return _check_number(result)


def _apply_binary(op, left, right):
    if isinstance(op, ast.Pow):
        return _safe_pow(left, right)
    if isinstance(op, ast.Add):
        result = left + right
    elif isinstance(op, ast.Sub):
        result = left - right
    elif isinstance(op, ast.Mult):
        result = left * right
    elif isinstance(op, ast.Div):
        result = left / right
    elif isinstance(op, ast.Mod):
        result = left % right
    elif isinstance(op, ast.FloorDiv):
        result = left // right
    else:
        raise ValueError("許可されていない演算子です")
    return _check_number(result)


def _apply_function(name, args):
    if name in ("sqrt", "abs"):
        if len(args) != 1:
            raise ValueError(f"{name} の引数は1つです")
        result = math.sqrt(args[0]) if name == "sqrt" else abs(args[0])
    elif name in ("min", "max"):
        if not args:
            raise ValueError(f"{name} の引数がありません")
        result = min(args) if name == "min" else max(args)
    elif name == "pow":
        if len(args) != 2:
            raise ValueError("pow の引数は2つです")
        return _safe_pow(args[0], args[1])
    else:
        raise ValueError(f"許可されていない関数です: {name}")
    return _check_number(result)


def _eval_node(node):
    if isinstance(node, ast.Constant):
        return _check_number(node.value)
    if isinstance(node, ast.BinOp):
        if not isinstance(node.op, _BINARY_OPS):
            raise ValueError("許可されていない演算子です")
        return _apply_binary(node.op, _eval_node(node.left),
                             _eval_node(node.right))
    if isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, _UNARY_OPS):
            raise ValueError("許可されていない単項演算子です")
        operand = _eval_node(node.operand)
        return _check_number(
            +operand if isinstance(node.op, ast.UAdd) else -operand)
    if isinstance(node, ast.Call):
        return _eval_call(node)
    raise ValueError(
        f"許可されていない式の要素です: {node.__class__.__name__}")


def _eval_call(node):
    if not isinstance(node.func, ast.Name):
        raise ValueError("許可されていない関数呼び出しです")
    if node.func.id not in _FUNCTIONS:
        raise ValueError(f"許可されていない関数です: {node.func.id}")
    if node.keywords:
        raise ValueError("キーワード引数は許可されていません")
    return _apply_function(node.func.id,
                           [_eval_node(arg) for arg in node.args])


def evaluate_expression(expression):
    """数式を安全に評価し、結果を文字列で返す。不正な式は ValueError。"""
    if not isinstance(expression, str) or not expression.strip():
        raise ValueError("計算式が空です")
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise ValueError("計算式が長すぎます")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as e:
        raise ValueError(f"計算式の構文が不正です: {e}") from e
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise ValueError("計算式が複雑すぎます")
    try:
        value = _eval_node(tree.body)
    except ValueError:
        raise
    except (ArithmeticError, OverflowError) as e:
        raise ValueError(f"計算できません: {e}") from e
    return _format_result(_check_number(value))
