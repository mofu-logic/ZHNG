"""設定画面（/settings）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.db import db
from app.core.ai_settings import (
    DEFAULT_MAX_TOOL_ROUNDS,
    DEFAULT_TIMEOUT_SECONDS,
    TIMEOUT_SECONDS_MAX,
    TIMEOUT_SECONDS_MIN,
    MAX_TOOL_ROUNDS_MAX,
    MAX_TOOL_ROUNDS_MIN,
    TOP_K_MAX,
    connection_out,
    skill_out,
    request_template_out,
)
from app.core.investment_trusts import list_investment_trusts
from app.core.kpi_cards import build_cards, load_config
from app.routes.pages.dashboard import load_holding_items
from app.services import list_brokers
from app.settings import (
    MAX_BENEFIT_DEADLINE_ALERT_DAYS,
    MAX_LOG_RETENTION_DAYS,
    get_settings,
    settings_full_view,
)
from app.templating import templates

router = APIRouter()


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, tab: str | None = None):
    with db() as conn:
        view = settings_full_view(conn)
        # タブ状態はURLクエリに持つ。既定は一般で、不正値も一般に倒す。
        view["settings_tab"] = (
            tab if tab in ("ai", "system") else "general")
        view["brokers"] = list_brokers(conn)
        # KPIカード表の補足は保有銘柄一覧のカードと同じ組み立て
        # （core.kpi_cards）から出す。一般タブでだけ組み立てる。
        if view["settings_tab"] == "general":
            kpi_config = load_config(conn)
            all_items, _price_at = load_holding_items(conn, {}, "", "")
            kpi_cards, _notes = build_cards(
                all_items, list_investment_trusts(conn),
                get_settings(conn), kpi_config)
            view["kpi_cards"] = kpi_cards
            view["kpi_columns"] = kpi_config["columns"]
            view["kpi_visible_count"] = sum(
                1 for c in kpi_cards if c["visible"])
        view["ai_connections"] = [
            connection_out(r)
            for r in conn.execute(
                "SELECT * FROM ai_connections ORDER BY sort_order, id"
            ).fetchall()
        ]
        view["ai_skills"] = [
            skill_out(r)
            for r in conn.execute(
                "SELECT * FROM ai_skills ORDER BY id"
            ).fetchall()
        ]
        view["ai_request_templates"] = [
            request_template_out(r)
            for r in conn.execute(
                "SELECT * FROM ai_request_templates ORDER BY id"
            ).fetchall()
        ]
        # top_k 入力欄の上限表示は検証と同じ定数を引く（固定文言に
        # しない）。
        view["top_k_max"] = TOP_K_MAX
        # ベース指示の既定文と往復上限の既定・範囲も、検証・実行と
        # 同じ定数を引く（固定文言にしない、Issue #424）。
        view["max_tool_rounds_default"] = DEFAULT_MAX_TOOL_ROUNDS
        view["max_tool_rounds_min"] = MAX_TOOL_ROUNDS_MIN
        view["max_tool_rounds_max"] = MAX_TOOL_ROUNDS_MAX
        # タイムアウトの既定・範囲も検証と同じ定数を引く。
        view["timeout_default"] = DEFAULT_TIMEOUT_SECONDS
        view["timeout_min"] = TIMEOUT_SECONDS_MIN
        view["timeout_max"] = TIMEOUT_SECONDS_MAX
        # 日数設定の入力上限も検証と同じ定数を引く。
        view["log_retention_days_max"] = MAX_LOG_RETENTION_DAYS
        view["benefit_deadline_alert_days_max"] = (
            MAX_BENEFIT_DEADLINE_ALERT_DAYS)
    return templates.TemplateResponse(request, "settings.html", view)
