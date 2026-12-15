"""Issue #472: 追加の要望への橋渡し文。

追加の要望は、スキルで分析した結果をもとにその内容への
見解を求めるものとして扱う。
"""


def _text(messages):
    return "\n".join(str(m.get("content") or "") for m in messages)


def test_bridge_wording():
    from app.core.ai_prompt import REQUEST_BRIDGE, build_messages
    assert "結果をもとに" in REQUEST_BRIDGE
    assert "重点的に扱" not in REQUEST_BRIDGE
    msgs = build_messages("スキル", "文脈", "要望")
    assert "結果をもとに" in _text(msgs)
