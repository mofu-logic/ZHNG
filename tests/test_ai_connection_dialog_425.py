"""Issue #425: AIモデル接続の編集ダイアログの構成を見直す。

仕様（Issue #425 確定仕様コメント、2026-12-11 ろじさん決定）:
1. 節分け：「接続」（接続名／エンドポイントURL／APIキー／
   モデル一覧を取得／使用モデル）、「実行」（タイムアウト／
   Webの情報を参照する／往復上限）、「指示」（プロンプト）、
   「上級者向け設定」（生成パラメータ4項目、折りたたみで
   既定は畳む）。
2. 「使用モデル」は「モデル一覧を取得」ボタンの直下。
3. ダイアログの横幅を広げる（現行の共通 .dlg は最大420px）。
4. 利用者向け呼称「ベース指示」→「プロンプト」（内部名
   base_instruction はそのまま）。既定プロンプト文に改行を入れる。
   未設定時の既定として表示・編集できる扱いは維持。
   旧既定文（改行なし）で保存された接続が「編集済み」と
   誤判定されない配慮が要る（空欄・既定文のまま保存は null）。
5. 生成パラメータの項目ごとの説明文は削除し、折りたたみ内に
   1行程度の解説を置く。
6. 「Webの情報を参照する」ラベルの折り返しを直す（文言は現行）。
7. 折りたたみ部品を DESIGN.md に型定義し、部品見本ページにも追加。

本テストで固定する契約（仕様に無い細部は実装判断に残す）:
- 節見出しは、見出し要素の種類（h3／legend／summary 等）を問わず、
  見出し文そのもの（「接続」等だけのテキスト）で確認する。
  項目の並びはダイアログ内の出現順で確認する。
- 折りたたみは <details>＋<summary>（相談ページの既存パターン）とし、
  open 属性が無い（既定で畳む）ことを確認する。
- 横幅は、このダイアログだけに効く指定（インライン style か
  専用クラス）で現行420pxより広いことを確認する。共通 .dlg の
  変更で全ダイアログを広げる形は対象外とする。
- 「Webの情報を参照する」の折り返し対策は、ラベル文言が1行に
  保たれる指定（nowrap 系クラス／white-space: nowrap）が
  ラベル側にあることで確認する。実際の描画はマージ前の
  スクリーンショット確認で担保する。
- 既定プロンプト文は、改行の追加だけとし文言は変えない
  （改行を取り除くと旧既定文と一致する）。
- 旧既定文は未設定と同等に扱う：保存（作成・更新）で null になり、
  実行時は新既定文が使われ、取得・設定画面の表示でも
  「編集済み」として出てこない。
- 生成パラメータの項目ごとの説明文は、現行のヒント文言が
  ダイアログから消えていることで確認する（ラベルの
  「temperature（ランダムさ）」等の形自体は固定しない）。

Red の確認（想定）: 現行は節分けが無く、使用モデルが末尾にあり、
呼称は「ベース指示」、既定文に改行が無く、旧既定文はそのまま
保存・表示され、項目ごとの説明文が残り、折りたたみ部品は
DESIGN.md・見本ページに無いため、新規観点のテストは失敗する。
空欄・空白のみ・編集済み文の扱いの回帰防止テストは
実装前から合格する想定。
"""

import re
from pathlib import Path

import pytest

from app.core.ai_prompt import (
    BASE_INSTRUCTION,
    effective_base_instruction,
    normalize_base_instruction,
)
from conftest import seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
CONN_URL = "/api/v1/ai-connections"
ENDPOINT = "https://ai.example.test/v1"
MODEL = "fake-model-1"

# Issue #425 以前の既定文（改行なし）。この文で保存された接続が
# 既存データにあり得る。
OLD_DEFAULT = (
    "あなたは株式の分析を支援するアシスタントです。"
    "回答はMarkdownで記述すること。"
    "渡されたスキル（分析の方法）と文脈（銘柄の事実）に基づいて回答し、"
    "文脈に無い事実を創作しないこと。"
    "必要な情報が不足し、取得を試みても得られない場合は、その旨と"
    "不足している情報を明示すること。"
    "その上で、手元の情報で言える範囲の暫定判断か、判断不能かを"
    "述べて回答を終えること。"
    "中途半端な推測で断定しないこと。"
)

CUSTOM = "カスタム指示マーカー425：結論を最初に一文で述べること。"


# ---------------------------------------------------------------- helpers

def _dialog(client, db):
    """設定画面のAIタブからモデル接続ダイアログ部分だけを取り出す。"""
    seed_settings(db)
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200, r.status_code
    start = r.text.index('id="ai-conn-dialog"')
    start = r.text.rfind("<dialog", 0, start)
    end = r.text.index('id="ai-skill-dialog"', start)
    return r.text[start:end]


def _assert_order(html, markers):
    """markers がこの順に現れること（各マーカーは正規表現）。"""
    pos = 0
    for marker in markers:
        m = re.search(marker, html[pos:])
        assert m, (
            f"ダイアログ内に {marker!r} が期待した位置以降に"
            f"ありません（節構成・並び順が仕様と違います）")
        pos += m.end()


def _heading(text):
    """見出し文そのものだけのテキスト（要素の種類は問わない）。"""
    return r">\s*" + re.escape(text) + r"\s*<"


def _create_connection(client, **overrides):
    payload = {
        "name": "テスト接続",
        "endpoint": ENDPOINT,
        "api_key": "test-only-key-425",
        "model": MODEL,
    }
    payload.update(overrides)
    r = client.post(CONN_URL, json=payload)
    assert r.status_code in (200, 201), r.text
    return r.json()


def _update_connection(client, conn_id, **overrides):
    payload = {
        "name": "テスト接続",
        "endpoint": ENDPOINT,
        "api_key": "",
        "model": MODEL,
    }
    payload.update(overrides)
    r = client.put(f"{CONN_URL}/{conn_id}", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------- 既定プロンプト文と改行

def test_default_prompt_has_newlines():
    assert "\n" in BASE_INSTRUCTION, (
        f"既定プロンプト文に改行がありません: {BASE_INSTRUCTION!r}")
    lines = BASE_INSTRUCTION.split("\n")
    assert all(line.strip() for line in lines), (
        f"既定プロンプト文に空行・空白だけの行があります: {lines!r}")


def test_default_prompt_wording_unchanged_except_newlines():
    assert BASE_INSTRUCTION.replace("\n", "") == OLD_DEFAULT, (
        "既定プロンプト文は改行の追加だけで文言は変えないはずです: "
        f"{BASE_INSTRUCTION!r}")


def test_normalize_treats_old_default_as_unset():
    assert normalize_base_instruction(OLD_DEFAULT) is None, (
        "旧既定文（改行なし）のまま保存したら未設定（null）に"
        "なるはずです")
    assert normalize_base_instruction(BASE_INSTRUCTION) is None, (
        "新既定文のまま保存したら未設定（null）になるはずです")


@pytest.mark.parametrize("value", [
    "  " + OLD_DEFAULT + "\n",
    "\n" + BASE_INSTRUCTION + "  ",
])
def test_normalize_treats_default_with_surrounding_space_as_unset(value):
    assert normalize_base_instruction(value) is None, (
        f"前後に空白が付いた既定文も未設定のはずです: {value!r}")


def test_effective_prompt_for_old_default_is_new_default():
    assert effective_base_instruction(OLD_DEFAULT) == BASE_INSTRUCTION, (
        "旧既定文で保存された接続では新既定文が使われるはずです")
    assert effective_base_instruction(None) == BASE_INSTRUCTION


def test_normalize_keeps_edited_prompt():
    """回帰防止：編集済みの文は既定文扱いで消えない。"""
    edited = OLD_DEFAULT + "追加の指示425。"
    assert normalize_base_instruction(edited) == edited
    assert normalize_base_instruction(CUSTOM) == CUSTOM
    multiline = "一行目425。\n二行目425。"
    assert normalize_base_instruction(multiline) == multiline


def test_normalize_empty_is_unset():
    """回帰防止：空欄・空白のみは未設定（現行どおり）。"""
    assert normalize_base_instruction(None) is None
    assert normalize_base_instruction("") is None
    assert normalize_base_instruction("  \n\t ") is None


# ------------------------------------------------- 旧既定文の保存・取得・表示

def test_create_with_old_default_saves_as_unset(client, db):
    created = _create_connection(client, base_instruction=OLD_DEFAULT)
    assert created.get("base_instruction") is None, (
        f"旧既定文で作成した接続は未設定（null）のはず: {created}")
    row = db.execute(
        "SELECT base_instruction FROM ai_connections WHERE id = %s",
        (created["id"],)).fetchone()
    assert row["base_instruction"] is None, (
        f"DBにも旧既定文が残っています: {row}")


def test_create_with_new_default_saves_as_unset(client, db):
    created = _create_connection(client, base_instruction=BASE_INSTRUCTION)
    assert created.get("base_instruction") is None, (
        f"新既定文のまま作成した接続は未設定（null）のはず: {created}")


def test_update_to_old_default_clears_to_unset(client, db):
    created = _create_connection(client, base_instruction=CUSTOM)
    updated = _update_connection(
        client, created["id"], base_instruction=OLD_DEFAULT)
    assert updated.get("base_instruction") is None, (
        f"旧既定文へ戻して保存したら未設定（null）のはず: {updated}")


def test_stored_old_default_reads_as_unset(client, db):
    """既存データ（DBに旧既定文が入った接続）の取得・表示。"""
    created = _create_connection(client, base_instruction=CUSTOM)
    db.execute(
        "UPDATE ai_connections SET base_instruction = %s WHERE id = %s",
        (OLD_DEFAULT, created["id"]))
    db.commit()
    got = client.get(f"{CONN_URL}/{created['id']}")
    assert got.status_code == 200, got.text
    assert got.json().get("base_instruction") is None, (
        "旧既定文で保存された接続は取得でも未設定として"
        f"扱われるはず（編集済みと誤判定しない）: {got.json()}")
    seed_settings(db)
    page = client.get("/settings?tab=ai")
    assert page.status_code == 200, page.status_code
    m = re.search(r'data-ai-conn-base-instruction="([^"]*)"', page.text)
    assert m, "設定画面に編集用の base_instruction がありません"
    assert OLD_DEFAULT not in m.group(1), (
        "設定画面の編集初期値に旧既定文が編集済みとして"
        f"入っています: {m.group(1)!r}")


# ------------------------------------------------- 節構成と並び順

def test_dialog_sections_and_field_order(client, db):
    dialog = _dialog(client, db)
    _assert_order(dialog, [
        _heading("接続"),
        r'name="conn_name"',
        r'name="endpoint"',
        r'name="api_key"',
        r'id="ai-models-fetch"',
        r"使用モデル",
        r'name="model"',
        _heading("実行"),
        r'name="timeout_seconds"',
        r"Webの情報を参照する",
        r'name="tools_enabled"',
        r'name="max_tool_rounds"',
        _heading("指示"),
        r"プロンプト",
        r'name="base_instruction"',
        _heading("上級者向け設定"),
        r'name="temperature"',
        r'name="top_p"',
        r'name="top_k"',
        r'name="repeat_penalty"',
    ])


def test_model_select_directly_below_fetch_button(client, db):
    """使用モデルはモデル一覧を取得ボタンの直下（間に他項目なし）。"""
    dialog = _dialog(client, db)
    fetch = dialog.index('id="ai-models-fetch"')
    model = dialog.index("使用モデル", fetch)
    between = dialog[fetch:model]
    for name in ("timeout_seconds", "tools_enabled", "base_instruction",
                 "max_tool_rounds", "temperature", "top_p", "top_k",
                 "repeat_penalty"):
        assert f'name="{name}"' not in between, (
            f"モデル一覧を取得と使用モデルの間に {name} があります")


def test_prompt_label_renamed_and_default_shown(client, db):
    dialog = _dialog(client, db)
    assert "プロンプト" in dialog, "「プロンプト」のラベルがありません"
    assert "ベース指示" not in dialog, (
        "利用者向け呼称「ベース指示」がダイアログに残っています")
    # 未設定時の既定として表示・編集できる扱いの維持：
    # テキストエリアの初期値に新既定文（改行入り）が入っている。
    m = re.search(
        r'<textarea[^>]*name="base_instruction"[^>]*>(.*?)</textarea>',
        dialog, re.S)
    assert m, "プロンプトのテキストエリアがありません"
    assert m.group(1).strip() == BASE_INSTRUCTION.strip(), (
        "テキストエリアの初期値が新既定文（改行入り）では"
        f"ありません: {m.group(1)!r}")


# ------------------------------------------------- 上級者向け設定の折りたたみ

def _advanced_details(dialog):
    m = re.search(r"<details\b([^>]*)>(.*?)</details>", dialog, re.S)
    assert m, "ダイアログに折りたたみ（<details>）がありません"
    return m


def test_advanced_settings_folded_by_default(client, db):
    dialog = _dialog(client, db)
    m = _advanced_details(dialog)
    assert not re.search(r"\bopen\b", m.group(1)), (
        f"上級者向け設定は既定で畳むはずです: <details{m.group(1)}>")
    body = m.group(2)
    assert re.search(r"<summary[^>]*>\s*上級者向け設定\s*</summary>", body), (
        "折りたたみの見出し（summary）が「上級者向け設定」では"
        f"ありません: {body[:200]!r}")
    for name in ("temperature", "top_p", "top_k", "repeat_penalty"):
        assert f'name="{name}"' in body, (
            f"生成パラメータ {name} が折りたたみ内にありません")
    # 折りたたみは「指示」節の後ろに置く。
    assert dialog.index('name="base_instruction"') < m.start(), (
        "上級者向け設定の折りたたみがプロンプトより前にあります")


def test_sampling_param_per_item_hints_removed(client, db):
    dialog = _dialog(client, db)
    for phrase in (
        "低いほど回答のブレが小さくなります",
        "0はローカルLLMで無効化",
        "1が中立です",
    ):
        assert phrase not in dialog, (
            f"生成パラメータの項目ごとの説明文が残っています: {phrase}")
    # 折りたたみ内に1行程度の解説がある（空欄の扱い等）。
    body = _advanced_details(dialog).group(2)
    text = re.sub(r"<[^>]+>", " ", body)
    assert "空欄" in text, (
        "折りたたみ内に解説（空欄の扱い等）がありません: "
        f"{text.strip()[:200]!r}")


# ------------------------------------------------- 横幅とラベル折り返し

def test_dialog_is_wider_than_default(client, db):
    dialog = _dialog(client, db)
    m = re.search(r'<dialog class="dlg([^"]*)"[^>]*>', dialog)
    assert m, "ダイアログ本体（.dlg）がありません"
    tag = m.group(0)
    widths = [int(n) for n in re.findall(
        r"(?:max-)?width\s*:\s*(?:min\()?\s*(\d+)px", tag)]
    if not widths:
        # 専用クラスで広げる形：そのクラスのCSS定義を見る。
        css = (REPO_ROOT / "web" / "app" / "static" / "app.css").read_text(
            encoding="utf-8")
        for cls in m.group(1).split():
            for rule in re.findall(
                    r"\." + re.escape(cls) + r"\b[^{]*\{([^}]*)\}", css):
                widths += [int(n) for n in re.findall(
                    r"(?:max-)?width\s*:\s*(?:min\()?\s*(\d+)px", rule)]
    assert widths and max(widths) > 420, (
        "モデル接続ダイアログの横幅が現行（最大420px）より"
        f"広くなっていません: {tag}")


def test_web_reference_label_kept_on_one_line(client, db):
    dialog = _dialog(client, db)
    m = re.search(
        r"<label\b[^>]*>(?:(?!</label>).)*?Webの情報を参照する"
        r"(?:(?!</label>).)*?</label>", dialog, re.S)
    assert m, "「Webの情報を参照する」のラベルがありません"
    label = m.group(0)
    assert 'name="tools_enabled"' in label, label
    assert ("nowrap" in label
            or re.search(r"white-space\s*:\s*nowrap", label)), (
        "「Webの情報を参照する」ラベルを1行に保つ指定"
        f"（nowrap）がありません: {label}")


# ------------------------------------------------- DESIGN.md と部品見本

def _design_section(number):
    text = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")
    m = re.search(
        r"^## " + str(number) + r"\..*?(?=^## |\Z)", text, re.S | re.M)
    assert m, f"DESIGN.md 第{number}節がありません"
    return m.group(0)


def test_design_catalog_defines_collapsible():
    section = _design_section(6)
    assert "折りたたみ" in section, (
        "DESIGN.md 第6節「部品目録」に折りたたみ部品の型定義が"
        "ありません")
    assert "details" in section and "summary" in section, (
        "折りたたみの型定義に <details>＋<summary> の形が"
        "書かれていません")
    assert any(p in section for p in ("既定は閉じ", "既定で畳", "既定は畳")), (
        "折りたたみの型定義に既定状態（畳む）が書かれていません")


def test_design_terms_use_prompt():
    section = _design_section(12)
    assert "「プロンプト」" in section, (
        "DESIGN.md 第12節「用語」に「プロンプト」の定義がありません")


def test_component_catalog_has_collapsible_sample(client, db):
    r = client.get("/component-catalog")
    assert r.status_code == 200, r.status_code
    assert "折りたたみ" in r.text, (
        "部品見本ページに折りたたみの節がありません")
    m = re.search(r"<details\b([^>]*)>(.*?)</details>", r.text, re.S)
    assert m, "部品見本ページに折りたたみ（<details>）の実物がありません"
    assert not re.search(r"\bopen\b", m.group(1)), (
        "見本の折りたたみは既定で畳んだ状態のはずです")
    assert "<summary" in m.group(2), (
        "見本の折りたたみに <summary> がありません")


# --------------------------------------- 折りたたみ内の検証エラーの見せ方

def test_validation_error_inside_collapsible_opens_it(client, db):
    """畳んだ上級者向け設定内の範囲外の値は、保存時に見える形で止まる。

    ブラウザの検証メッセージは畳んだ <details> 内の項目には
    表示されず、保存が無言で止まってしまう（レビュー往復1回目の
    所見、実機Chromiumで再現済み）。検証エラー（invalid）の時点で
    その項目を含む折りたたみを開けば、メッセージが表示され、
    利用者は理由を見て対処できる。invalid はバブリングしないため、
    フォーム側で受けるならキャプチャ段階で受ける必要がある。
    JSの振る舞い自体はブラウザ無しでは実行できないため、
    テンプレートの契約として固定する。
    """
    seed_settings(db)
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200, r.status_code
    m = re.search(
        r"addEventListener\(\s*['\"]invalid['\"]\s*,(.*?)"
        r"\}\s*,\s*true\s*\)",
        r.text, re.S)
    assert m, (
        "検証エラー（invalid）をキャプチャ段階で受ける処理が"
        "ありません（畳んだ折りたたみ内の検証メッセージが見えず、"
        "保存が無言で止まります）")
    handler = m.group(1)
    assert re.search(r"closest\(\s*['\"]details['\"]\s*\)", handler), (
        "検証エラー時に、エラー項目を含む折りたたみ（details）を"
        f"特定していません: {handler!r}")
    assert re.search(r"\.open\s*=\s*true", handler), (
        "検証エラー時に折りたたみを開く（open = true）処理が"
        f"ありません: {handler!r}")
