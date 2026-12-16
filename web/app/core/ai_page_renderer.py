"""AI相談 web_fetch の描画取得サイドカー呼び出し（Issue #491）。

動的表示（JS描画）ページは静的HTMLの抽出では一覧本文が取れない
ため、静的抽出が短い場合に限り、ヘッドレスブラウザで描画後の
本文を取得するサイドカー（page-renderer）へフォールバックする。

別ツールにせず web_fetch のフォールバックとした理由: 取得経路の
判断はアプリ側で決めるもので、モデルに選ばせると往復が増え、
判断のばらつきも生まれるため（Issue #491）。

接続先は環境変数 PAGE_RENDERER_URL。未設定時は無効（描画取得を
行わない）。テスト・開発環境で意図しない外部取得を出さないため、
既定値では有効化しない。サイドカー停止・失敗・空結果は例外とし、
呼び出し側（ai_tools）が静的抽出結果を保持する。

URLの検証（規約禁止ドメイン・SSRF）は呼び出し側が取得前に行い、
サイドカー側でも全リクエスト（リダイレクト・サブリソース含む）
に同等の検証をかける。
"""
import os

import httpx

# 描画は静的取得（30秒）より長くかかりうるため別に上限を持つ。
RENDERER_TIMEOUT_SECONDS = 45
# 静的抽出がこの字数未満なら描画取得を試す。動的表示のIR一覧は
# ナビゲーション等の数百字しか取れない実測（Issue #491）に基づく。
RENDER_THRESHOLD_CHARS = 1000

ROUTE_RENDERED = "rendered"


def renderer_enabled():
    """描画取得が有効か（接続先が設定されているか）。"""
    return bool(os.environ.get("PAGE_RENDERER_URL"))


def needs_render(text):
    """静的抽出結果が描画取得を試すべき短さか。"""
    return len(text or "") < RENDER_THRESHOLD_CHARS


def render_page_via_sidecar(url):
    """サイドカーで描画後の (本文, タイトル) を取得する。

    無効時・失敗時・空結果では例外を送出する（呼び出し側で
    静的抽出結果へフォールバックする）。
    """
    base_url = os.environ.get("PAGE_RENDERER_URL", "").rstrip("/")
    if not base_url:
        raise RuntimeError("描画取得サイドカーが設定されていません")
    # trust_env=False: 内部サービス宛を proxy 設定に従わせない
    # （ai_pdf_sidecar と同じ理由）。
    with httpx.Client(timeout=RENDERER_TIMEOUT_SECONDS,
                      trust_env=False) as client:
        response = client.post(f"{base_url}/render", json={"url": str(url)})
    if response.status_code != 200:
        raise RuntimeError(
            "描画取得サイドカーがエラーを返しました: "
            f"HTTP {response.status_code}")
    payload = response.json()
    text = payload.get("text") or ""
    if not text.strip():
        raise RuntimeError("描画取得サイドカーの結果が空でした")
    return text, payload.get("title") or ""
