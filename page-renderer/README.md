# page-renderer（描画取得サイドカー）

Issue #491。動的表示（JS描画）ページの本文を、ヘッドレス
ブラウザ（Playwright Chromium）で描画してから取得する。
web の `web_fetch` が静的抽出で短い結果しか得られなかった
場合のフォールバックとしてだけ呼ばれる。

- 内部API: `GET /healthz`、`POST /render`（JSON
  `{"url": ..., "user_agent": ...}` →
  `{"text": ..., "title": ..., "links": [{"text": ..., "url": ...}]}`）。
  User-Agent の正は web 側のチューニング設定（実効値は
  `tuning.local.toml`、既定値の雛形は `web/app/tuning.toml` の
  `[page_renderer] user_agent`）で、リクエストで受け取り
  ブラウザコンテキストに設定する。欠落・不正な値はエラーにし、
  ブラウザ既定値では動かさない（Issue #748）
- `links` は描画後のページ内アンカー一覧（Issue #359）。
  一覧から発表資料（PDF等）へたどるための候補で、どのリンクを
  開くかの判断はモデルに任せる。最大100件、テキスト200字、
  URL 1024字まで。URL重複は除去し、自ページ・ページ内
  アンカー、http/https 以外、認証情報付きURL、規約禁止
  ドメイン、非公開IPリテラルのリンクは出さない。リンク自体は
  取得しない。web 側でも同じ条件で再検証してから、本文末尾の
  付記としてモデルへ渡す。
- ポートは公開しない。web からだけ到達できる構成にする。
  pdf-converter と違い外部サイトへ取得に出るため、internal
  ネットワークには入れない。
- 全リクエスト（リダイレクト・サブリソース含む）に規約禁止
  ドメイン遮断とプライベートIP遮断をかける。禁止ドメインの
  正典は `web/app/core/ai_web_fetch_blocklist.py` で、ここの
  写しと両方を更新すること。リンク一覧の上限も web 側
  （`web/app/core/ai_page_renderer.py`）と両方を更新すること
  （一致はテストで担保する）。
- 取得は直列化する。リソース上限は compose 側で設定する。
