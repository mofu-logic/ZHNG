# page-renderer（描画取得サイドカー）

Issue #491。動的表示（JS描画）ページの本文を、ヘッドレス
ブラウザ（Playwright Chromium）で描画してから取得する。
web の `web_fetch` が静的抽出で短い結果しか得られなかった
場合のフォールバックとしてだけ呼ばれる。

- 内部API: `GET /healthz`、`POST /render`（JSON `{"url": ...}` →
  `{"text": ..., "title": ...}`）
- ポートは公開しない。web からだけ到達できる構成にする。
  pdf-converter と違い外部サイトへ取得に出るため、internal
  ネットワークには入れない。
- 全リクエスト（リダイレクト・サブリソース含む）に規約禁止
  ドメイン遮断とプライベートIP遮断をかける。禁止ドメインの
  正典は `web/app/core/ai_web_fetch_blocklist.py` で、ここの
  写しと両方を更新すること。
- 取得は直列化する。リソース上限は compose 側で設定する。
