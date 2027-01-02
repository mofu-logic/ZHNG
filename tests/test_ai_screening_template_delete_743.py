"""Issue #743: AIスクリーニングのテンプレート削除と文言変更。

- 削除ボタンはテンプレート選択リストの右隣（.subdangerbtn「削除」、#1052）。
  未選択時は隠さず無効化し、選択中のみ有効。
- 文言は「要望」を削り「テンプレート」「スクリーニング内容」に
  変える（AIスクリーニング画面内すべて。個別AI相談側と内部名は
  据え置き）。
- 説明文は入力欄の下から「スクリーニング内容」ラベル横の
  「？」ツールチップへ移し、フォームの max-width を外す。
"""
import re

PAGE = "/ai-screening"
RUNS = "/api/v1/ai-screening-runs"
TEMPLATES = "/api/v1/ai-screening-request-templates"

TIP = ("ここに書いた内容が、AIが銘柄を評価するときの観点になります。\n"
       "点数の尺度（例：100点満点）もここで指定できます。\n"
       "指定が無ければAIが尺度を決め、理由に明記します。")


def test_page_wording_delete_button_and_layout(client, db):
    html = client.get(PAGE).text
    # 「要望」は画面内から消える
    assert "要望" not in html
    # ラベルと保存ボタン
    assert "テンプレート" in html
    assert "スクリーニング内容" in html
    assert "テンプレートを保存する" in html
    # 見出し横？の文言
    assert "点数の尺度はスクリーニング内容で指定できます。" in html
    # 説明はラベル横の？（help_tip）へ移り、入力欄の下のヒントは無い
    assert TIP in html
    assert "要望が評価の観点になります" not in html
    # フォームは節の幅いっぱい（max-width 640px を外す）
    assert "max-width:640px" not in html
    assert "max-width: 640px" not in html
    # 削除ボタン: 選択リストの右隣、副アクション（危険）
    # .subdangerbtn（#1052 で標準段にそろえた）、未選択時は無効化
    btn = re.search(
        r'<button[^>]*id="screening-template-delete"[^>]*>([^<]*)</button>',
        html)
    assert btn is not None
    assert btn.group(1).strip() == "削除"
    assert 'class="subdangerbtn"' in btn.group(0)
    assert 'aria-label="選択中のテンプレートを削除する"' in btn.group(0)
    assert "disabled" in btn.group(0)
    assert html.index('id="screening-template"') < html.index(
        'id="screening-template-delete"')
    # テンプレートが無い場合のリスト表示は従来どおり
    assert '<option value="">選択してください</option>' in html
    # 保存まわりの文言（ダイアログ・トースト・エラー）
    assert "テンプレートを保存しました" in html
    assert "テンプレートを保存できませんでした" in html
    assert "スクリーニング内容を入力してから保存してください。" in html
    # 実行時エラー
    assert ("スクリーニング内容を入力してください。"
            "スクリーニング内容が評価の観点になります。") in html
    # 削除ダイアログの文言
    assert "テンプレートを削除しますか？" in html
    assert "を削除します。" in html
    assert "削除したテンプレートは元に戻せません。" in html
    assert "削除しました" in html


def test_template_not_found_detail_wording(client, db):
    for method in ("get", "delete"):
        r = getattr(client, method)(f"{TEMPLATES}/999999")
        assert r.status_code == 404, r.text
        assert r.json()["detail"] == "テンプレートが見つかりませんでした"
    r = client.put(f"{TEMPLATES}/999999",
                   json={"name": "x", "body": "y"})
    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "テンプレートが見つかりませんでした"


def test_run_empty_request_detail_wording(client, db):
    r = client.post(RUNS, json={"codes": [], "connection_id": 1,
                                "request": "  "})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == (
        "スクリーニング内容を入力してください。"
        "スクリーニング内容が評価の観点になります。")


def test_delete_template_via_api(client, db):
    r = client.post(TEMPLATES, json={"name": "削除対象", "body": "本文"})
    assert r.status_code == 201, r.text
    template_id = r.json()["id"]
    r = client.delete(f"{TEMPLATES}/{template_id}")
    assert r.status_code == 204, r.text
    assert client.get(TEMPLATES).json() == []
    assert "削除対象" not in client.get(PAGE).text
