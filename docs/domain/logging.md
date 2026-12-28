# ドメイン仕様：ログ

ログの記録の対象など、画面に依らない仕様の正典。
表示の決定は画面仕様（docs/screens/logs.md）に置く。

## 記録の対象

ログには、後から「何が起きて、状態がどう変わったか」を追うために必要な出来事を記録する。対象は次の範囲とする。アプリのログは直近の動作確認のためのものとし、長期にわたる調査は OpenTelemetry 側で行う。

- 状態を変える操作：設定の変更、売買・注文の登録／訂正／取消、保有状態の訂正、インポート、マスタ（配当・優待、証券会社、AIモデル接続、AIスキル、要望テンプレートなど）の登録／変更／削除。どの対象に何をしたかが分かる形で記録する。設定値のような単一の値の変更は、変更前と変更後の値を含める。
- 自動処理の実行：夜間バッチなど、自動で動く処理の開始・完了・失敗。
- エラーと例外：失敗した操作や処理は、理由とあわせて必ず記録する。保有銘柄インポートの失敗行と理由は、結果ダイアログを閉じた後も確認できるよう、`holding.imported` イベントの属性 `failures`（行番号と理由のJSON文字列）に残し、失敗がある場合は WARNING とする（Issue #529）。先頭行をヘッダ行として読み飛ばしたかどうかも属性 `header_skipped` に残す。理由文にCSVの実データ（保有実額など）は含めない。
- 外部連携：価格の取得、モデル一覧の取得、AIへの相談など、外部とのやり取りの成否と理由。AIへの相談は、相談の記録側に本文が残るため、ログには回答本文や送信した文脈は含めず、相談の識別子と成否に加えて、完了したラウンド数と、APIが返した場合のみトークン使用量（入力／出力の全ラウンド合算）を記録する。あわせてラウンド単位でも、相談の識別子、ラウンド番号、呼び出し元（構造化／テキスト形式の解釈経由）、要求されたツール件数、応答の文字数、所要時間を記録する。モデルが解釈できない形式（XMLブロック風）でツール呼び出しを返して失敗したときは、相談の識別子、応答の文字数、形式の種別を WARNING で記録し、応答本文は含めない。AI相談でツール往復の上限到達後の最終フェーズ（calculate のみ）が calculate 以外のツール呼び出し形式等を返したときや、通常フェーズを含め空の応答・前置きだけの応答が返ったときに1回だけ発動する最終再送（再送内では calculate のみを上限まで使える。下記「画面仕様：AI相談ページ」参照）については、相談の識別子と再送の成否を記録し、回答本文は含めない。相談の取消（停止操作による確定）と、実行側が取消を検知して実際に止まった時点も、相談の識別子と所要時間のみで記録し、回答本文や文脈は含めない。
- AI相談のツール実行（Web検索・ページ取得）も外部連携として記録する。記録するのは相談の識別子、検索クエリまたは取得URL、成否と失敗時の理由、成功時はモデルへ返した結果の文字数とし、検索結果や取得本文の内容は含めない。`web_fetch` が同一相談内の同じURLの保存済み結果を再取得せず返した場合は、属性 `deduped` を真として記録し（実際に取得した場合は偽）、保存済み結果の識別子も含める。PDF変換サイドカーが失敗して従来抽出へフォールバックした場合は、理由（例外の型と要旨。本文・PDF内容は含めない）を属性 `reason` と `conversion_route` 付きで WARNING イベント `ai_tool.web_fetch.pdf_sidecar_failed` として記録する。あわせて成功時は属性 `conversion_route` に変換経路を記録する。値は `pdf_sidecar`（PDFを変換専用サイドカーで Markdown 化した）、`pdf_fallback_trafilatura`（PDFだがサイドカー失敗等で従来抽出へフォールバックした）、`trafilatura`（非PDFの従来抽出）、`rendered`（動的ページを描画取得サイドカーで描画して取得した）、`deduped`（重複排除で保存済みカードを返した）である。
- AI相談の計算ツール（`calculate`）の実行も記録する。記録するのは相談の識別子、計算式、実行フェーズ（通常／最終）、成否と失敗時の理由、成功時は計算結果とする。
- EDINET開示書類インデックスの取得（analysis-index サービス、Issue #432）も自動処理として記録する。イベントは `edinet_index.started`（種別 initial／daily、取得範囲）・`edinet_index.finished`（取得日数・蓄積件数）・`edinet_index.skipped`（WARNING、理由）・`edinet_index.failed`（ERROR、失敗日と理由）とする。記録先はサービスの標準出力（コンテナログ）のみで、本体の `app_logs` には書かないため、この画面には表示されない。APIキー・Subscription-Key・クエリ付きURLは含めない。
- J-Quants財務サマリーの蓄積（analysis-index サービス、Issue #487）も自動処理として記録する。イベントは `jquants_fins.started`（取得境界・初回埋めの残り日数）・`jquants_fins.finished`（取得日数・蓄積件数・残り日数）・`jquants_fins.skipped`（WARNING、理由）・`jquants_fins.failed`（ERROR、理由）とする。記録先はサービスの標準出力（コンテナログ）のみで、この画面には表示されない。APIキーと数値の内容は含めない。
- J-Quants銘柄マスタの蓄積（analysis-index サービス）も自動処理として記録する。イベントは `jquants_master.finished`（蓄積件数・基準日）・`jquants_master.skipped`（WARNING、理由）・`jquants_master.failed`（ERROR、理由）とする。記録先はサービスの標準出力（コンテナログ）のみで、この画面には表示されない。APIキーと数値の内容は含めない。
- J-Quants日足株価の蓄積（analysis-index サービス）も自動処理として記録する。イベントは `jquants_daily_bars.started`（取得境界・初回埋めの残り日数）・`jquants_daily_bars.finished`（取得日数・蓄積件数・初回埋めの残り日数）・`jquants_daily_bars.skipped`（WARNING、理由）・`jquants_daily_bars.backfill_clamped`（WARNING、取得可能範囲が進んで範囲外になった分を切り捨てたときの切り上げ前後の最古日と次に取る日付）・`jquants_daily_bars.failed`（ERROR、理由）とする。記録先はサービスの標準出力（コンテナログ）のみで、この画面には表示されない。APIキーと数値の内容は含めない。
- 株式相場表の取り込みも自動処理として記録する。イベントは `quotation.imported`（市場・対象日・取得元・取り込み件数・売買なし件数）と `quotation.failed`（WARNING、市場・対象日・取得元・理由）とする。
- 保有株のニュースの取得も記録する。イベントは `ai_ir_check.started`（実行の識別子・モデル接続の識別子）・`ai_ir_check.stock_failed`（ERROR、実行の識別子・銘柄コード・理由）・`ai_ir_check.finished`（実行の識別子・対象件数・失敗件数）・`ai_ir_check.failed`（ERROR、実行の識別子・理由）とする。回答本文とAPIキーは含めない。取得に使うWeb検索・ページ取得は、AI相談のツール実行と同じイベントで記録する。
- AI相談の日本国債10年利回りの取得（`get_jgb_10y_yield`）の実行も記録する。記録するのは相談の識別子、成否と失敗時の理由、成功時はモデルへ返した結果の文字数・基準日・利回り・実際に取得したURL・全期間CSVへのフォールバックの有無とする。
- AI相談の開示書類の財務系列の取得（`get_edinet_financial_series`、Issue #432）の実行も記録する。イベントは `ai_tool.get_edinet_financial_series` で、記録するのは相談の識別子、銘柄コード、状態（ok／stale／pending／ifrs／no_documents／unavailable／failed／invalid）、成否と失敗時の理由、成功時はモデルへ返した結果の文字数とする。財務系列の本文は含めない。抽出ジョブの開始・完了・失敗（`edinet_financials.job_started` / `job_finished` / `job_failed`）と、ジョブ処理全体の失敗・スキップ（`edinet_financials.job_loop_failed` はERROR、`edinet_financials.job_loop_skipped` はWARNING、いずれも理由付き。同じ理由の繰り返しは抑制する）は解析サービス（analysis-index）の標準出力のみに記録し、この画面には表示されない。APIキー・Subscription-Key・クエリ付きURLは含めない。

レベルは、通常の操作と自動処理の記録は INFO、失敗は ERROR、失敗ではないが注意が必要な状態は WARNING とする。

次は記録しない。

- 画面の表示・検索・絞り込みなどの参照操作。
- APIキー・パスワードなどの秘密情報。操作を記録するときも、値そのものは含めない。
