"""AI相談 web_fetch の PDF 判定と変換サイドカー呼び出し（Issue #412）。

PDF の取得そのもの（URL取得と SSRF 対策）は ai_tools 側の既存経路が
行い、ここでは取得済みバイト列を変換専用サイドカーへ渡して
Markdown を受け取るだけである。サイドカーは外部アクセスしない
構成（compose の internal ネットワークのみ）で動くため、ここから
渡すのはバイト列だけで、URL は渡さない。

接続先は環境変数 PDF_CONVERTER_URL で差し替えられる。未設定時は
compose のサービス名を指す既定値を使う。サイドカーが停止して
いる・失敗する・空結果の場合は例外を送出し、呼び出し側
（ai_tools）が従来経路（trafilatura）へフォールバックする。
"""
import os
from urllib.parse import urlparse

import httpx

from app.tuning import TUNING

DEFAULT_CONVERTER_URL = "http://pdf-converter:8000"
# 変換は取得より長くかかりうるため、別に上限を持つ。
# 相談全体のタイムアウト（接続ごとに設定）の内側である。
# 値は tuning.toml が正（Issue #740）。
CONVERTER_TIMEOUT_SECONDS = TUNING.pdf_converter.timeout_seconds

# ログ属性 conversion_route の値。変換経路の判別に使う。
ROUTE_PDF_SIDECAR = "pdf_sidecar"
ROUTE_PDF_FALLBACK = "pdf_fallback_trafilatura"
ROUTE_TRAFILATURA = "trafilatura"
ROUTE_DEDUPED = "deduped"


def is_pdf_response(url, content_type, content):
    """取得結果が PDF かを判定する。

    基本は Content-Type（application/pdf）と URL の拡張子
    （.pdf、クエリやフラグメントは除く）で判定する。どちらも
    PDF を示さない配信（octet-stream 等）でも取りこぼさない
    よう、先頭のマジックバイト（%PDF-）も判定に加える。
    """
    media_type = (content_type or "").split(";")[0].strip().lower()
    if media_type == "application/pdf":
        return True
    if urlparse(str(url)).path.lower().endswith(".pdf"):
        return True
    return bool(content) and content[:5] == b"%PDF-"


def convert_pdf_via_sidecar(content):
    """取得済み PDF バイト列をサイドカーで Markdown へ変換する。

    失敗・タイムアウト・空結果では例外を送出する（呼び出し側で
    フォールバックする）。引数はバイト列のみで、URL は渡さない。
    """
    base_url = os.environ.get(
        "PDF_CONVERTER_URL", DEFAULT_CONVERTER_URL).rstrip("/")
    # trust_env=False: 内部サービス宛の呼び出しを環境の proxy 設定
    # （HTTP_PROXY 等）に従わせない。従うと PDF バイト列が proxy へ
    # 送られ、内部経路を外れてしまう。
    with httpx.Client(timeout=CONVERTER_TIMEOUT_SECONDS,
                      trust_env=False) as client:
        response = client.post(
            f"{base_url}/convert", content=content,
            headers={"Content-Type": "application/pdf"})
    if response.status_code != 200:
        raise RuntimeError(
            "PDF変換サイドカーがエラーを返しました: "
            f"HTTP {response.status_code}")
    markdown = response.text
    if not markdown.strip():
        raise RuntimeError("PDF変換サイドカーの変換結果が空でした")
    return markdown
