"""AIモデル接続ダイアログ: 長いモデル名でセレクトがダイアログを押し広げないこと。

ろじさん報告（2026-12-09）:
設定画面のAIモデル接続ダイアログ（#ai-conn-overlay 内 .dlg、
#ai-model-select）で「モデル一覧を取得」すると、セレクトボックスが
最長のモデル名の幅まで広がり、フォーム全体を押し広げてラベルや
入力欄がダイアログの左端から切れる。

期待する振る舞い（本ファイルで定義する）:
1. 長いモデル名を含む選択肢をセレクトに投入した前後で、
   ダイアログ (.dlg) の幅・位置が変わらないこと。
2. 投入後も、フォーム内の各要素（接続名・エンドポイントURL・
   APIキー・タイムアウト・使用モデルの各 input/select とその
   ラベル）が、ダイアログの内側（左右の境界内）に収まり、
   横にはみ出したり切れたりしないこと（座標で検証）。
3. 長いモデル名は閉じた状態で省略表示されること。セレクトの幅が
   ダイアログの内幅を超えないことで担保する。

モデル一覧取得の実ネットワークには依存しない。ダイアログを開いた
後、ページ内 JavaScript で #ai-model-select に長い option を投入
して有効化する（取得成功時のハンドラと同じ操作: option を差し替え、
disabled を外し、対象を選択状態にする）。
"""

from playwright.sync_api import expect

DIALOG = "#ai-conn-overlay .dlg"
SELECT = "#ai-model-select"
LONG_MODEL = (
    "unsloth/DeepSeek-V4-Pro-Qwen3.5-9B-UNCENSORED-heretic"
)
TOLERANCE_PX = 1

# フォーム内の検証対象: (表示名, セレクタ)
FORM_CONTROLS = [
    ("接続名 input", "#ai-conn-form input[name='conn_name']"),
    ("エンドポイントURL input", "#ai-conn-form input[name='endpoint']"),
    ("APIキー input", "#ai-conn-form input[name='api_key']"),
    ("タイムアウト input", "#ai-conn-form input[name='timeout_seconds']"),
    ("使用モデル select", SELECT),
]


def _open_dialog(page, app_server):
    """設定画面からAIモデル接続ダイアログ（追加）を開く。"""
    page.goto(app_server + "/settings")
    page.click("#ai-conn-add")
    dlg = page.locator(DIALOG)
    expect(dlg).to_be_visible()
    expect(page.locator(SELECT)).to_be_visible()
    # 開くときの遷移 (transform) が終わってから測る。遷移中に測ると
    # scale 分だけ幅・位置が小さく出て、投入前後の比較がぶれる。
    page.wait_for_timeout(500)
    return dlg


def _inject_long_model(page):
    """取得成功を模して、長いモデル名の option を投入し有効化する。"""
    page.locator(SELECT).evaluate(
        """(sel, longModel) => {
          sel.innerHTML = '';
          const short = document.createElement('option');
          short.value = 'short-model';
          short.textContent = 'short-model';
          sel.appendChild(short);
          const long = document.createElement('option');
          long.value = longModel;
          long.textContent = longModel;
          sel.appendChild(long);
          sel.disabled = false;
          sel.value = longModel;
        }""",
        LONG_MODEL,
    )
    # レイアウト確定を待ってから測る
    page.wait_for_timeout(200)


def _assert_inside_dlg(dlg_box, label, box):
    assert box is not None, f"{label} の bounding_box が取得できません"
    assert box["x"] >= dlg_box["x"] - TOLERANCE_PX, (
        f"{label} がダイアログの左端より左にはみ出しています: "
        f"element x={box['x']:.0f} dlg x={dlg_box['x']:.0f}"
    )
    right = box["x"] + box["width"]
    dlg_right = dlg_box["x"] + dlg_box["width"]
    assert right <= dlg_right + TOLERANCE_PX, (
        f"{label} がダイアログの右端より右にはみ出しています: "
        f"element right={right:.0f} dlg right={dlg_right:.0f} "
        f"(element width={box['width']:.0f}, dlg width={dlg_box['width']:.0f})"
    )


def test_dialog_size_unchanged_after_long_model_injected(page, app_server):
    """長いモデル名の投入前後で .dlg の幅・位置が変わらないこと。"""
    dlg = _open_dialog(page, app_server)
    before = dlg.bounding_box()
    assert before is not None

    _inject_long_model(page)

    after = dlg.bounding_box()
    assert after is not None
    assert abs(after["width"] - before["width"]) <= TOLERANCE_PX, (
        f"長いモデル名の投入でダイアログの幅が変わりました: "
        f"{before['width']:.0f}px -> {after['width']:.0f}px"
    )
    assert abs(after["x"] - before["x"]) <= TOLERANCE_PX, (
        f"長いモデル名の投入でダイアログの位置 (x) が変わりました: "
        f"{before['x']:.0f}px -> {after['x']:.0f}px"
    )


def test_form_elements_stay_inside_dialog_after_long_model(page, app_server):
    """投入後も各 input/select とそのラベルがダイアログ内側に収まること。"""
    dlg = _open_dialog(page, app_server)
    _inject_long_model(page)

    dlg_box = dlg.bounding_box()
    assert dlg_box is not None

    problems = []

    def check(label, locator):
        try:
            _assert_inside_dlg(dlg_box, label, locator.bounding_box())
        except AssertionError as e:
            problems.append(str(e))

    for label, selector in FORM_CONTROLS:
        check(label, page.locator(selector))

    labels = page.locator("#ai-conn-form label")
    assert labels.count() >= len(FORM_CONTROLS), (
        f"フォーム内のラベルが想定より少ない: {labels.count()} 件"
    )
    for i in range(labels.count()):
        text = (labels.nth(i).inner_text() or "").strip().split("\n")[0]
        check(f"ラベル[{i}]「{text}」", labels.nth(i))

    assert not problems, "\n".join(problems)


def test_long_model_select_does_not_exceed_dialog_inner_width(
    page, app_server
):
    """長いモデル名は閉じた状態で省略され、セレクトが内幅を超えないこと。"""
    dlg = _open_dialog(page, app_server)
    _inject_long_model(page)

    dlg_box = dlg.bounding_box()
    sel_box = page.locator(SELECT).bounding_box()
    assert dlg_box is not None and sel_box is not None
    # ダイアログの内幅（左右パディングを除いた幅）を超えないこと。
    # パディング量に依存し過ぎないよう、まずダイアログ幅自体を
    # 超えないことを必須とし、内幅は bounding_box の包含でも担保する。
    _assert_inside_dlg(dlg_box, "使用モデル select", sel_box)
    assert sel_box["width"] <= dlg_box["width"] + TOLERANCE_PX, (
        f"セレクトの幅 {sel_box['width']:.0f}px がダイアログの幅 "
        f"{dlg_box['width']:.0f}px を超えています"
        "（長いモデル名が省略表示されていません）"
    )
    # 選択中の値が長いモデル名であること（省略は表示上のもので、
    # 値そのものが切り捨てられてはいけない）。
    assert page.locator(SELECT).input_value() == LONG_MODEL
