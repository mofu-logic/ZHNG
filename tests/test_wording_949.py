"""Issue #949: 利用者向け文言から出典依存の説明を抜く。

画面の「？」・説明文では、データ取得元の依存・遅延・出典を
説明せず、データがない場合にどうなるか（空欄になる、開示日が
古いままになる等）を説明する。データ更新画面の項目名は取得
対象そのものの名前として残すが、遅延の注記は付けない。
AI相談文脈（モデル向け）の明示は対象外とする。
"""
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _page(client, path):
    response = client.get(path)
    assert response.status_code == 200, response.text[:400]
    return response.text


def test_user_pages_have_no_source_dependency_wording(client, db):
    for path in ("/candidates", "/master", "/data", "/"):
        page = _page(client, path)
        assert "12週間" not in page, path
        assert "出典：J-Quants" not in page, path
        assert "無料枠" not in page, path


def test_replacement_explains_missing_data(client, db):
    candidates = _page(client, "/candidates")
    assert "開示日が古いまま" in candidates
    assert "空欄になります" in candidates
    data = _page(client, "/data")
    assert "空欄か、直近に取り込めた値のまま" in data


def test_screen_specs_follow_wording():
    for name in ("candidates.md", "master.md", "ai-screening.md",
                 "data-update.md"):
        text = (REPO_ROOT / "docs" / "screens" / name).read_text(
            encoding="utf-8")
        assert "12週間" not in text, name
        assert "出典はJ-Quants" not in text, name
        assert "無料枠" not in text, name
