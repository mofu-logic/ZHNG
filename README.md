# ZHNG（株式ポートフォリオ）

個人用の株式ポートフォリオ管理 Web アプリです。保有銘柄の状態
（評価額・損益・配当利回り・優待込み利回り等）と銘柄への判断を
一覧・銘柄単位で参照し、判断を記録できます。非上場の一般投資信託は
手入力とCSV取り込みで管理します。あわせて、資産・費用の
基礎値の管理や、銘柄ごとの AI 相談（回答と使った文脈を履歴として
残す）も行えます。将来は株式専用ではなく資産管理全般を扱える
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
- 株価（終値・四本値・出来高）は各取引所の株式相場表（日報PDF）
  から取り込みます。東証分は人がダウンロードしたPDFをPC側
  スクリプト（`tools/windows/Watch-StockQuotations.ps1`）が
  転送し、名証・福証・札証分は1日1回取得します。配当予想・
  市場・業種の取得元は
  J-Quants（無料枠は12週間遅延）から蓄積し、銘柄名はEDINET蓄積の
  発行者提出の最新の提出者名（法人格除去）を正として、引けない
  銘柄だけJ-Quants銘柄マスタや相場表由来マスタで補います。
  PBR・自己資本比率・時価総額・ROEはEDINET財務系列の直近年度と最新終値から
  一般的な定義で計算します。J-Quantsに無い銘柄の
  市場・業種は相場表由来マスタで埋め、夜間バッチ
  （毎日01:00 JST固定）で反映します。データと取得元の一覧は
  [docs/data-sources.md](docs/data-sources.md) にあります。新規登録時の
  市場・業種の銘柄コード解決は登録済み銘柄・J-Quants銘柄マスタ・
  相場表由来マスタの優先順位で、銘柄名はEDINET提出者名を
  正とします（名証・福証・札証
  のみの銘柄や上場直後の銘柄も登録できます）。手順は
  [運用手順書](docs/runbook.md)「株式相場表の取り込み」を
  参照してください。

## 画面一覧

画面ごとの目的・表示項目・決定の正は
[画面仕様（docs/screens/）](docs/screens/README.md) です。
ここでは一覧とリンクだけを示します。

| 画面 | パス | 画面仕様 |
| --- | --- | --- |
| サマリー | `/summary` | [summary.md](docs/screens/summary.md) |
| 保有銘柄一覧 | `/` | [holdings.md](docs/screens/holdings.md) |
| 銘柄詳細 | `/stocks/{銘柄コード}` | [stock-detail.md](docs/screens/stock-detail.md) |
| 注文と株式イベント | `/orders-and-stock-events` | [transactions.md](docs/screens/transactions.md) |
| 配当・優待マスタ | `/master` | [master.md](docs/screens/master.md) |
| 優待メモ | `/benefit-memos` | [benefit-memos.md](docs/screens/benefit-memos.md) |
| 購入候補 | `/candidates` | [candidates.md](docs/screens/candidates.md) |
| AIスクリーニング | `/ai-screening` | [ai-screening.md](docs/screens/ai-screening.md) |
| 資産 | `/assets` | [assets.md](docs/screens/assets.md) |
| 費用 | `/expenses` | [expenses.md](docs/screens/expenses.md) |
| 設定 | `/settings` | [settings.md](docs/screens/settings.md) |
| データ更新 | `/data` | [data-update.md](docs/screens/data-update.md) |
| ログ | `/logs` | [logs.md](docs/screens/logs.md) |
| AI相談ページ | `/consultations/{相談ID}` | [ai-consultation.md](docs/screens/ai-consultation.md) |
| 部品見本 | `/component-catalog` | [component-catalog.md](docs/screens/component-catalog.md) |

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

# 2. イメージをビルドする
docker compose build

# 3. 受け取り・出力フォルダを作る（初回のみ）
mkdir -p quotation-inbox debug-traces cache

# 4. db を起動し、起動完了を待って解析用DBを作成する（初回のみ）
docker compose up -d --wait db
docker compose exec db createdb -U stock stock_analysis

# 5. マイグレーションを適用する（起動時には自動適用されない）
docker compose run --rm web alembic upgrade head

# 6. 全サービスを起動する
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

## 開発と運用の入口

- 作業の指針（人間・AI 共通）：[AGENTS.md](AGENTS.md)
- 変更の進め方：小さな PR 単位で進めます。手順は
  [.agents/skills/pr-pipeline/SKILL.md](.agents/skills/pr-pipeline/SKILL.md)、
  レビュー観点は
  [.agents/skills/review-checklist/SKILL.md](.agents/skills/review-checklist/SKILL.md)、
  テスト実行は
  [.agents/skills/run-tests/SKILL.md](.agents/skills/run-tests/SKILL.md)
  が正典です。CI は分岐カバレッジ 95% 未満を失敗とします。
- デプロイ・マイグレーション・夜間バッチ・バックアップと復旧・
  障害時の確認：[運用手順書（docs/runbook.md）](docs/runbook.md)
- Web API の仕様の正は、起動中のアプリの `/openapi.json` です。

## ドキュメントへの案内

同じ事実を複数箇所に書かない方針です。知りたいことに応じて、
正の置き場を辿ってください。

| 知りたいこと | 正の置き場 |
| --- | --- |
| 概念モデル・全体像・計算式・設計原則 | [ARCHITECTURE.md](ARCHITECTURE.md) |
| デザインの型（部品目録・用語・トークン） | [DESIGN.md](DESIGN.md) |
| 画面ごとの目的・表示項目・決定 | [docs/screens/](docs/screens/README.md) |
| 決定の理由（なぜそう決めたか） | [docs/adr/](docs/adr/README.md) |
| 運用手順（デプロイ・障害時確認など） | [docs/runbook.md](docs/runbook.md) |
| テーブル・列・設定キーの意味 | [docs/data-dictionary.md](docs/data-dictionary.md) |
| データと取得元（遅延・手動取得・規約上の注意） | [docs/data-sources.md](docs/data-sources.md) |
| スキーマそのもの | `web/migrations/`（Alembic） |
| 作業の指針と手順（PR・レビュー・テスト） | [AGENTS.md](AGENTS.md) と `.agents/skills/` |
