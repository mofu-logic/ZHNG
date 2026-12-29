"""Issue #832: 処理中表示の共通骨格が折り返しと縮みを防ぐ配線。

描画の実測は tests_e2e/test_busy_label_no_wrap_832.py が持ち、
ここでは共通CSSと withBusy の形を固定する。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_button_label_never_wraps():
    css = (ROOT / "web/app/static/app.css").read_text(encoding="utf-8")
    assert "button { white-space: nowrap; }" in css


def test_with_busy_keeps_original_width_as_minimum(client):
    html = client.get("/settings").text
    assert "btn.style.minWidth" in html
