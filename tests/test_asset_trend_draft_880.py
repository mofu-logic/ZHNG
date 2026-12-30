"""Issue #880: 組み合わせの下書き＋上書き保存（統一案B）。

- 編集は下書きで、プレビュー経路は保存せずに系列・カード・
  年次表を下書きの前提で返す。保存済み一覧はそのまま返す。
- 名前の重複はアプリ側検証で止める（DB制約は付けない）。
- 追加は名前指定＋下書き複製ができ、元の保存済みは変えない。
- 削除後は隣の組み合わせが編集中になる。
- 編集中でない組み合わせの表示チェックは即時保存し、全部
  非表示の判定は下書き込みの実効表示で行う。
"""
API = "/api/v1/asset-trend-graph"
COMBOS = "/api/v1/asset-trend-combinations"

_KEYS = (
    "name", "is_visible", "asset_state_id",
    "living_expense_state_id", "housing_expense_state_id",
    "tax_expense_state_id", "start_age", "yield_main_percent",
    "yield_pension_percent", "cash_reserve_yen",
    "inflation_living_housing_percent", "inflation_tax_percent",
    "pension_start_age", "contribution_end_age",
)


def _view(client):
    r = client.get(API)
    assert r.status_code == 200, r.text
    return r.json()


def _payload(combo, **over):
    return {**{k: combo[k] for k in _KEYS}, **over}


def test_preview_reflects_draft_without_saving(client):
    view = _view(client)
    combo = view["combinations"][0]
    draft = _payload(combo, name="下書き名", yield_main_percent=9.0,
                     start_age=60)
    r = client.post(f"{API}/preview", json={
        "combination_id": combo["id"], **draft})
    assert r.status_code == 200, r.text
    preview = r.json()
    # 系列・カード・年次表は下書きの前提で描く。
    assert preview["series"][0]["name"] == "下書き名"
    assert "運用利回り 年率9.0%" in preview["series"][0]["label"]
    assert preview["kpis"][0]["lines"][0]["name"] == "下書き名"
    assert preview["table_rows"][0]["age"] == 60
    assert preview["editing_rows"][0]["age"] == 60
    # 保存済み一覧はそのままで、再取得しても保存されていない。
    assert preview["combinations"][0]["name"] == "組み合わせ1"
    assert preview["combinations"][0]["yield_main_percent"] == 3.0
    saved = _view(client)
    assert saved["combinations"][0]["name"] == "組み合わせ1"
    assert saved["combinations"][0]["yield_main_percent"] == 3.0
    assert saved["series"][0]["name"] == "組み合わせ1"


def test_preview_hiding_editing_and_validation(client):
    view = _view(client)
    first, second = view["combinations"]
    # 編集中を下書きで非表示にすると系列から消えるが保存はしない。
    r = client.post(f"{API}/preview", json={
        "combination_id": first["id"],
        **_payload(first, is_visible=False)})
    assert r.status_code == 200, r.text
    assert [s["name"] for s in r.json()["series"]] == ["組み合わせ2"]
    assert _view(client)["combinations"][0]["is_visible"] is True
    # 全部非表示になる下書きは止める。
    r = client.put(f"{COMBOS}/{second['id']}",
                   json=_payload(second, is_visible=False))
    assert r.status_code == 200, r.text
    r = client.post(f"{API}/preview", json={
        "combination_id": first["id"],
        **_payload(first, is_visible=False)})
    assert r.status_code == 422, r.text
    assert "表示" in r.json()["detail"]
    # 未知の組み合わせ・保存済み・範囲外は止める。
    r = client.post(f"{API}/preview", json={
        "combination_id": 999999, **_payload(first)})
    assert r.status_code == 404, r.text
    r = client.post(f"{API}/preview", json={
        "combination_id": first["id"],
        **_payload(first, asset_state_id=999999)})
    assert r.status_code == 422, r.text
    r = client.post(f"{API}/preview", json={
        "combination_id": first["id"],
        **_payload(first, yield_main_percent=20.1)})
    assert r.status_code == 422, r.text


def test_duplicate_name_rejected_on_update_and_create(client):
    view = _view(client)
    first, second = view["combinations"]
    r = client.put(f"{COMBOS}/{first['id']}",
                   json=_payload(first, name="組み合わせ2"))
    assert r.status_code == 422, r.text
    assert "すでに使われています" in r.json()["detail"]
    assert _view(client)["combinations"][0]["name"] == "組み合わせ1"
    # 自分と同じ名前での上書き保存はできる。
    r = client.put(f"{COMBOS}/{first['id']}",
                   json=_payload(first, yield_main_percent=4.0))
    assert r.status_code == 200, r.text
    # 追加でも重複名は止め、件数は増えない。
    r = client.post(COMBOS, json={
        "source_combination_id": first["id"], "name": "組み合わせ2"})
    assert r.status_code == 422, r.text
    assert "すでに使われています" in r.json()["detail"]
    assert len(_view(client)["combinations"]) == 2
    assert second["name"] == "組み合わせ2"


def test_create_with_name_and_draft_keeps_source(client):
    view = _view(client)
    first = view["combinations"][0]
    # 下書きで非表示・前提変更していても、新しい組み合わせは
    # 下書き内容で表示ありとして保存され、元は変わらない。
    draft = _payload(first, name="下書き名", is_visible=False,
                     yield_main_percent=7.5)
    r = client.post(COMBOS, json={
        "source_combination_id": first["id"],
        "name": "複製先", "draft": draft})
    assert r.status_code == 201, r.text
    view = r.json()
    assert [c["name"] for c in view["combinations"]] == [
        "組み合わせ1", "組み合わせ2", "複製先"]
    created = view["combinations"][-1]
    assert created["yield_main_percent"] == 7.5
    assert created["is_visible"] is True
    assert view["editing_combination_id"] == created["id"]
    source = view["combinations"][0]
    assert source["name"] == "組み合わせ1"
    assert source["yield_main_percent"] == 3.0
    assert source["is_visible"] is True


def test_create_auto_name_does_not_collide(client):
    view = _view(client)
    first, second = view["combinations"]
    r = client.delete(f"{COMBOS}/{second['id']}")
    assert r.status_code == 200, r.text
    # 名前を付け替えたあとの自動名は既存と重ならない。
    r = client.put(f"{COMBOS}/{first['id']}",
                   json=_payload(first, name="組み合わせ2"))
    assert r.status_code == 200, r.text
    r = client.post(COMBOS, json={
        "source_combination_id": first["id"]})
    assert r.status_code == 201, r.text
    names = [c["name"] for c in r.json()["combinations"]]
    assert len(names) == len(set(names))
    assert names[-1] == "組み合わせ1"


def test_delete_moves_editing_to_neighbor(client):
    view = _view(client)
    first = view["combinations"][0]
    for name in ("3番目", "4番目"):
        r = client.post(COMBOS, json={
            "source_combination_id": first["id"], "name": name})
        assert r.status_code == 201, r.text
        view = r.json()
    combos = view["combinations"]
    # 編集中（4番目・末尾）を削除すると前の組み合わせへ移る。
    r = client.delete(f"{COMBOS}/{combos[-1]['id']}")
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["editing_combination_id"] == combos[-2]["id"]
    # 編集中（3番目）を削除すると次の組み合わせが無いので前へ。
    # 中間を編集中にして削除すると次へ移る。
    r = client.put(f"{API}/editing",
                   json={"combination_id": combos[1]["id"]})
    assert r.status_code == 200, r.text
    r = client.delete(f"{COMBOS}/{combos[1]['id']}")
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["editing_combination_id"] == combos[2]["id"]
    # 編集中でない組み合わせの削除では編集対象は変わらない。
    r = client.delete(f"{COMBOS}/{combos[0]['id']}")
    assert r.status_code == 200, r.text
    assert r.json()["editing_combination_id"] == combos[2]["id"]


def test_visibility_toggle_immediate_with_draft(client):
    view = _view(client)
    first, second = view["combinations"]
    # 編集中は保存済みでは非表示、下書きでは表示。もう一方を
    # 即時保存で非表示にしても、実効表示が残るので通る。
    r = client.put(f"{COMBOS}/{first['id']}",
                   json=_payload(first, is_visible=False))
    assert r.status_code == 200, r.text
    draft = _payload(first, is_visible=True,
                     yield_main_percent=8.0)
    r = client.put(
        f"{COMBOS}/{second['id']}/visibility",
        json={"is_visible": False,
              "draft": {"combination_id": first["id"], **draft}})
    assert r.status_code == 200, r.text
    view = r.json()
    # 対象だけ保存され、下書きのプレビューは壊れない。
    assert view["combinations"][1]["is_visible"] is False
    assert view["combinations"][0]["is_visible"] is False
    assert [s["name"] for s in view["series"]] == ["組み合わせ1"]
    assert "運用利回り 年率8.0%" in view["series"][0]["label"]
    saved = _view(client)
    assert saved["combinations"][0]["yield_main_percent"] == 3.0
    # 下書きでも非表示なら全部非表示になるので止める。
    draft_hidden = _payload(first, is_visible=False)
    r = client.put(
        f"{COMBOS}/{first['id']}/visibility",
        json={"is_visible": False,
              "draft": {"combination_id": second["id"],
                        **_payload(second, is_visible=False)}})
    # 編集中は2番目ではないが、下書き込みで表示が残らない。
    assert r.status_code == 422, r.text
    assert draft_hidden["is_visible"] is False
    # 下書きなしの切り替えも通る。
    r = client.put(f"{COMBOS}/{second['id']}/visibility",
                   json={"is_visible": True})
    assert r.status_code == 200, r.text
    assert r.json()["combinations"][1]["is_visible"] is True
    r = client.put(f"{COMBOS}/999999/visibility",
                   json={"is_visible": True})
    assert r.status_code == 404, r.text


def test_page_has_draft_controls(client):
    r = client.get("/asset-trend-graph")
    assert r.status_code == 200, r.text
    html = r.text
    assert "名前をつけて追加" in html
    assert "上書き保存" in html
    assert "● 未保存" in html
    assert "未保存の変更があります" in html
    assert "破棄して切り替える" in html
    assert "編集中の組み合わせを複製して" in html
    assert "削除すると戻せません" in html
    assert "＋ 組み合わせを追加" not in html
    assert "この組み合わせを削除" not in html
