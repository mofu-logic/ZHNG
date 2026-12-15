"""Issue #472 続き: 入力構成の組み替え。

各フェーズの user 入力は「前提＋今やる作業＋作業に必要な情報」の
順で、system は共通の基本姿勢だけとする。
"""
from app.core.ai_prompt import build_phase_messages

PLAN_PREMISE = (
    "目的は、スキルから分析の目的を抽出して、後の収集・計算・"
    "執筆が迷わず進められる計画を作ることです。分析は、計画・"
    "収集・計算・執筆の段階に分けて進め、今は計画の段階です。"
)


def _msgs(phase, **kw):
    return build_phase_messages(
        phase, "スキルマーカー", "文脈マーカー", "要望マーカー", **kw)


def _assert_structure(user):
    premise = user.index("### 前提")
    task = user.index("### 今やる作業")
    info = user.index("### 作業に必要な情報")
    assert premise < task < info
    assert info < user.index("スキルマーカー")


def test_planning_structure_and_premise():
    msgs = _msgs("planning")
    system, user = msgs[0]["content"], msgs[1]["content"]
    # system は共通の基本姿勢だけ（フェーズ役割・ツール案内なし）
    assert "計画だけを列挙" not in system
    assert "web_fetch" not in system and "calculate" not in system
    _assert_structure(user)
    assert PLAN_PREMISE in user
    # 計画の冒頭に抽出した目的を1行で示す
    assert "まずスキルの目的を1行で示し" in user
    # 追加の要望は必要な情報に置き、橋渡し文は付けない
    assert "#### 追加の要望" in user
    assert "見解を述べてください" not in user
    assert "相談" not in user


def test_collecting_structure_and_tool_guidance_in_task():
    msgs = _msgs("collecting", plan="計画マーカー")
    system, user = msgs[0]["content"], msgs[1]["content"]
    assert "web_fetch" not in system
    _assert_structure(user)
    task = user[user.index("### 今やる作業"):user.index("### 作業に必要な情報")]
    assert "web_fetch" in task
    assert "#### 計画" in user and "計画マーカー" in user
    assert "要望マーカー" not in user


def test_calculating_structure_and_calculate_guidance_in_task():
    msgs = _msgs("calculating", plan="計画マーカー",
                 collected="収集マーカー")
    system, user = msgs[0]["content"], msgs[1]["content"]
    assert "calculate" not in system
    _assert_structure(user)
    task = user[user.index("### 今やる作業"):user.index("### 作業に必要な情報")]
    assert "calculate" in task and "web_fetch" not in task
    assert "#### 収集結果" in user
    assert "文脈マーカー" not in user
    assert "要望マーカー" not in user


def test_writing_structure_and_premise():
    msgs = _msgs("writing", plan="計画マーカー",
                 collected="収集マーカー", calculation_text="計算マーカー")
    system, user = msgs[0]["content"], msgs[1]["content"]
    assert "追加の要望" not in system
    _assert_structure(user)
    premise = user[user.index("### 前提"):user.index("### 今やる作業")]
    assert "スキルの手順で分析を執筆し" in premise
    assert "執筆した結果をもとに、追加の要望への見解を述べる" in premise
    for heading in ("#### スキル", "#### 文脈", "#### 追加の要望",
                    "#### 計画", "#### 収集結果", "#### 計算結果"):
        assert heading in user


def test_system_is_common_across_phases():
    systems = {_msgs(p, plan="計画", collected="収集",
                     calculation_text="計算")[0]["content"]
               for p in ("planning", "collecting", "calculating",
                         "writing")}
    assert len(systems) == 1
