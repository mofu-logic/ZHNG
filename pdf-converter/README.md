# pdf-converter（PDF変換サイドカー）

AI相談の `web_fetch` で取得した PDF を Markdown へ変換する
専用コンテナ（Issue #412）。判断の記録は
`docs/adr/010-pdf-sidecar.md`、画面仕様は
`docs/screens/ai-consultation.md` の「PDF取得の変換」を参照。

## 役割と境界

- 取得済み PDF バイト列を受け取り、MarkItDown [pdf] で
  Markdown へ変換して返すだけである。URL の取得は行わない
  （取得と SSRF 対策はアプリ側の責務）。
- compose の internal ネットワークにだけ参加し、ポートを
  公開しない。外部アクセスは構成上できない。
- 依存は MarkItDown [pdf] のみ（`requirements.txt` で
  `==0.1.*` とピン留め）。サーバは標準ライブラリだけで実装し、
  非 root ユーザーで動く。変換は直列化し、メモリ・CPU・
  プロセス数の上限は compose 側で付ける。
- MarkItDown の対応 Python が web より古い範囲に限られるため、
  Python 3.12 系のイメージで動かす。

## 内部API

- `GET /healthz` — 生存確認。`{"status": "ok"}` を返す。
- `POST /convert` — 本文に PDF バイト列（上限 32 MiB）を受け
  取り、`text/markdown; charset=utf-8` で変換結果を返す。
  空・上限超過・非PDF・変換不能・空結果はエラー応答とし、
  アプリ側は従来経路（trafilatura）へフォールバックする。
  変換は PdfConverter のみで行い、HTML等の汎用変換はしない
  （非PDFは先頭付近の `%PDF-` 検証でも弾く）。変換失敗の理由
  （例外の型）はサーバのログに残す。本文はログに含めない。

接続先は web 側の環境変数 `PDF_CONVERTER_URL` で渡す
（compose では `http://pdf-converter:8000`）。

## テレメトリ

導入時に確認した結果と対処:

- MarkItDown 本体にテレメトリ送信は無い（パッケージ内 grep と
  公式 README で確認）。Azure 系コンバータの User-Agent 文字列
  のみで、該当 extra は導入しておらず、プラグインも無効化
  している。
- 依存 magika が使う onnxruntime は、公式ビルドではテレメトリ
  が既定で有効である（同梱 `Privacy.md` で確認。実機でも
  デバイスID永続化の警告を確認した）。公式の無効化手段である
  `ORT_DISABLE_TELEMETRY=1` を Dockerfile の `ENV` と
  `server.py`（初期化前）の両方で設定し、警告が出ないことを
  確認した。
- あわせて internal ネットワークにより、外部送信そのものも
  機械的に遮断される。
