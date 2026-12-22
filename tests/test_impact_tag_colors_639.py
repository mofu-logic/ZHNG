"""Issue #639: 保有株のニュースのインパクト色分け。

合意済みモックの見え方: 高=赤系タグ / 中=黄系タグ / 低=青系タグ。
文字（高/中/低）は残し、色だけで状態を伝えない。色は DESIGN.md
第2節のトークンと第6節「タグ」のバリエーションとして定義し、
部品見本にも同じ実物を載せる。
"""
import re
from datetime import date
from pathlib import Path

from app.core import ai_ir_check as ir
from conftest import seed_settings, seed_stock_holding

REPO_ROOT = Path(__file__).resolve().parent.parent
CSS = (REPO_ROOT / "web" / "app" / "static" / "app.css").read_text(
    encoding="utf-8")
DESIGN = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")

# impact -> (tag class, background token, token value)
IMPACTS = {
    "高": ("impact-high", "--color-impact-high-bg", "#fbe9eb"),
    "中": ("impact-medium", "--color-impact-medium-bg", "#fdf0d3"),
    "低": ("impact-low", "--color-impact-low-bg", "#e3ecf7"),
}


def _seed_connection(db):
    row = db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model,"
        " tools_enabled) VALUES (%s, %s, NULL, %s, %s) RETURNING id",
        ("接続A", "http://model.invalid/v1", "model-a", True),
    ).fetchone()
    db.commit()
    return row["id"]


def test_summary_impact_tags_are_color_coded(client, db):
    seed_settings(db)
    impacts = {"1111": "高", "2222": "中", "3333": "低"}
    for code in impacts:
        seed_stock_holding(db, code=code, name=f"銘柄{code}")
    _seed_connection(db)
    with ir.db() as conn:
        run = ir.start_ir_check(conn)
    ir.run_ir_check(
        run["id"], today=date(2026, 12, 22),
        check_one=lambda c, code, name, today: {
            "impact": impacts[code], "summary": f"発表{code}",
            "content": "内容", "pdf_url": None})
    page = client.get("/summary").text
    for impact, (cls, _token, _value) in IMPACTS.items():
        assert f'<span class="tag {cls}">{impact}</span>' in page
    # 旧来の注意喚起タグでの表示は残らない
    assert '<span class="tag attention">高</span>' not in page


def test_impact_tag_tokens_defined_in_design_and_css():
    for _impact, (cls, token, value) in IMPACTS.items():
        # DESIGN.md 第2節にトークン名と値がある
        assert token.removeprefix("--color-") in DESIGN
        assert value in DESIGN
        # app.css の :root に同じ値で定義される
        assert re.search(
            re.escape(token) + r"\s*:\s*" + re.escape(value), CSS), token
        # タグのバリエーションが背景トークンを参照する（16進直書きなし）
        m = re.search(r"\.tag\." + cls + r"\s*\{([^}]*)\}", CSS)
        assert m, f"app.css に .tag.{cls} がありません"
        assert f"var({token})" in m.group(1)


def test_component_catalog_shows_impact_tags(client, db):
    seed_settings(db)
    page = client.get("/component-catalog").text
    for impact, (cls, _token, _value) in IMPACTS.items():
        assert f'<span class="tag {cls}">{impact}</span>' in page
