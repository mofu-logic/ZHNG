"""Issue #472: 接続ごとのプロンプト廃止。systemはアプリ固定。"""


def test_settings_dialog_has_no_prompt_field(client):
    r = client.get("/settings?tab=ai")
    assert r.status_code == 200
    assert 'name="base_instruction"' not in r.text
    assert "data-ai-conn-base-instruction" not in r.text


def test_connection_api_does_not_expose_prompt(client):
    r = client.post("/api/v1/ai-connections", json={
        "name": "接続472", "endpoint": "https://ai.example.test/v1",
        "model": "m", "base_instruction": "カスタム指示マーカー"})
    assert r.status_code in (200, 201), r.text
    assert "base_instruction" not in r.json()
    got = client.get(f"/api/v1/ai-connections/{r.json()['id']}")
    assert "base_instruction" not in got.json()
