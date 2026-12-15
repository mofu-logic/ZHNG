"""Issue #472 続き: 入力構成の組み替えと計画フェーズの廃止。

各フェーズの user 入力は「前提＋今やる作業＋作業に必要な情報」の
順で、system は共通の基本姿勢だけとする。フェーズ分離は
収集→計算→執筆の3段階で、計画は作られず、どのフェーズの
入力にも計画は含まれない（Issue #472「計画フェーズを抜く」）。
収集はスキルの手順に沿って集め、計算は収集結果から必要な
計算を拾って calculate だけで行い、執筆は収集結果と計算結果を
もとにスキルの手順で分析を執筆し、執筆した結果をもとに
追加の要望への見解を述べる。
"""
from app.core.ai_prompt import build_phase_messages


def _msgs(phase, **kw):
    return build_phase_messages(
        phase, "スキルマーカー", "文脈マーカー", "要望マーカー", **kw)


def _assert_structure(user):
    premise = user.index("### 前提")
    task = user.index("### 今やる作業")
    info = user.index("### 作業に必要な情報")
    assert premise < task < info
    assert info < user.index("スキルマーカー")


def _premise(user):
    return user[user.index("### 前提"):user.index("### 今やる作業")]


def _task(user):
    return user[user.index("### 今やる作業"):user.index("### 作業に必要な情報")]


def test_collecting_structure_and_tool_guidance_in_task():
    msgs = _msgs("collecting")
    system, user = msgs[0]["content"], msgs[1]["content"]
    # system は共通の基本姿勢だけ（フェーズ役割・ツール案内なし）
    assert "web_fetch" not in system and "calculate" not in system
    _assert_structure(user)
    # 収集が最初の段階で、スキルの手順に沿って集める
    assert "今は収集の段階です" in _premise(user)
    assert "スキルの手順" in user
    assert "web_fetch" in _task(user)
    # 計画は作られず、計画項目との照合も求めない
    assert "計画" not in user
    assert "#### 文脈" in user and "文脈マーカー" in user


def test_calculating_structure_and_calculate_guidance_in_task():
    msgs = _msgs("calculating", collected="収集マーカー")
    system, user = msgs[0]["content"], msgs[1]["content"]
    assert "calculate" not in system
    _assert_structure(user)
    assert "今は計算の段階です" in _premise(user)
    task = _task(user)
    # 収集結果から必要な計算を拾い、calculate だけで行う
    assert "calculate" in task and "web_fetch" not in task
    assert "収集結果" in task
    assert "#### 収集結果" in user and "収集マーカー" in user
    assert "計画" not in user
    assert "文脈マーカー" not in user
    assert "要望マーカー" not in user


def test_writing_structure_and_premise():
    msgs = _msgs("writing", collected="収集マーカー",
                 calculation_text="計算マーカー")
    system, user = msgs[0]["content"], msgs[1]["content"]
    assert "追加の要望" not in system
    _assert_structure(user)
    premise = _premise(user)
    assert "今は執筆の段階です" in premise
    assert "スキルの手順で分析を執筆し" in premise
    assert "執筆した結果をもとに、追加の要望への見解を述べる" in premise
    for heading in ("#### スキル", "#### 文脈", "#### 追加の要望",
                    "#### 収集結果", "#### 計算結果"):
        assert heading in user
    # 計画と、計画のゴール条件との照合ゲートは無い
    assert "#### 計画" not in user
    assert "計画" not in user
    assert "ゴール" not in user


def test_system_is_common_across_phases():
    systems = {_msgs(p, collected="収集",
                     calculation_text="計算")[0]["content"]
               for p in ("collecting", "calculating", "writing")}
    assert len(systems) == 1
