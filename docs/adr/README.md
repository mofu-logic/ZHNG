# ADR（Architecture Decision Record）

このディレクトリは、後から理由を聞かれそうな決定と、覆しにくい
決定の記録を置く場所です。「なぜそう決めたのか」を、コードや
設定とは別に、決定した時点の背景とともに残します。

- 書き方は [adr-authoring.md](adr-authoring.md) の規約に従うこと。
- 新しい ADR は [000-format.md](000-format.md) の雛形から作ること。
- ステータスが変わったら、この一覧も追従させること
  （adr-authoring.md の E-1）。

## 一覧

| 番号 | タイトル | ステータス | 日付 | 備考 |
| --- | --- | --- | --- | --- |
| 001 | [配当は自動取得の値を唯一の正とする](001-dividend-auto-only.md) | Accepted | 2026-11-26 | 保存・表示の流れは ADR 029 で置き換え（部分） |
| 002 | [PostgreSQL は 19 ではなく 18 を採用する](002-postgresql-18.md) | Accepted | 2026-11-26 |  |
| 003 | [テストカバレッジの合格線は分岐カバレッジ 95% とする](003-coverage-gate-95.md) | Accepted | 2026-11-26 |  |
| 004 | [Playwright の e2e テストは CI に入れずイベント実行とする](004-playwright-e2e-event-only.md) | Accepted | 2026-11-28 |  |
| 005 | [口座区分が空の売買履歴は「保有に連動しない履歴」とする](005-empty-account-type-means-unlinked.md) | Accepted | 2026-11-28 |  |
| 006 | [保有の正をイベント列とし、保有を導出結果とする](006-holdings-derived-from-events.md) | Accepted | 2026-11-30 |  |
| 007 | [スキーマ管理を Alembic へ移行し、適用はデプロイ時に明示実行する](007-alembic-schema-migrations.md) | Accepted | 2026-12-04 |  |
| 008 | [絞り込み・検索・並べ替えはサーバ側で行い、部分更新で差し替える](008-server-side-filter-search-sort.md) | Accepted | 2026-12-05 |  |
| 009 | [AI相談のツールはアプリが標準 tools 形式で提供する](009-ai-builtin-tools.md) | Accepted | 2026-12-10 |  |
| 010 | [PDF変換は外部アクセスしない専用サイドカーに分離する](010-pdf-sidecar.md) | Accepted | 2026-12-11 |  |
| 011 | [EDINET解析基盤は別サービスと解析用DBに分離する](011-edinet-analysis-service.md) | Accepted | 2026-12-11 |  |
| 012 | [AI相談の実行は接続ごとに計画・収集・計算・執筆の段階へ分けられるようにする](012-ai-phased-consultation.md) | Superseded | 2026-12-14 | ADR 015 により置き換え |
| 013 | [AI相談の system はアプリ固定とし、フェーズごとに組み替える](013-ai-fixed-system.md) | Accepted | 2026-12-15 | Decision 項 2 は ADR 015 で置き換え（部分） |
| 014 | [AI相談の段階分離から計画フェーズを外し、収集・計算・執筆とする](014-ai-phased-consultation-without-planning.md) | Superseded | 2026-12-15 | ADR 015 により置き換え |
| 015 | [AI相談のフェーズ分離を廃止し、単一フローに統一する](015-remove-ai-phase-separation.md) | Accepted | 2026-12-15 |  |
| 016 | [J-Quants予想は解析コンテナに蓄積し、コンテナを analysis-index に改名する](016-jquants-forecast-accumulation.md) | Accepted | 2026-12-16 | Decision 項 2 の配当予想部分は ADR 021 で置き換え（部分）。配当予想の正の切替時期は ADR 021 で決定 |
| 017 | [動的表示ページの描画取得は専用サイドカーに分離し、web_fetchのフォールバックにする](017-page-renderer-sidecar.md) | Accepted | 2026-12-16 |  |
| 018 | [資産は事実として共通に持ち、FIREケースは作成時に時点の値を取り込んで固定する](018-assets-common.md) | Accepted | 2026-12-17 | Decision 項 2 は ADR 045 の参照方式で置き換え（部分）。Decision 項 3 の公的年金の単位は ADR 046 で置き換え（部分） |
| 019 | [費用の基礎値は共通に持ち、FIREケースは上昇率と年次上書きを持つ](019-expenses-common.md) | Accepted | 2026-12-17 | 「決定しないこと」のケース作成時の固定は ADR 045 の参照方式で決定 |
| 020 | [株価の終値は株式相場表から取り込み、東証は手動取得＋フォルダ監視とする](020-quotation-import.md) | Accepted | 2026-12-18 | 取得元の整理は ADR 021・023 で決定（PER を除く）。夜間バッチ廃止時期は ADR 021・023 で実質解消 |
| 021 | [配当予想・銘柄名・市場・業種はJ-Quantsに統一し、銘柄ごとのYahoo取得を廃止する](021-jquants-unify.md) | Accepted | 2026-12-18 | Decision 項 1 の保存先の一部は ADR 029、項 2 の銘柄名の正は ADR 033、項 3 の一部は ADR 024・025、項 4 の一部は ADR 023、項 5 は ADR 022 で置き換え（部分）。日経平均は ADR 023、PBR 等の代替取得元は ADR 022 で決定 |
| 022 | [PBR・自己資本比率・時価総額・ROEはJ-Quants財務サマリーから反映する](022-jquants-indicators.md) | Superseded | 2026-12-18 | ADR 032 により置き換え。AI相談文脈との定義統一は ADR 031 で決定 |
| 023 | [日経平均の表示・取得を削除し、開始拒否を廃止する](023-remove-nikkei.md) | Accepted | 2026-12-18 |  |
| 024 | [相場表由来マスタを保持し、J-Quantsに無い銘柄の市場・業種を埋める](024-quotation-master.md) | Accepted | 2026-12-18 | 新規登録解決への利用は ADR 025 で決定。Decision 項 2 の一部は取り込み時反映の現行仕様で置き換え（部分）。既存銘柄名の正式名化は ADR 033 で決定。Decision 項 3 の業種部分は ADR 036 で置き換え（部分） |
| 025 | [新規登録の銘柄コード解決は既存・J-Quants・相場表由来の優先順位とし、正式名はEDINET提出者名で寄せる](025-stock-resolve.md) | Accepted | 2026-12-18 | Decision 項 1 の銘柄名の優先順位と項 2 は ADR 033 で置き換え（部分）。既存銘柄名の正式名化も ADR 033 で決定。Decision 項 3 の業種部分は ADR 036 で置き換え（部分） |
| 026 | [J-Quants日足株価を全銘柄で蓄積し、過去株価の補完とする](026-jquants-daily-bars.md) | Accepted | 2026-12-19 |  |
| 027 | [イメージは dev／prod の2ターゲットとし、prod から実行に不要な道具を除く](027-dev-prod-images.md) | Accepted | 2026-12-20 |  |
| 028 | [現在値の正を日次スナップショットの直近の終値に一本化する](028-current-price-from-snapshots.md) | Accepted | 2026-12-20 |  |
| 029 | [配当予想の表示元を「最新開示の配当予想」に一元化する](029-dividend-forecast-source.md) | Accepted | 2026-12-20 | Decision 項3（マスタに残る役割）は ADR 049 で置き換え（部分） |
| 030 | [方針は銘柄に対して1つとし、正を stock_judgments.policy に一元化する](030-policy-per-stock.md) | Accepted | 2026-12-20 |  |
| 031 | [AI相談文脈のPBR・自己資本比率・時価総額・ROEは日次スナップショット保存値を使う](031-ai-context-saved-indicators.md) | Accepted | 2026-12-20 | Decision 項 1 の出典・遅延部分は ADR 032 で置き換え（部分） |
| 032 | [PBR・自己資本比率・時価総額・ROEはEDINET財務系列から一般的な定義で計算する](032-edinet-indicators.md) | Accepted | 2026-12-21 |  |
| 033 | [銘柄名はEDINET最新提出者名を正とし、引けない銘柄だけJ-Quants等で補う](033-edinet-stock-name.md) | Accepted | 2026-12-22 | Decision 項 1 の対象書類種別の範囲は ADR 034 で置き換え（部分） |
| 034 | [EDINET提出者名の対象書類種別を発行者本人の提出19種別へ広げる](034-edinet-issuer-doc-types.md) | Accepted | 2026-12-22 |  |
| 035 | [投資信託は自動取得せず手入力とCSV取り込みで管理する](035-investment-trusts-manual.md) | Accepted | 2026-12-22 |  |
| 036 | [ETF系カテゴリの業種を「ETF」とし、業種別グラフに固定枠を持たせる](036-etf-industry.md) | Accepted | 2026-12-22 | ADR 024・025 の Decision 項 3 の業種部分を置き換え（部分） |
| 037 | [内部チューニング値は設定ファイルに一元化し、設定画面には出さない](037-internal-tuning-config.md) | Accepted | 2026-12-25 | Decision 項 3 の描画取得 User-Agent 部分は ADR 038、Decision 項 1・2 の実効値の置き場と反映方法は ADR 039 で置き換え（部分） |
| 038 | [取得のUser-Agentはチューニング設定に置き、描画取得へも効かせる](038-user-agent-tuning.md) | Accepted | 2026-12-25 |  |
| 039 | [内部チューニング設定の実効値はローカルファイルをマウントして保持する](039-tuning-local-mount.md) | Accepted | 2026-12-25 | ADR 037 の Decision 項 1・2 の実効値の置き場と反映方法を置き換え（部分） |
| 040 | [企業IRから拾った配当予想は、まず記録だけして表示・計算に使わない](040-ir-dividend-record.md) | Accepted | 2026-12-27 | Decision 項 2・項 3 の一部は ADR 041 で置き換え（部分） |
| 041 | [企業IRから拾った配当予想の記録は対象期間ごとに分け、未定を区別する](041-ir-dividend-periods.md) | Accepted | 2026-12-27 | ADR 040 の Decision 項 2・項 3 の一部を置き換え（部分） |
| 042 | [任意の資産状態は名前付きの複製として保存し、現在の資産の正は1つに保つ](042-saved-asset-states.md) | Accepted | 2026-12-29 |  |
| 043 | [費用は分類ごとに名前付きの複製として保存し、現在の費用の正は1つに保つ](043-saved-expense-states.md) | Accepted | 2026-12-29 | 「決定しないこと」のグラフ側の扱いは ADR 045 で決定 |
| 044 | [AI相談の共通指示は system に置き、ツール往復の上限は通常フェーズ分だけ伝える](044-ai-common-instruction.md) | Accepted | 2026-12-29 |  |
| 045 | [資産推移の組み合わせは保存済みへの参照と前提を持ち、内容は複製しない](045-asset-trend-combinations.md) | Accepted | 2026-12-29 | ADR 043 の「決定しないこと」のグラフ側の選び方と保存済みを直したときの扱いを決定。Decision 項 5 の公的年金収入の計算詳細は ADR 048 で決定（部分） |
| 046 | [公的年金の受給見込額は円／月で持ち、試算では12倍して年間収入とする](046-public-pension-monthly.md) | Accepted | 2026-12-30 | ADR 018 の Decision 項 3 の単位を置き換え（部分）。Decision 項 3 の繰上げ・繰下げ調整を掛けない点は ADR 048 で置き換え（部分）。「決定しないこと」の繰上げ・繰下げ調整は ADR 048 で決定 |
| 047 | [ライセンスは AGPL-3.0-or-later とし、同梱第三者物は元のライセンスのまま表示する](047-license-agpl.md) | Accepted | 2026-12-30 |  |
| 048 | [公的年金の試算では繰上げ・繰下げ調整（月当たり）を掛けた額を年間収入とする](048-public-pension-adjustment.md) | Accepted | 2026-12-30 | ADR 046 の Decision 項 3 の調整を掛けない点と「決定しないこと」の繰上げ・繰下げ調整、ADR 045 の Decision 項 5 の公的年金収入の計算詳細を決定（部分） |
| 049 | [保有・購入候補の取り出しを共通Viewに寄せ、配当・優待マスタ画面を削除する](049-stock-list-common-view.md) | Accepted | 2026-12-31 | Decision 項 3 の表示モード部分は ADR 055 で置き換え（部分） |
| 050 | [発行者提出の別書類種別は書類CSVの全行を書類単位で蓄積する](050-edinet-issuer-documents.md) | Accepted | 2027-01-01 | 「決定しないこと」の第三者提出分は ADR 051 で決定 |
| 051 | [第三者提出の書類種別は対象会社のEDINETコードで対応付けて蓄積する](051-edinet-third-party-documents.md) | Accepted | 2027-01-01 |  |
| 052 | [資産の推移は株式を再構成し、投資信託は合計の日次記録から描く](052-asset-history-daily-records.md) | Accepted | 2027-01-01 |  |
| 053 | [蓄積データのAI供給は常時文脈と必要時取得に分け、定性情報は相談で全項目を上限付きで渡す](053-ai-supply-scope.md) | Accepted | 2027-01-01 |  |
| 054 | [年間収入は資産とは独立に持ち、配当・分配金の上昇率は画面ごとに分ける](054-annual-income.md) | Accepted | 2027-01-02 | ADR 045 の「決定しないこと」の年間収入を決定。Decision 項5の「保存しない」部分は ADR 056 で置き換え（部分） |
| 055 | [保有銘柄一覧と購入候補を「銘柄一覧」の4モードに統合する](055-stock-list-modes.md) | Accepted | 2027-01-02 | ADR 049 の Decision 項 3 の表示モード部分を置き換え（部分） |
| 056 | [資産と収入画面の配当・分配金の上昇率は Cookie に保存し、資産推移グラフとは連動させない](056-income-growth-cookie.md) | Accepted | 2027-01-02 | ADR 054 の Decision 項5の「保存しない」部分を置き換え（部分） |
