# ZHNG（FIRE資産管理）

個人用の資産管理 Web アプリ「FIRE資産管理」です。保有銘柄の状態
（評価額・損益・配当利回り・優待込み利回り等）と銘柄への判断を
一覧・銘柄単位で参照し、判断を記録できます。非上場の一般投資信託は
手入力とCSV取り込みで管理します。あわせて、資産・費用・年間収入の
基礎値の管理、保存した資産・費用・年間収入の組み合わせによる資産推移
グラフ、銘柄ごとの AI 相談（回答と使った文脈を履歴として
残す）も行えます。資産管理全般を扱える
アプリに育てる方針です。

この README は、人と AI エージェントの両方に向けた入口です。
詳細は各ドキュメントへ委譲し、ここには全体像と辿り方だけを置きます。

前提として知っておくこと：

- セルフホスト（Linux + docker compose）で、ローカルネットワーク
  内での運用を前提としています。認証は実装していないため、
  インターネットへ直接公開しないでください。
- リポジトリは意図的に Public です。個人の実データ・秘密情報・
  環境固有の情報（アドレス、ホスト名、ネットワーク構成）は
  含まれていませんし、コミットもしないでください。初期データも
  含まれないため、セットアップ直後は保有データは空の状態から
  始まります。
- 株価は各取引所の株式相場表（日報PDF）から取り込みます
  （東証分は人が手動でダウンロードします）。データごとの
  取得元・遅延・規約上の注意の一覧は
  [docs/data-sources.md](docs/data-sources.md) が正で、取り込みの
  手順は[運用手順書](docs/runbook.md)「株式相場表の取り込み」に
  あります。

## 画面一覧

画面の一覧（画面名・パス）と、画面ごとの目的・表示項目・決定の
正は[画面仕様（docs/screens/）](docs/screens/README.md)です。

## 構成

docker compose の5サービスで構成します。ホストへ公開するポートは
`web` の1つだけ（ホスト側 8080 → コンテナ側 8000）です。

```mermaid
flowchart LR
    browser["ブラウザ"] --> web["web<br/>画面・API・夜間バッチ・AI相談"]
    web --> db[("db<br/>PostgreSQL 18<br/>本体DB＋解析用DB")]
    web --> pdf["pdf-converter<br/>PDF→Markdown変換<br/>（外部アクセスなし）"]
    web --> renderer["page-renderer<br/>動的ページの描画取得"]
    analysis["analysis-index<br/>EDINET／J-Quants の取得と蓄積"] --> db
    web -.-> aimodel["AIモデル接続先<br/>（設定画面で登録）"]
    renderer -.-> webs["外部Webページ<br/>（AI相談の参照）"]
    analysis -.-> edinet["EDINET"]
    analysis -.-> jquants["J-Quants"]
```

| サービス | 役割 |
| --- | --- |
| `web` | 画面（サーバサイド描画）と `/api/v1`、夜間バッチのスケジューラ、株式相場表の取り込み、AI相談と保有株のニュースの実行 |
| `db` | PostgreSQL 18。本体DBと解析用DB `stock_analysis` の2つを持つ。データは named volume に永続化 |
| `pdf-converter` | AI相談で取得した PDF を Markdown へ変換するサイドカー。internal ネットワークのみで外部アクセスせず、ポートも公開しない |
| `page-renderer` | 動的表示ページをヘッドレスブラウザで描画して本文を返すサイドカー。ポートは公開しない |
| `analysis-index` | EDINET 開示書類と J-Quants 財務サマリー・銘柄マスタ・日足株価の取得・蓄積。`web` と同じイメージで command を切り替え、ポートは公開しない。EDINET／J-Quants の API キーはこのサービスだけが持つ |

### 技術スタック

| 領域 | 採用技術 |
| --- | --- |
| 言語・フレームワーク | Python 3.15（`web`）、FastAPI、Jinja2（サーバサイド描画）、Chart.js |
| データベース | PostgreSQL 18、psycopg、Alembic（マイグレーション） |
| 取得・変換 | httpx、BeautifulSoup4、ddgs、trafilatura、MarkItDown（`pdf-converter`、Python 3.14）、Playwright Chromium（`page-renderer`） |
| ログ | 構造化ログ（OpenTelemetry 前提） |
| テスト | pytest、Hypothesis（プロパティベースドテスト）、Playwright（e2e、イベント実行） |
| 実行基盤 | Docker / docker compose |

依存バージョンは `web/requirements.txt` 等でピン留めしています。
設計判断の理由は [ADR（docs/adr/）](docs/adr/README.md) にあります。

## セットアップと実行

前提：Docker と docker compose プラグインが使えること。
手順の正は [運用手順書（docs/runbook.md）](docs/runbook.md) で、
ここでは最小限の入口だけを示します。

```sh
# 1. 環境変数の雛形から .env を作り、DB_PASSWORD を設定する
#    （EDINET_API_KEY / JQUANTS_API_KEY は任意。未設定でも起動し、
#     解析データの取得だけがスキップされる）
cp .env.example .env

# 2. 内部チューニング設定のローカル実効値を既定値の雛形から作る
#    （初回のみ。tuning.local.toml は gitignore 対象で、ローカルで
#     だけ変えた値を保持する。無いと起動前にエラーで止まる）
cp -n web/app/tuning.toml tuning.local.toml

# 3. イメージをビルドする
docker compose build

# 4. 受け取り・出力フォルダを作る（初回のみ）
mkdir -p quotation-inbox debug-traces cache

# 5. db を起動し、起動完了を待って解析用DBを作成する（初回のみ）
docker compose up -d --wait db
docker compose exec db createdb -U stock stock_analysis

# 6. マイグレーションを適用する（起動時には自動適用されない）
docker compose run --rm web alembic upgrade head

# 7. 全サービスを起動する
docker compose up -d
```

起動確認は最小限、次の2点です。

```sh
docker compose ps          # 5サービスが起動していること
curl http://localhost:8080/healthz   # {"ok": true}（DB疎通を含む）
```

ブラウザでは `http://localhost:8080/` を開きます。

このセットアップ手順は、定期メンテナンス（棚卸し系イベント）の
タイミングで現行の compose 構成・`.env.example`・マイグレーション
手順と合っているか見直します（観点は
`.agents/skills/review-checklist/SKILL.md`）。

## ドキュメントへの案内

同じ事実を複数箇所に書かない方針です。知りたいことに応じて、
正の置き場を辿ってください。

| 知りたいこと | 正の置き場 |
| --- | --- |
| 概念モデル・全体像・計算式・設計原則 | [ARCHITECTURE.md](ARCHITECTURE.md) |
| デザインの型（部品目録・用語・トークン） | [DESIGN.md](DESIGN.md) |
| 画面ごとの目的・表示項目・決定 | [docs/screens/](docs/screens/README.md) |
| ドメイン仕様（画面に依らない仕様） | [docs/domain/](docs/domain/README.md) |
| 決定の理由（なぜそう決めたか） | [docs/adr/](docs/adr/README.md) |
| 運用手順（デプロイ・障害時確認など） | [docs/runbook.md](docs/runbook.md) |
| テーブル・列・設定キーの意味 | [docs/data-dictionary.md](docs/data-dictionary.md) |
| データと取得元（遅延・手動取得・規約上の注意） | [docs/data-sources.md](docs/data-sources.md) |
| スキーマそのもの | `web/migrations/`（Alembic） |
| 作業の指針と手順（PR・レビュー・テスト） | [AGENTS.md](AGENTS.md) と `.agents/skills/` |
| Web API の仕様 | 起動中のアプリの `/openapi.json` |
| ライセンスと同梱物の表示 | [LICENSE](LICENSE) と [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) |

## ライセンス

本プロジェクトは GNU Affero General Public License v3 or later
（SPDX: AGPL-3.0-or-later）で公開します。本文は
[LICENSE](LICENSE) にあります。改変版を配布する場合や、
ネットワーク越しに利用者へ提供する場合は、AGPL の条件に従って
対応するソースコードの開示が必要です（商用利用自体は
禁止されません）。

リポジトリに同梱する第三者物（Chart.js、KaTeX、KaTeX フォント）と
依存ライブラリは、それぞれ元のライセンスのままです。同梱物の
表示は [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) に
まとめています。

コントリビューション（Pull Request 等での投稿）は、別途明示
しない限り AGPL-3.0-or-later で提供されるものとして受け付けます。
投稿者は、投稿内容をそのライセンスで提供する権利を持っている
ことを前提とします。
