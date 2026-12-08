"""AI相談ページ（/consultations/{id}）と履歴の部分更新フラグメント。

仕様の正は docs/screens/ai-consultation.md。回答 Markdown は
core/ai_markdown.py でサニタイズして描画する。履歴フラグメントは
銘柄詳細画面の自動更新（「回答作成中」がある間だけ）が使う。
"""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.core.ai_consultation import load_ai_section, load_consultation_display
from app.core.ai_markdown import render_markdown
from app.db import db
from app.templating import templates

router = APIRouter()


@router.get("/consultations/{consultation_id}", response_class=HTMLResponse)
def consultation_page(request: Request, consultation_id: int):
    with db() as conn:
        consultation = load_consultation_display(conn, consultation_id)
    if consultation is None:
        raise HTTPException(status_code=404, detail="consultation not found")
    answer_html = (
        render_markdown(consultation["answer"])
        if consultation["answer"] else "")
    return templates.TemplateResponse(
        request, "consultation.html",
        dict(consultation=consultation, answer_html=answer_html),
    )


@router.get(
    "/stocks/{code}/ai-consultations/rows", response_class=HTMLResponse)
def ai_consultation_rows(request: Request, code: str):
    code = code.strip().upper()
    with db() as conn:
        section = load_ai_section(conn, code)
    return templates.TemplateResponse(
        request, "ai_consult_history.html", section)
