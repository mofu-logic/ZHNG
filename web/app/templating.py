"""Jinja2 テンプレートの共有インスタンス。

main.py と routes/pages.py の双方が同じ templates を使うため、
生成（Jinja2Templates の生成と register_jinja_filters の適用）を
ここへ切り出す（#78 単位2a）。

全画面共通の表示設定（操作結果ダイアログを表示しない、#920）は
context processor で base.html へ渡す。画面ごとに context へ
足す形にしない（足し忘れた画面だけ設定が効かなくなるため）。
"""
import os

from fastapi.templating import Jinja2Templates

from app.db import db
from app.formatting import register_jinja_filters
from app.settings import hide_result_dialog_enabled


def _common_context(request):
    # API の断片描画など画面以外では読まない。
    if request.url.path.startswith("/api/"):
        return {}
    with db() as conn:
        enabled = hide_result_dialog_enabled(conn)
    return {"hide_result_dialog": enabled}


templates = Jinja2Templates(
    directory=os.path.join(os.path.dirname(__file__), "templates"),
    context_processors=[_common_context],
)
register_jinja_filters(templates.env)
