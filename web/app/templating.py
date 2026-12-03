"""Jinja2 テンプレートの共有インスタンス。

main.py と routes/pages.py の双方が同じ templates を使うため、
生成（Jinja2Templates の生成と register_jinja_filters の適用）を
ここへ切り出す（#78 単位2a）。
"""
import os

from fastapi.templating import Jinja2Templates

from app.formatting import register_jinja_filters

templates = Jinja2Templates(
    directory=os.path.join(os.path.dirname(__file__), "templates")
)
register_jinja_filters(templates.env)
