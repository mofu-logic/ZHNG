"""AI相談のテキスト形式ツールコールの解釈（Issue #387）。

モデルが構造化 tool_calls ではなく content にテキスト形式 XML
（<tool_call>…</tool_call>）でツール呼び出しを返す場合に、それを
解釈する軽量パーサを置く。対象はこの形式だけで、汎用修復や
XML 以外の形式への対応はしない。ホワイトリストと必須パラメータの
正は app.core.ai_tool_definitions.TOOL_DEFINITIONS から引く。
"""
import re

from app.core.ai_tool_definitions import TOOL_DEFINITIONS

_BLOCK_RE = re.compile(
    r"<tool_call>\s*<function=([^>\s]+)>\s*(.*?)\s*</function>"
    r"\s*</tool_call>",
    re.DOTALL,
)
_PARAM_RE = re.compile(
    r"<parameter=([^>\s]+)>(.*?)</parameter>", re.DOTALL)


def _tool_specs():
    specs = {}
    for definition in TOOL_DEFINITIONS:
        func = definition.get("function") or {}
        params = func.get("parameters") or {}
        specs[func.get("name")] = list(params.get("required") or [])
    return specs


def _parse_params(segment):
    arguments = {}
    pos = 0
    for match in _PARAM_RE.finditer(segment):
        if segment[pos:match.start()].strip():
            raise ValueError("パラメータの構造が壊れています")
        arguments[match.group(1)] = match.group(2).strip()
        pos = match.end()
    if segment[pos:].strip():
        raise ValueError("パラメータの構造が壊れています")
    return arguments


def _validate(name, arguments, specs):
    if name not in specs:
        raise ValueError(f"許可されていないツールです: {name}")
    for required in specs[name]:
        if not str(arguments.get(required) or "").strip():
            raise ValueError(f"必須パラメータがありません: {required}")
    return {"name": name, "arguments": arguments}


def parse_text_tool_calls(content):
    """テキスト形式ツールコールを解釈する。

    tool_call ブロックのみでない content では None を返し、
    解釈可能な場合は {"name": str, "arguments": dict} のリストを
    返し、ブロックのみなのに解釈・検証できない場合は ValueError
    を送出する。
    """
    if not isinstance(content, str):
        return None
    text = content.strip()
    if not text.startswith("<tool_call>"):
        return None
    specs = _tool_specs()
    calls = []
    pos = 0
    while pos < len(text):
        if not text.startswith("<tool_call>", pos):
            return None
        match = _BLOCK_RE.match(text, pos)
        if match is None:
            raise ValueError("ツールコールの構造が壊れています")
        arguments = _parse_params(match.group(2))
        calls.append(_validate(match.group(1), arguments, specs))
        pos = match.end()
        while pos < len(text) and text[pos].isspace():
            pos += 1
    return calls
