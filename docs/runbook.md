# 運用手順書（runbook）

デプロイ・マイグレーション・夜間バッチ・バックアップと復旧・
SonarQube 解析・障害時の確認手順を置く場所。設計の全体像は
`ARCHITECTURE.md`、決定の理由は `docs/adr/` が正であり、本書は
手順だけを持つ。

前提：

- 作業はデプロイ先ホストのリポジトリ直下で行う。コマンドは
  すべて `docker compose` 経由とする。
- 本書に秘密情報の値は書かない。置き場と扱いだけを書く
  （「秘密情報の置き場」節）。
- サービスの再起動を伴う操作の前に、夜間バッチと AI相談が
  実行中でないかを確認する（データ更新画面・銘柄詳細画面の
  相談履歴・ログ画面）。実行中なら終わるまで待つ。待てない
  場合は、何が中断されるかを利用者に伝えて合意を得てから
  行う。再起動で中断された取得履歴と相談は、次回起動時に
  自動で閉じられる（取得は完了記録、相談は「失敗」確定）。

## 秘密情報の置き場

| 対象 | 置き場 | 扱い |
| --- | --- | --- |
| DBパスワード（`DB_PASSWORD`） | ホスト側リポジトリ直下の `.env` | gitignore 済み。雛形は `.env.example`（実値なし）。compose が `db`／`web`／`analysis-index` へ渡す |
| EDINET APIキー（`EDINET_API_KEY`） | 同じ `.env` | compose が `analysis-index` にだけ渡す。web には渡さない。未設定でもサービスは起動し、取得をスキップして理由をログに残す |
| J-Quants APIキー（`JQUANTS_API_KEY`） | 同じ `.env` | compose が `analysis-index` にだけ渡す。web には渡さない。未設定でもサービスは起動し、取得をスキップして理由をログに残す |
| AIモデル接続の APIキー | 本体DB（設定画面から登録） | 画面・API応答には値を出さない（設定済みかどうかだけ）。ログにも含めない |
| SonarQube 解析用トークン | リポジトリ外の専用ディレクトリの `sonar.env`（権限600） | 解析スクリプト側で渡す。リポジトリには置かない |
| GitHub アクセス用 PAT | 作業環境側の認証情報 | 対象リポジトリ1つ・権限を絞り・有効期限付きを機械的な境界とする |
| 初期投入データ・変換スクリプト | リポジトリ外（gitignore 済みのパス） | 個人の金融データを含むためコミットしない |

## デプロイ

通常のデプロイは次の順で行う。

1. 実行中の夜間バッチ・AI相談が無いことを確認する（前提）。
2. `main` の最新を取り込む。

   ```sh
   git pull
   ```

3. イメージをビルドする。

   ```sh
   docker compose build
   ```

4. マイグレーションを適用する（次節）。
5. 起動する。

   ```sh
   docker compose up -d
   ```

6. 確認する。
   - `docker compose ps` で5サービス（`web`／`db`／
     `pdf-converter`／`page-renderer`／`analysis-index`）が
     起動していること。
   - `/healthz` が `{"ok": true}` を返すこと（DB疎通を含む）。
   - 主要画面（`/`、`/summary`、`/orders-and-stock-events`、
     `/settings`、`/data`）が200を返すこと。
   - `docker compose logs web` に起動直後のエラーが無いこと。

### 内部チューニング値の変更

- ローカルでだけ変える値は、リポジトリ直下の
  `tuning.local.toml`（gitignore 対象）を編集し、`web` と
  `analysis-index` を再作成して反映する。再起動だけでは、
  エディタの置き換え保存でファイルが差し替わった場合に新しい
  内容が見えないことがあるため、再作成で行う。

  ```sh
  docker compose up -d --force-recreate web analysis-index
  ```

- 値は起動時に1回だけ読まれ、欠落・未知キー・不正値は起動時に
  エラーで止まる。反映後は `docker compose ps` と
  `docker compose logs web` で起動エラーの無いことを確認する。
  再作成の前に、実行中の夜間バッチ・AI相談が無いことを確認する
  （前提）。
- 既定値を変える場合は、雛形の `web/app/tuning.toml` を通常の
  PR で編集する。雛形にキーが追加された場合、ローカルファイルに
  そのキーが無いと起動時にエラーになるため、不足分を
  `tuning.local.toml` へ手動で取り込む。
- 秘密情報は `tuning.local.toml` に置かない（キーは `.env` 側）。

### イメージの dev／prod 切り替え

`web`（`analysis-index` と共用）と `pdf-converter` と
`page-renderer` のイメージは
dev／prod の2ターゲットを持つ（ADR 027）。dev は pip 等の調査
道具を含み、prod は実行に不要な pip・setuptools・wheel・
ensurepip を除く。差分は道具の有無だけである。

- 普段の稼働は dev（開発環境を兼ねるため）。既定も dev で、
  デプロイ手順の `docker compose build` は dev をビルドする。
- prod をビルドする場合は `IMAGE_TARGET=prod` を付ける。

  ```sh
  IMAGE_TARGET=prod docker compose build web pdf-converter page-renderer analysis-index
  ```

- 本番相当の確認と脆弱性スキャン（Trivy）は prod イメージに
  対して行う。dev には調査道具が残るため、検出結果は prod の
  実態を表さない。
- prod には pip が無いため、コンテナ内での追加導入や調査は
  dev で行う。

依存関係の更新（Dependabot）は1件ずつ、デプロイ検証を挟んで
マージする。手順の正典は
`.agents/skills/dependabot-updates/SKILL.md`。

### 初回セットアップ時のみ

- `.env` を `.env.example` から作り、`DB_PASSWORD` を設定
  する。`EDINET_API_KEY` と `JQUANTS_API_KEY` は任意で、
  使う場合は `.env` に設定する（未設定でも起動し、取得を
  スキップして理由をログに残す）。
- 内部チューニング設定のローカル実効値を、既定値の雛形から
  作る。`tuning.local.toml` は gitignore 対象で、compose が
  `web` と `analysis-index` へ読み取り専用でマウントする。
  ファイルが無い場合は、bind mount 先にディレクトリを作らず
  起動前にエラーで止まる。既存環境でこの形を初めて取り込む
  場合も、現在の値を変えないため同じコピーを先に行う。

  ```sh
  cp -n web/app/tuning.toml tuning.local.toml
  ```

- compose がマウントする受け取り・出力フォルダを、リポジトリ
  直下に作る。

  ```sh
  mkdir -p quotation-inbox debug-traces cache
  ```

- 解析用DBを作成してから起動する。解析用DBのスキーマは
  `analysis-index` が起動時に冪等に作成し、初期構築
  （過去10年分の走査）も起動時に開始・再開される。`db` の
  起動完了を待ってから作成する。

  ```sh
  docker compose up -d --wait db
  docker compose exec db createdb -U stock stock_analysis
  ```

## マイグレーション

スキーマは Alembic（`web/migrations/`）で管理し、アプリの
起動時には適用しない（ADR 007）。デプロイ時に明示実行する。

```sh
docker compose run --rm web alembic upgrade head
```

- 適用前に、現在のリビジョンを確認できる。

  ```sh
  docker compose run --rm web alembic current
  ```

- スキーマ変更を含むデプロイでは、適用前にバックアップを
  取る（次節）。マイグレーションの downgrade は用意して
  いないものがあり、巻き戻しはバックアップからの復元で
  行う。
- 解析用DBのスキーマは Alembic の対象外で、`analysis-index`
  が起動時に冪等に作成する。手作業は不要。

## 夜間バッチ

- 配当予想・銘柄名・市場・業種の J-Quants 反映は web
  コンテナ内のスケジューラが、毎日01:00 JST（固定）に
  自動実行する。株価は株式相場表の
  取り込みが正で、このバッチでは取得しない。
- J-Quants の蓄積（財務サマリー・銘柄マスタ・日足株価）は
  `analysis-index` が担う。反映が古い場合はまず
  `docker compose logs analysis-index` の `jquants_fins.*` /
  `jquants_master.*` / `jquants_daily_bars.*` イベントで蓄積側を
  確認する。無料枠は12週間遅延のため、開示日から12週間以内の
  修正は反映されないのが正常である。
  - 財務サマリー：無料枠は過去2年・12週間遅延のため、初回は
    境界から新しい日をさかのぼって埋め（進捗を保存し再開可能）、
    以後は毎日01:00 JST に差分だけ取る。状態は
    `jquants_fins.*` イベント（取得日数・蓄積件数・初回埋めの
    残り日数）で見る。
  - 銘柄マスタ：日次で取得する。状態は `jquants_master.*`
    イベント（蓄積件数・基準日）で見る。
  - 日足株価：無料枠は過去2年・12週間遅延のため、初回は境界日
    から2年分をさかのぼって埋める（1回の実行で最大60日分、
    進捗を保存し再開可能で、残りがあれば間隔を置いて継続する。
    失敗した場合は30分後に再試行する）。以後は毎日01:00 JST に
    境界日の1日分の差分を取る。状態は
    `jquants_daily_bars.*` イベント（取得日数・蓄積件数・
    初回埋めの残り日数）で見る。初回埋めはレート制限の共有
    （銘柄マスタ取得と同じ枠）で時間がかかるため、残り日数が
    減っていれば正常である。
- スケジューラ自体が例外で落ちた場合は30分後に1回だけ
  再試行する。個別銘柄の失敗で終わったランは再試行しない。
- EDINET の日次差分は `analysis-index` が毎日01:00 JST に
  別途実行する。本体の夜間バッチとは独立している。

### 失敗・異常時の確認

1. サマリー画面の冒頭の注意文を見る（直近の完了済み
   夜間バッチに失敗がある場合だけ失敗件数とデータ更新画面への
   リンクが出る。通常時は何も表示されない）。
2. データ更新画面（`/data`）でデータ取得結果の表を見る。
   失敗行（エラー文字の色）の未取得内容と最終成功を確認する。
3. ログ画面（`/logs`）で取得の開始・銘柄ごとの失敗・完了の
   記録を、レベルとキーワードで絞り込んで見る。画面で
   追えない場合は `docker compose logs web` を見る。
4. 「実行中」のまま終わらない場合は、まず取得が実際に
   進んでいるか（進捗件数の変化）を確認する。起動時に
   未完了の取得履歴は自動で閉じられるため、滞留が続く
   場合はスケジューラ側の例外をログで確認する。

反映は夜間バッチの自動実行のみで、手動更新の操作は置かない
（Issue #640）。

## 株式相場表の取り込み

株価の終値・四本値・出来高は、各取引所の株式相場表（日報PDF）
から全件取り込む（ADR 020）。名証・福証・札証はアプリが取引日
の朝9時以降に前取引日分を1日1回だけ取得する。土日祝日（年末
年始の固定休業日を含む）には取得せず、前取引日分は次の取引日
の朝に取得する。東証は自動取得せず、
人がダウンロードしたPDFをPC側スクリプトが転送する。

### 東証PDFの転送（初回セットアップ）

鍵交換と scp が通るところまでは、利用者がPC側で実施する。

1. PCでSSH鍵を作る（既にあれば不要）。

   ```powershell
   ssh-keygen -t ed25519
   ```

2. 公開鍵をサーバーの転送先ユーザーへ登録する。

   ```powershell
   type $env:USERPROFILE\.ssh\id_ed25519.pub |
     ssh <ユーザー名>@<サーバー> "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"
   ```

3. サーバー側に受け取りフォルダを作る（リポジトリ直下。
   compose が `quotation-inbox/` を web コンテナへマウントする）。

   ```sh
   mkdir -p ~/stock-app/quotation-inbox
   ```

4. scp が通ることを確認する。

   ```powershell
   scp -i $env:USERPROFILE\.ssh\id_ed25519 <テストファイル> `
     <ユーザー名>@<サーバー>:stock-app/quotation-inbox/
   ```

5. リポジトリの `tools/windows/Watch-StockQuotations.ps1` をPCへ
   置き、冒頭の設定（監視フォルダ、転送先、鍵の場所）を環境に
   合わせて変更する。まず `-Once` で1回だけ走査して転送される
   ことを確認してから、常駐させる。

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\Watch-StockQuotations.ps1 -Once
   powershell -ExecutionPolicy Bypass -File .\Watch-StockQuotations.ps1
   ```

   常駐はタスクスケジューラへの登録（ログオン時に実行）でもよい。
   多重起動は抑止され、2つ目以降（`-Once` を含む）はログを出して
   即終了する。スクリプトは対象PDF（ファイル名 `stq_YYYYMMDD.pdf`
   形式かつ作成ツールが Pentaho Reporting Engine）だけを転送し、
   転送に成功したファイルはローカルから削除する。転送に失敗した
   ファイルは残り、次回の走査で再試行される。旧版の転送済み記録
   （`%USERPROFILE%\.stock-quotations-sent.json`）は使われなくなった
   ので、残っていれば手で削除してよい。

### 日常の運用

- 毎朝、東証の株式相場表PDF（前取引日分）をブラウザで
  ダウンロードする。監視スクリプトが自動で転送し、サーバー側が
  フォルダ監視で取り込む。処理後のファイルは受け取りフォルダの
  `processed/`（成功）か `failed/`（失敗）へ移る。
- 結果はサマリー画面の「株式相場表の取り込み」節で、市場ごとに
  確認する。失敗した市場は理由も同じ節に表示される。
- 名証・福証・札証の取得が失敗した日付は、次の取引日以降に
  1日1回、最大3回まで自動で再試行する（土日祝日には再試行
  しない）。東証の取り込みが失敗した場合は
  `failed/` のファイルを確認し、原因を直してから受け取り
  フォルダ直下へ戻すと再取り込みされる（同じファイルの再取り込み
  は冪等）。
- 取り込みの記録はログ画面で `quotation.imported` /
  `quotation.failed` イベントとして追える。

## バックアップと復旧

定期バックアップの自動化は現時点では無い。スキーマ変更を
含むデプロイの前、PostgreSQL のメジャー更新の前、その他
DB を触る作業の前に、手動で取る。

### バックアップ（手動）

本体DBと解析用DBの両方を、リポジトリ外のファイルへ取る。
ファイル名には日付を付け、リポジトリには置かない。

```sh
docker compose exec -T db pg_dump -U stock stock \
  > <リポジトリ外の保存先>/stock-YYYYMMDD.sql
docker compose exec -T db pg_dump -U stock stock_analysis \
  > <リポジトリ外の保存先>/stock_analysis-YYYYMMDD.sql
```

- `.env` はダンプに含まれない。`.env` 全体（DBパスワード・
  各APIキーを含む）を別途、秘密情報として保全する。
- AIモデル接続の APIキーは本体DB内にあるため、ダンプには
  含まれる。ダンプファイル自体を秘密情報として扱う。

### 復旧

1. 実行中の夜間バッチ・AI相談が無いことを確認し、web と
   `analysis-index` を止める（`db` は止めない）。

   ```sh
   docker compose stop web analysis-index
   ```

2. 対象DBを空にしてからダンプを流し込む。既存データを
   消す操作のため、対象DB名とダンプファイルを取り違えて
   いないか、実行前に必ず確認する。

   ```sh
   docker compose exec -T db psql -U stock -d stock \
     -c 'DROP SCHEMA public CASCADE; CREATE SCHEMA public;'
   docker compose exec -T db psql -U stock -d stock \
     < <リポジトリ外の保存先>/stock-YYYYMMDD.sql
   ```

   解析用DBも同様に `stock_analysis` へ流し込む。解析用DBは
   EDINET から再構築できるため、復旧を急ぐ場合は本体DBを
   先に復旧し、解析用DBは後回しにしてよい（その間、AI相談
   の財務系列ツールは「準備中」として返る）。
3. マイグレーションの状態を確認し、必要なら適用する。

   ```sh
   docker compose run --rm web alembic current
   docker compose run --rm web alembic upgrade head
   ```

4. 起動して確認する（デプロイ節の確認と同じ。加えて、
   保有銘柄一覧とサマリーの件数・合計が復旧前と大きく
   食い違っていないかを見る）。

   ```sh
   docker compose up -d
   ```

### PostgreSQL のメジャー更新

イメージ変更だけでは済まない。ダンプ／リストアで移行し、
新バージョンが実績を残す（例：夜間バッチ1回の完了）までは
独立したバックアップを2系統残す。手順の詳細は
`.agents/skills/dependabot-updates/SKILL.md` が正典である。
バックアップは移行した同じセッションでは消さない。

## ディスク保持方針

開発機のディスクは、定期メンテナンスのたびに手作業で
整理する（自動化は様子を見てから判断する）。空きが
15GB（使用率約75%）を切ったらメンテナンスを待たずに
整理し、空き10GBを切ったら緊急扱いとする。

- DBバックアップ：保存先はリポジトリ外の1か所に
  一本化し、gzip圧縮して残す。残すのは直近2世代と
  月末分1世代で、それより古いものは消す。復旧時は
  展開してから流し込む（`gzip -dc <file> | psql ...`）。
  これはデプロイ直前の切り戻し用控えであり、同じ
  ディスク上にあるためディスク障害への備えには
  ならない。別媒体へのバックアップは別途判断する。
- 作業ツリー：PRマージ時に消すのを原則とし、
  メンテナンス時に「マージ済み・14日以上経過・
  未コミット変更なし」のものを一括削除する。
- Dockerビルドキャッシュ：メンテナンス時に上限2GB
  程度まで刈る（`docker builder prune --max-used-space 2GB`）。
- 未使用ボリューム：メンテナンス時に未使用の匿名
  ボリュームを削除する。本番DBの named volume には
  触らない。稼働中のコンテナが使うボリュームも
  消さない。
- 相場表PDF（処理済み）：当面は全部保持し、年1回
  程度見直す。
- キャッシュ・ログ：メンテナンス時に apt キャッシュを
  消し、ジャーナルは200MB程度に上限を掛ける
  （`journalctl --vacuum-size=200M`）。再生成可能な
  キャッシュは必要に応じて消す。

## SonarQube 解析

- 解析はリポジトリ外の専用ディレクトリにある手動実行
  スクリプト `run-sonar-scan.sh` で行う。週次くらいで、
  定期メンテナンスで実施する。接続先とトークンは
  スクリプト側で渡し、リポジトリには置かない（トークンは
  同じディレクトリの `sonar.env`、権限600）。
- スクリプトは、解析用の専用クローンを最新の `main` に
  そろえ（本体の作業ツリーには触らない）、使い捨ての
  テスト用 PostgreSQL（本番の `db` とは別）に対してテスト
  スイートを実行してカバレッジ（Cobertura XML）を取り込み、
  解析とあわせて送信する。
- テストが失敗した場合、および DB 依存テストのスキップが
  あった場合は、解析を送らずに止まる。その場合はテスト側を
  先に直す。
- 指標が悪化していた場合は、改善の Issue を切る。

## 障害時の確認

まず全体像を掴む。

```sh
docker compose ps
docker compose logs --tail=100 web
```

| 症状 | 確認と対処 |
| --- | --- |
| 画面が開けない | `docker compose ps` で `web` と `db` の状態、`docker compose logs web` の起動エラー、`/healthz` の応答を見る。`db` が unhealthy なら `docker compose logs db` を見る |
| `/healthz` が失敗する | DB疎通を含むため、`db` の状態と `.env` の `DB_PASSWORD` の整合を確認する |
| 夜間バッチが終わらない・失敗する | 「夜間バッチ」節の確認手順（サマリー→データ更新→ログ） |
| AI相談が失敗・中断する | 相談ページの失敗理由とログ画面を見る。接続先エンドポイントと APIキー（設定画面で設定済みか）、タイムアウト設定を確認する。再起動で中断された相談は「失敗」として確定済みであり、必要なら再実行する |
| 財務系列が「準備中」のまま | `docker compose logs analysis-index` で初期構築・抽出ジョブの状態と、EDINET APIキーの設定有無を見る。解析用DBへの接続失敗もここに出る |
| 業績予想（J-Quants）が不足のまま | `docker compose logs analysis-index` で `jquants_fins.*` イベントとJQUANTS_API_KEY の設定有無を見る。無料枠は12週間遅延のため、直近の開示は反映されない。初回埋めの途中でも最新分から使える |
| PDF取得の変換が効かない | `pdf-converter` が停止していても web は動作し、従来経路へフォールバックする。`docker compose ps` とログの `conversion_route` で変換経路を確認する |
| ディスクが逼迫する | named volume（DB）とコンテナログの蓄積を確認する。動作ログの DB 保存分は保持期間設定で自動削除される |

再起動で直す場合も、前提のとおり実行中の夜間バッチ・
AI相談を確認してから行う。原因が分からないまま再起動を
繰り返さず、先にログ（ログ画面と `docker compose logs`）を
残す。

## 定期確認

- GitHub 設定の定期確認は月次で、実施前に利用者へ確認する。
  手順と基準値は
  `.agents/skills/github-settings-baseline/SKILL.md`。
- 依存関係の更新は Dependabot の PR を1件ずつ処理する
  （`.agents/skills/dependabot-updates/SKILL.md`）。
