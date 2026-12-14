"""AIモデル接続・AIスキルのルート（/api/v1/ai-connections, /api/v1/ai-skills）。

Issue #75 第1段。APIキーは応答・ログのどこにも含めない。
モデル一覧取得はサーバ側で対象エンドポイントの /models を叩く。
"""
import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.ai_prompt import normalize_base_instruction
from app.core.ai_settings import (
    DEFAULT_TIMEOUT_SECONDS,
    TIMEOUT_SECONDS_MAX,
    TIMEOUT_SECONDS_MIN,
    MAX_TOOL_ROUNDS_MAX,
    MAX_TOOL_ROUNDS_MIN,
    SAMPLING_PARAM_NAMES,
    TOP_K_MAX,
    connection_out,
    parse_skill_frontmatter,
    sampling_params,
    skill_out,
)
from app.db import db
from app.observability import emit_event

router = APIRouter()

MODEL_GATE_DETAIL = (
    "使用モデルが確定していません。モデル一覧を取得して"
    "使用モデル（model）を選択してください"
)


class ConnectionIn(BaseModel):
    name: str | None = None
    endpoint: str | None = None
    api_key: str | None = None
    model: str | None = None
    timeout_seconds: int = Field(
        default=DEFAULT_TIMEOUT_SECONDS,
        ge=TIMEOUT_SECONDS_MIN, le=TIMEOUT_SECONDS_MAX)
    tools_enabled: bool | None = None
    # フェーズ分離（Issue #407）。省略時は既存値を保持し、
    # 新規作成時は既定OFF。
    phase_separation_enabled: bool | None = None
    # 生成パラメータ（任意設定、Issue #416）。空欄（null・省略）は
    # 未設定で、相談リクエストに含めない。範囲の根拠は PR 説明に残す:
    # temperature は OpenAI 互換APIの一般的な範囲 0〜2、top_p は
    # 累積確率なので 0〜1、top_k は候補数なので 0〜TOP_K_MAX の
    # 整数（0 は llama.cpp 系で無効化の意味を持つ）、repeat_penalty は
    # 1 が中立で一般に 1.0〜1.3 程度のため 0 より大きく 2 以下。
    temperature: float | None = Field(
        default=None, ge=0, le=2, allow_inf_nan=False)
    top_p: float | None = Field(
        default=None, ge=0, le=1, allow_inf_nan=False)
    top_k: int | None = Field(default=None, ge=0, le=TOP_K_MAX)
    repeat_penalty: float | None = Field(
        default=None, gt=0, le=2, allow_inf_nan=False)
    # ベース指示と往復上限（任意設定、Issue #424）。空欄（null・
    # 省略、指示文は空文字・空白のみも）は未設定で、相談では
    # 既定文・既定上限を使う。往復上限の範囲の正は ai_settings。
    base_instruction: str | None = None
    max_tool_rounds: int | None = Field(
        default=None, ge=MAX_TOOL_ROUNDS_MIN, le=MAX_TOOL_ROUNDS_MAX)


class ModelsIn(BaseModel):
    endpoint: str | None = None
    api_key: str | None = None
    connection_id: int | None = None


class SkillIn(BaseModel):
    markdown: str | None = None


def _require_model(model):
    if model is None or not str(model).strip():
        raise HTTPException(status_code=422, detail=MODEL_GATE_DETAIL)


def _require_name_endpoint(payload):
    if not payload.name or not payload.name.strip():
        raise HTTPException(status_code=422, detail="接続名を入力してください")
    if not payload.endpoint or not payload.endpoint.strip():
        raise HTTPException(
            status_code=422, detail="エンドポイントURLを入力してください"
        )


def _merged_optional(payload, existing, names):
    """更新後の任意設定項目を決める。

    明示的な null は未設定（空欄）に戻し、項目自体を省略した
    場合は既存値を保持する（画面は常に全項目を送り、空欄は
    null で送る）。生成パラメータとベース指示・往復上限で共通。
    """
    return {
        name: (getattr(payload, name)
               if name in payload.model_fields_set
               else existing.get(name))
        for name in names
    }


def _instruction_chars(row):
    """ログ用のベース指示の文字数。未設定は None（本文は残さない）。"""
    value = row.get("base_instruction")
    return len(value) if value else None


def _get_connection_row(conn, conn_id):
    return conn.execute(
        "SELECT * FROM ai_connections WHERE id = %s", (conn_id,)
    ).fetchone()


def _get_skill_row(conn, skill_id):
    return conn.execute(
        "SELECT * FROM ai_skills WHERE id = %s", (skill_id,)
    ).fetchone()


def _validate_skill_markdown(markdown):
    try:
        parse_skill_frontmatter(markdown)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/api/v1/ai-connections", tags=["ai-connections"])
def api_ai_connections_list():
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM ai_connections ORDER BY id"
        ).fetchall()
    return [connection_out(r) for r in rows]


def _fail_models_fetch(endpoint, reason, detail):
    emit_event(
        "ai_models.fetch_failed", severity="ERROR",
        endpoint=endpoint, reason=reason,
    )
    raise HTTPException(status_code=502, detail=detail)


def _models_error_summary(response):
    try:
        body = response.json()
    except Exception:
        return ""
    if not isinstance(body, dict):
        return ""
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or "")
    if isinstance(err, str):
        return err
    if body.get("message"):
        return str(body["message"])
    return ""


def _extract_model_names(body):
    raw = []
    if isinstance(body, dict):
        for key in ("data", "models"):
            if isinstance(body.get(key), list):
                raw = body[key]
                break
    elif isinstance(body, list):
        raw = body
    models = []
    for entry in raw:
        if isinstance(entry, str):
            models.append(entry)
        elif isinstance(entry, dict) and entry.get("id"):
            models.append(str(entry["id"]))
        elif isinstance(entry, dict) and entry.get("name"):
            models.append(str(entry["name"]))
    return models


@router.post("/api/v1/ai-connections/models", tags=["ai-connections"])
def api_ai_connections_models(payload: ModelsIn):
    endpoint = (payload.endpoint or "").strip()
    if not endpoint:
        raise HTTPException(
            status_code=422, detail="エンドポイントURLを入力してください"
        )
    url = endpoint.rstrip("/") + "/models"
    headers = {}
    api_key = payload.api_key
    if not api_key and payload.connection_id is not None:
        with db() as conn:
            row = _get_connection_row(conn, payload.connection_id)
        if row is not None:
            api_key = row["api_key"]
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        with httpx.Client(timeout=10.0) as client:
            response = client.get(url, headers=headers)
    except httpx.HTTPError as e:
        reason = f"接続できませんでした: {e.__class__.__name__}"
        _fail_models_fetch(
            endpoint, reason,
            "モデル一覧を取得できませんでした。"
            f"対象エンドポイントに接続できませんでした（{reason}）",
        )
    if response.status_code >= 400:
        summary = _models_error_summary(response) or (
            f"HTTP {response.status_code}"
        )
        _fail_models_fetch(
            endpoint, f"{response.status_code}: {summary}",
            "モデル一覧を取得できませんでした"
            f"（{response.status_code}: {summary}）。"
            "エンドポイントとAPIキーを確認してください",
        )
    try:
        body = response.json()
    except Exception:
        _fail_models_fetch(
            endpoint, "invalid response body",
            "モデル一覧を取得できませんでした。対象の応答が不正です",
        )
    models = _extract_model_names(body)
    emit_event(
        "ai_models.fetched", endpoint=endpoint, count=len(models)
    )
    return {"models": models}


@router.post("/api/v1/ai-connections", status_code=201, tags=["ai-connections"])
def api_ai_connections_create(payload: ConnectionIn):
    _require_model(payload.model)
    _require_name_endpoint(payload)
    with db() as conn:
        row = conn.execute(
            "INSERT INTO ai_connections"
            "(name, endpoint, api_key, model, timeout_seconds,"
            " tools_enabled, temperature, top_p, top_k,"
            " repeat_penalty, base_instruction, max_tool_rounds,"
            " phase_separation_enabled)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
            " %s)"
            " RETURNING *",
            (payload.name.strip(), payload.endpoint.strip(),
             payload.api_key or None, payload.model.strip(),
             payload.timeout_seconds, bool(payload.tools_enabled),
             payload.temperature, payload.top_p, payload.top_k,
             payload.repeat_penalty,
             normalize_base_instruction(payload.base_instruction),
             payload.max_tool_rounds,
             bool(payload.phase_separation_enabled)),
        ).fetchone()
        conn.commit()
    emit_event(
        "ai_connection.created", connection_id=row["id"], name=row["name"]
    )
    return connection_out(row)


@router.get("/api/v1/ai-connections/{conn_id}", tags=["ai-connections"])
def api_ai_connections_get(conn_id: int):
    with db() as conn:
        row = _get_connection_row(conn, conn_id)
    if row is None:
        raise HTTPException(status_code=404, detail="ai connection not found")
    return connection_out(row)


@router.put("/api/v1/ai-connections/{conn_id}", tags=["ai-connections"])
def api_ai_connections_update(conn_id: int, payload: ConnectionIn):
    _require_model(payload.model)
    _require_name_endpoint(payload)
    with db() as conn:
        existing = _get_connection_row(conn, conn_id)
        if existing is None:
            raise HTTPException(
                status_code=404, detail="ai connection not found"
            )
        api_key = payload.api_key if payload.api_key else existing["api_key"]
        tools_enabled = (
            existing["tools_enabled"] if payload.tools_enabled is None
            else payload.tools_enabled)
        phase_separation_enabled = (
            existing.get("phase_separation_enabled")
            if payload.phase_separation_enabled is None
            else payload.phase_separation_enabled)
        merged = _merged_optional(
            payload, existing,
            SAMPLING_PARAM_NAMES + ("base_instruction", "max_tool_rounds"))
        base_instruction = normalize_base_instruction(
            merged["base_instruction"])
        row = conn.execute(
            "UPDATE ai_connections SET name=%s, endpoint=%s, api_key=%s,"
            " model=%s, timeout_seconds=%s, tools_enabled=%s,"
            " temperature=%s, top_p=%s, top_k=%s, repeat_penalty=%s,"
            " base_instruction=%s, max_tool_rounds=%s,"
            " phase_separation_enabled=%s"
            " WHERE id=%s RETURNING *",
            (payload.name.strip(), payload.endpoint.strip(), api_key,
             payload.model.strip(), payload.timeout_seconds,
             tools_enabled, merged["temperature"], merged["top_p"],
             merged["top_k"], merged["repeat_penalty"],
             base_instruction, merged["max_tool_rounds"],
             bool(phase_separation_enabled), conn_id),
        ).fetchone()
        conn.commit()
    # 変更前後の生成パラメータ・ベース指示・往復上限を残す
    # （APIキーは含めない。未設定は null として残る）。指示文は
    # 長くなり得る本文をログに残さず、文字数で要約する。
    before = sampling_params(existing)
    after = sampling_params(row)
    emit_event(
        "ai_connection.updated", connection_id=row["id"], name=row["name"],
        **{f"{name}_before": before[name]
           for name in SAMPLING_PARAM_NAMES},
        **{f"{name}_after": after[name]
           for name in SAMPLING_PARAM_NAMES},
        base_instruction_before_chars=_instruction_chars(existing),
        base_instruction_after_chars=_instruction_chars(row),
        max_tool_rounds_before=existing.get("max_tool_rounds"),
        max_tool_rounds_after=row.get("max_tool_rounds"),
        phase_separation_enabled_before=bool(
            existing.get("phase_separation_enabled")),
        phase_separation_enabled_after=bool(
            row.get("phase_separation_enabled")),
    )
    return connection_out(row)


@router.delete(
    "/api/v1/ai-connections/{conn_id}", status_code=204,
    tags=["ai-connections"],
)
def api_ai_connections_delete(conn_id: int):
    with db() as conn:
        existing = _get_connection_row(conn, conn_id)
        if existing is None:
            raise HTTPException(
                status_code=404, detail="ai connection not found"
            )
        conn.execute(
            "DELETE FROM ai_connections WHERE id = %s", (conn_id,)
        )
        conn.commit()
    emit_event(
        "ai_connection.deleted",
        connection_id=existing["id"], name=existing["name"],
    )
    return None


@router.get("/api/v1/ai-skills", tags=["ai-skills"])
def api_ai_skills_list():
    with db() as conn:
        rows = conn.execute("SELECT * FROM ai_skills ORDER BY id").fetchall()
    return [skill_out(r) for r in rows]


@router.post("/api/v1/ai-skills", status_code=201, tags=["ai-skills"])
def api_ai_skills_create(payload: SkillIn):
    _validate_skill_markdown(payload.markdown)
    with db() as conn:
        row = conn.execute(
            "INSERT INTO ai_skills(markdown) VALUES (%s) RETURNING *",
            (payload.markdown,),
        ).fetchone()
        conn.commit()
    out = skill_out(row, include_body=True)
    emit_event("ai_skill.created", skill_id=row["id"], name=out["name"])
    return out


@router.get("/api/v1/ai-skills/{skill_id}", tags=["ai-skills"])
def api_ai_skills_get(skill_id: int):
    with db() as conn:
        row = _get_skill_row(conn, skill_id)
    if row is None:
        raise HTTPException(status_code=404, detail="ai skill not found")
    return skill_out(row, include_body=True)


@router.put("/api/v1/ai-skills/{skill_id}", tags=["ai-skills"])
def api_ai_skills_update(skill_id: int, payload: SkillIn):
    _validate_skill_markdown(payload.markdown)
    with db() as conn:
        existing = _get_skill_row(conn, skill_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="ai skill not found")
        row = conn.execute(
            "UPDATE ai_skills SET markdown=%s WHERE id=%s RETURNING *",
            (payload.markdown, skill_id),
        ).fetchone()
        conn.commit()
    out = skill_out(row, include_body=True)
    emit_event("ai_skill.updated", skill_id=row["id"], name=out["name"])
    return out


@router.delete("/api/v1/ai-skills/{skill_id}", status_code=204, tags=["ai-skills"])
def api_ai_skills_delete(skill_id: int):
    with db() as conn:
        existing = _get_skill_row(conn, skill_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="ai skill not found")
        name = skill_out(existing)["name"]
        conn.execute("DELETE FROM ai_skills WHERE id = %s", (skill_id,))
        conn.commit()
    emit_event("ai_skill.deleted", skill_id=skill_id, name=name)
    return None
