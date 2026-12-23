"""Issue #663: 保有株のニュースで使用するAIを選択できるようにする。

仕様:
- サマリー「保有株のニュース」ボタンの隣に、登録済みAIモデル接続
  （接続名＋モデル名）を選ぶリストボックスを置く。
- 初期選択は現行の自動選択と同じ接続（tools_enabled=true の先頭、
  id順）。設定画面に既定AIの概念は作らない。
- 選択はその実行だけに使い、設定や次回の初期選択を変えない。
- tools_enabled=false の接続は選択できない形で示す。
- 実行中はボタンとリストボックスを操作できない。
- 接続なし／有効な接続なしは、既存の開始時エラー文言で対処が分かる。
- 表示後に選択した接続が削除／tools無効化された場合は、別のAIへ
  黙って切り替えず、理由と対処が分かる開始時エラーにする。
- APIで接続指定を省略した場合は現行の自動選択で後方互換を保つ。
- 画面JSは選択した connection_id をPOSTに送る。

内部関数の名前や要素idの付け方は固定せず、画面の見え方・APIの
応答・実行レコードに残る接続という振る舞いで確かめる。
"""
import re
from datetime import date

from bs4 import BeautifulSoup

from app.core import ai_ir_check as ir
from conftest import seed_settings, seed_stock_holding

TODAY = date(2026, 12, 23)


def _seed_connection(db, name, model, tools_enabled=True):
    row = db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model,"
        " tools_enabled) VALUES (%s, 'http://model.invalid/v1', NULL,"
        " %s, %s) RETURNING id",
        (name, model, tools_enabled),
    ).fetchone()
    db.commit()
    return row["id"]


def _seed_three(db):
    """無効な接続が先頭、有効な接続が2件ある状態を作る。"""
    off_id = _seed_connection(
        db, "接続OFF", "model-off", tools_enabled=False)
    first_id = _seed_connection(db, "接続A", "model-a")
    second_id = _seed_connection(db, "接続B", "model-b")
    return off_id, first_id, second_id


def _ir_controls(page_html):
    """保有株のニュース節にある取得ボタンとAI選択リストボックスを返す。"""
    soup = BeautifulSoup(page_html, "html.parser")
    heading = next(
        (h for h in soup.find_all("h2")
         if h.get_text(strip=True) == "保有株のニュース"),
        None)
    assert heading is not None, "サマリーに「保有株のニュース」節がありません"
    section = []
    for sibling in heading.find_next_siblings():
        if sibling.name == "h2":
            break
        section.append(sibling)
    button = None
    select = None
    for element in section:
        for candidate in element.find_all("button"):
            if "保有株のニュースを取得する" in candidate.get_text():
                button = candidate
        if select is None:
            select = element.find("select")
    assert button is not None, "保有株のニュースの取得ボタンがありません"
    assert select is not None, (
        "保有株のニュース節に、使用するAIを選ぶリストボックス"
        "（select要素）がありません")
    return soup, button, select


def _options(select):
    return [
        {
            "value": option.get("value"),
            "text": option.get_text(strip=True),
            "disabled": option.has_attr("disabled"),
            "selected": option.has_attr("selected"),
        }
        for option in select.find_all("option")
    ]


def _effective_selected_value(select):
    """ブラウザで実際に初期選択になる option の value。

    selected 属性が無ければ先頭の option が選ばれるため、その
    実効値で見る（属性の有無そのものは固定しない）。
    """
    options = _options(select)
    assert options, "AI選択リストボックスに選択肢がありません"
    for option in options:
        if option["selected"]:
            return option["value"]
    return options[0]["value"]


def _option_for(select, connection_id):
    for option in _options(select):
        if option["value"] == str(connection_id):
            return option
    raise AssertionError(
        f"接続 id={connection_id} の選択肢がありません: {_options(select)}")


def _fake_run(monkeypatch, captured):
    """背景実行を、接続を記録して即座に終わるフェイクに差し替える。"""
    from app.routes import ai_ir_checks

    def check_one(connection, code, name, today):
        captured.append(connection)
        return {"impact": "中", "summary": "増配",
                "content": "1株配当を増額した。", "pdf_url": None}

    monkeypatch.setattr(
        ai_ir_checks, "run_ir_check",
        lambda run_id: ir.run_ir_check(
            run_id, today=TODAY, check_one=check_one))


def _runs(db):
    return db.execute(
        "SELECT * FROM ai_ir_check_runs ORDER BY id").fetchall()


def _assert_start_error(res, reason_words):
    assert res.status_code == 409, res.text
    detail = res.json()["detail"]
    assert "取得できませんでした" in detail, detail
    assert any(word in detail for word in reason_words), (
        f"開始できない理由が文言から分かりません: {detail}")
    assert any(word in detail for word in (
        "設定画面", "選び直", "選択し直", "別のAI", "もう一度")), (
        f"対処の方法が文言から分かりません: {detail}")
    return detail


# ---------------------------------------------------------------- 画面表示

def test_summary_select_lists_connections_and_preselects_auto_choice(
        client, db):
    seed_settings(db)
    off_id, first_id, second_id = _seed_three(db)

    _soup, button, select = _ir_controls(client.get("/summary").text)

    # ボタンの隣（同じ操作行の中）に置かれている
    assert (button.parent is select.parent
            or button.parent in select.parents
            or select.parent in button.parents), (
        "AI選択リストボックスが取得ボタンの隣にありません")
    assert not button.has_attr("disabled")
    assert not select.has_attr("disabled")
    # 何を選ぶリストボックスか分かる名前が付いている
    labelled = (
        select.get("aria-label")
        or select.find_parent("label")
        or (select.get("id")
            and _soup.find("label", attrs={"for": select.get("id")})))
    assert labelled, "AI選択リストボックスにラベルがありません"

    # 登録済み接続がすべて、接続名＋モデル名で並ぶ
    assert len(_options(select)) == 3
    for connection_id, name, model in (
            (off_id, "接続OFF", "model-off"),
            (first_id, "接続A", "model-a"),
            (second_id, "接続B", "model-b")):
        option = _option_for(select, connection_id)
        assert name in option["text"], option
        assert model in option["text"], option

    # tools_enabled=false は選択できない形で示す
    assert _option_for(select, off_id)["disabled"], (
        "Webの情報を参照しない接続が選択できてしまいます")
    assert not _option_for(select, first_id)["disabled"]
    assert not _option_for(select, second_id)["disabled"]

    # 初期選択は現行の自動選択（有効な接続の先頭、id順）
    assert _effective_selected_value(select) == str(first_id)


def test_summary_select_and_button_disabled_while_running(client, db):
    seed_settings(db)
    _seed_three(db)
    with ir.db() as conn:
        ir.start_ir_check(conn)

    _soup, button, select = _ir_controls(client.get("/summary").text)

    assert button.has_attr("disabled"), "実行中でも取得ボタンを押せます"
    assert select.has_attr("disabled"), (
        "実行中でもAI選択リストボックスを操作できます")


def test_summary_without_usable_connection_keeps_start_error_path(
        client, db):
    seed_settings(db)
    # 接続が1件も無い状態でもリストボックスとボタンはあり、
    # 押すと既存の開始時エラーで対処が分かる
    _soup, button, select = _ir_controls(client.get("/summary").text)
    assert not button.has_attr("disabled")
    # 選べる選択肢は無い（空か、無効な案内だけ）
    assert all(option["disabled"] for option in _options(select))

    res = client.post("/api/v1/ir-checks")
    detail = _assert_start_error(res, ("設定画面", "モデル接続"))
    assert "Webの情報を参照する" in detail, detail
    assert _runs(db) == []


def test_summary_with_only_disabled_connection_shows_it_unselectable(
        client, db):
    seed_settings(db)
    off_id = _seed_connection(
        db, "接続OFF", "model-off", tools_enabled=False)

    _soup, button, select = _ir_controls(client.get("/summary").text)
    option = _option_for(select, off_id)
    assert "接続OFF" in option["text"] and "model-off" in option["text"]
    assert option["disabled"]
    assert not button.has_attr("disabled")

    res = client.post("/api/v1/ir-checks")
    detail = _assert_start_error(res, ("設定画面", "モデル接続"))
    assert "Webの情報を参照する" in detail, detail
    assert _runs(db) == []


# ---------------------------------------------------------------- APIの選択

def test_api_runs_with_selected_connection(client, db, monkeypatch):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A")
    _off_id, _first_id, second_id = _seed_three(db)
    captured = []
    _fake_run(monkeypatch, captured)

    res = client.post(
        "/api/v1/ir-checks", json={"connection_id": second_id})

    assert res.status_code == 201, res.text
    runs = _runs(db)
    assert len(runs) == 1
    assert runs[0]["connection_id"] == second_id
    assert runs[0]["connection_name"] == "接続B"
    assert runs[0]["model"] == "model-b"
    assert runs[0]["status"] == "succeeded"
    # 実際にモデルを呼ぶ段でも、選んだ接続が渡る
    assert [c["id"] for c in captured] == [second_id]


def test_api_without_connection_id_keeps_auto_selection(
        client, db, monkeypatch):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A")
    _off_id, first_id, _second_id = _seed_three(db)
    captured = []
    _fake_run(monkeypatch, captured)

    # ボディなし（従来の呼び方）
    res = client.post("/api/v1/ir-checks")
    assert res.status_code == 201, res.text
    # connection_id を含まないJSONボディでも同じ
    res = client.post("/api/v1/ir-checks", json={})
    assert res.status_code == 201, res.text

    assert [run["connection_id"] for run in _runs(db)] == [
        first_id, first_id]
    assert [c["id"] for c in captured] == [first_id, first_id]


def test_selection_applies_to_one_run_only(client, db, monkeypatch):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A")
    _off_id, first_id, second_id = _seed_three(db)
    before = db.execute(
        "SELECT id, name, model, tools_enabled FROM ai_connections"
        " ORDER BY id").fetchall()
    captured = []
    _fake_run(monkeypatch, captured)

    res = client.post(
        "/api/v1/ir-checks", json={"connection_id": second_id})
    assert res.status_code == 201, res.text

    # 次回表示の初期選択は、選んだ接続に引きずられず自動選択のまま
    _soup, _button, select = _ir_controls(client.get("/summary").text)
    assert _effective_selected_value(select) == str(first_id)
    # 接続の設定自体も変わらない
    after = db.execute(
        "SELECT id, name, model, tools_enabled FROM ai_connections"
        " ORDER BY id").fetchall()
    assert after == before
    # 設定画面に既定AIの概念は増えていない
    settings_page = client.get("/settings").text
    for phrase in ("既定のAI", "既定AI", "デフォルトのAI", "既定のモデル接続"):
        assert phrase not in settings_page

    # 次回の省略実行も自動選択に戻る
    res = client.post("/api/v1/ir-checks")
    assert res.status_code == 201, res.text
    assert [run["connection_id"] for run in _runs(db)] == [
        second_id, first_id]


# ------------------------------------------------- 表示後の削除・無効化

def test_selected_connection_deleted_after_display_errors(
        client, db, monkeypatch):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A")
    _off_id, _first_id, second_id = _seed_three(db)
    assert client.get("/summary").status_code == 200  # 表示した後
    captured = []
    _fake_run(monkeypatch, captured)

    db.execute("DELETE FROM ai_connections WHERE id = %s", (second_id,))
    db.commit()
    res = client.post(
        "/api/v1/ir-checks", json={"connection_id": second_id})

    # 別のAIへ黙って切り替えず、理由と対処のある開始時エラー
    _assert_start_error(
        res, ("削除", "見つかりません", "存在しません", "使用できません"))
    assert _runs(db) == []
    assert captured == []


def test_selected_connection_disabled_after_display_errors(
        client, db, monkeypatch):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A")
    _off_id, _first_id, second_id = _seed_three(db)
    assert client.get("/summary").status_code == 200  # 表示した後
    captured = []
    _fake_run(monkeypatch, captured)

    db.execute(
        "UPDATE ai_connections SET tools_enabled = false WHERE id = %s",
        (second_id,))
    db.commit()
    res = client.post(
        "/api/v1/ir-checks", json={"connection_id": second_id})

    _assert_start_error(
        res, ("Webの情報を参照する", "有効", "使用できません"))
    assert _runs(db) == []
    assert captured == []


# ---------------------------------------------------------------- 画面JS

def _ir_script(page_html):
    soup, _button, select = _ir_controls(page_html)
    scripts = "\n".join(
        script.get_text() for script in soup.find_all("script"))
    identifier = select.get("id") or select.get("name")
    assert identifier, (
        "AI選択リストボックスに id も name も無く、JSから"
        "選択値を読めません")
    assert identifier in scripts, (
        "画面JSがAI選択リストボックスを参照していません")
    return scripts, identifier


def _select_variable(script, identifier):
    match = re.search(
        r"(?:const|let|var)\s+(\w+)\s*=\s*document\."
        r"(?:getElementById|querySelector)\([^)]*"
        + re.escape(identifier),
        script)
    return match.group(1) if match else None


def test_page_js_posts_selected_connection_id(client, db):
    seed_settings(db)
    _seed_three(db)
    script, identifier = _ir_script(client.get("/summary").text)
    variable = _select_variable(script, identifier)

    # 選択値を読んでいる
    value_read = (
        (variable and re.search(
            r"\b" + re.escape(variable) + r"\.value\b", script))
        or re.search(
            r"(?:getElementById|querySelector)\([^)]*"
            + re.escape(identifier) + r"[^)]*\)\.value\b", script))
    assert value_read, "画面JSがリストボックスの選択値を読んでいません"

    # connection_id としてPOSTボディに入る
    sends_connection_id = (
        re.search(r"connection_id\s*:\s*[^,}\n]*\.value\b", script)
        or (variable and re.search(
            r"connection_id\s*:\s*(?:Number\(|parseInt\()?\s*"
            + re.escape(variable) + r"\b", script))
        or re.search(r"\{\s*connection_id\s*[,}]", script))
    assert sends_connection_id, (
        "画面JSが選択した connection_id をPOSTに送っていません")
    assert "/api/v1/ir-checks" in script
    assert "application/json" in script, (
        "connection_id をJSONで送るための Content-Type がありません")


def test_page_js_disables_controls_while_starting(client, db):
    seed_settings(db)
    _seed_three(db)
    script, identifier = _ir_script(client.get("/summary").text)
    variable = _select_variable(script, identifier)
    assert variable, (
        "画面JSがAI選択リストボックスを変数に取っておらず、"
        "実行中に操作できなくする配線が見当たりません")

    assert re.search(
        r"\b" + re.escape(variable) + r"\.disabled\s*=\s*true\b",
        script), "開始直後にリストボックスを操作できなくしていません"
    # 開始に失敗したら、選び直して再実行できるよう戻す
    assert re.search(
        r"\b" + re.escape(variable) + r"\.disabled\s*=\s*false\b",
        script), "開始失敗時にリストボックスを操作できる状態へ戻していません"
