# データ辞書

本体DBと解析用DB `stock_analysis` の全テーブル・全列と、
`settings` テーブルの設定キーの意味を記す。概念モデルと
全体像は [ARCHITECTURE.md](../ARCHITECTURE.md) が正であり、
本書は列の詳細だけを持つ。

スキーマの正は、本体DBが Alembic マイグレーション
（`web/migrations/`、本書執筆時点の最新は `0051`）、
解析用DBがサービス側の冪等なスキーマ作成
（`web/app/edinet_documents.py` の `ensure_schema` から
辿る各 `ensure_*_schema`）である。本書と食い違う場合は
そちらが正であり、本書を直す。

## 読み方

- 「制約」欄の略号：PK＝主キー、FK＝外部キー、
  一意＝一意インデックス、NN＝NOT NULL、
  既定＝列の既定値。何も書いていない列は NULL 可で
  既定値なし。
- `serial` は integer ＋シーケンス既定値
  （`nextval(...)`）を指す。`timestamptz` は
  timestamp with time zone の略。
- 「導出」と記した列・テーブルは、他の記録から再計算
  される結果の保存（キャッシュ）であり、正ではない。
  手で書き換える経路は置かない。
- 銘柄コード（`code`）は4桁英数字の証券コード。
  解析用DBでは `stock_code` が同じ形に正規化した値で、
  本体DBと銘柄コードをキーに揃える（ADR 011）。
- 株式の口座区分の許可値は特定／NISA／NISA 成長枠／
  NISA つみたて枠／普通で、正の定義は
  `web/app/config.py` の `ACCOUNT_TYPES`。保有・保有
  イベントでは NN＋CHECK 制約、買い・売り
  注文では NULL（保有に連動しない履歴の印）を許す
  CHECK 制約が付く（ADR 005、Issue #653）。
  投資信託の口座区分は証券会社の記載そのままの文字列で、
  許可リストの CHECK 制約は付かず、最大100字の CHECK
  制約だけが付く（Issue #659）。
- FK は明記した2件だけであり、それ以外のテーブル間の
  参照（`code`、`broker`、`run_id` など）は制約なしの
  論理参照である。

## 本体DB

### stocks（銘柄マスタ）

銘柄の基本情報。保有・候補・取得の対象になった銘柄が
載る。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `code` | text | PK | 銘柄コード |
| `name` | text | NN | 銘柄名 |
| `market` | text | | 市場（区分を含む表示形。例: 東証（プライム）、名証（メイン）、福証（PRO）。正は J-Quants 銘柄マスタで、無い銘柄は相場表由来マスタ） |
| `industry` | text | | 業種（東証33業種の正式名、REITは「REIT」、ETF系は「ETF」）。正は J-Quants 銘柄マスタで、無い銘柄は相場表由来マスタ。業種が無いカテゴリでは既存値を消さない |

### brokers（証券会社マスタ）

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `name` | text | PK | 証券会社名。保有・注文・イベントの `broker` はこの値を論理参照する（NULL＝未指定） |
| `sort_order` | integer | NN、既定0 | 表示順。設定画面の↑↓で変更し、証券会社を選ぶ選択肢の表示順にも使う。新規追加は末尾 |

### holdings（保有）

保有イベント列から導出される現在状態のキャッシュ。
正は `holding_events` であり、本表は導出結果に合わせて
再構築される（9節・ADR 006）。導出株数が0になった
キーの行は削除されるため、株数0の行は残らない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 行ID |
| `code` | text | NN | 銘柄コード |
| `account_type` | text | NN、CHECK（許可リスト） | 口座区分 |
| `broker` | text | | 証券会社名（NULL＝未指定） |
| `avg_price` | numeric | NN | 平均取得単価（円）。導出：買い差分では移動平均で再計算し、売り差分では変えない。比率イベントでは倍率で割り直す |
| `shares` | integer | NN | 保有株数。導出結果 |

一意制約：`(code, account_type, broker)` の一意
インデックス `holdings_code_account_uidx`
（`NULLS NOT DISTINCT`。証券会社未指定同士の重複も
弾く）。保有のキーはこの3列である。

### holding_events（保有イベント）

保有の正。現実に起きた出来事を追記専用で記録し、
記録された値は直接書き換えない。誤りは訂正イベントを
積んで直し、削除は無効化（`voided_at`）と再導出で
表す。導出は日単位で行う：その日に絶対値指定
（`kind = 'baseline'`、利用者向け呼称は「保有状態」）が
あればその日の終了時点はそれで確定し、なければ前日の
状態にその日の差分を足す。比率イベントは同日の差分
より先に適用する。訂正は、対象イベントへ最新の訂正の
非NULL項目をマージしてから導出する。

`kind`（出来事の種別）の値：

- `buy` / `sell`：買い・売りの差分（約定の進捗が
  生む。移管・その他取得も差分として効く）
- `baseline`：保有状態（絶対値指定）
- `correction`：差分イベントへの訂正
- `baseline_correction`：保有状態への訂正
- `ratio`：株式分割・併合の比率変換
- `transfer`：移管など行を跨ぐ移動（対になる行を
  `event_group_id` でまとめる）
- `other_acquisition`：売買によらない取得

`source_type`（発生源）の値：`buy_lot`（買い注文）、
`sale`（売り注文）、`manual`（手動登録・訂正・株式
イベント）、`import`（CSVインポート）、`transfer`
（移管）、`reprice`（単価付け替え）、`code_change`
（銘柄コード変更）。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | イベントID。同日内の適用順はこの順 |
| `code` | text | NN | 銘柄コード |
| `account_type` | text | NN、CHECK（許可リスト） | 口座区分 |
| `broker` | text | | 証券会社名（NULL＝未指定） |
| `kind` | text | NN | 出来事の種別（上記） |
| `source_type` | text | NN | 発生源（上記） |
| `source_id` | integer | | 発生源の行ID（注文IDなど。手動等ではNULL） |
| `event_date` | date | | 出来事の日付。NULL は旧モデル（日付を持たない連動記録）で、導出対象外 |
| `delta_shares` | integer | | 株数の差分（買いは正、売りは負）。差分イベントで使う |
| `price` | numeric | | 差分の単価（円）。買い差分の移動平均計算と売却損益の再計算に使う。NULL の補完は売却損益再計算（売り注文の売却単価）と旧モデル変換（注文単価・控え列からの復元）の経路だけで、現行の買い差分の導出では補完せず、単価 NULL のまま株数だけ増えて平均取得単価は変わらない |
| `abs_shares` | integer | | 保有状態（`baseline`）の絶対株数 |
| `abs_avg_price` | numeric | | 保有状態の平均取得単価（円）。株数0では導出側で無効になる |
| `ratio` | numeric | | 比率イベントの倍率（後÷前）の控え。導出は分数の2列を優先し、分数が無い旧行ではこの倍率で導出する（フォールバック） |
| `ratio_from` | integer | | 比率の分母（変換前の単位）。導出は `株数 × ratio_to ÷ ratio_from` の整数演算 |
| `ratio_to` | integer | | 比率の分子（変換後の単位） |
| `corrects_event_id` | integer | | 訂正イベントが指す対象イベントのID |
| `reverses_event_id` | integer | | 旧モデルで打ち消し対象を指していた列。現行の導出では使わないが、削除プレビュー・旧モデル変換（打ち消し対象の無効化）・旧取引削除（開始保有状態を訂正するかどうかの判定）で現行も参照する |
| `voided_at` | timestamptz | | 無効化した日時。NULL でない行は導出から外れる |
| `not_in_baseline` | boolean | NN、既定 false | 保有状態に含まれない差分の印。付いた差分は発生日以降で最初の保有状態の直後まで保留され、その保有状態の確定後に効く |
| `event_group_id` | text | | 対になる株式イベント（移管など）をまとめる識別子 |
| `shares_before` | integer | | 記録時点の導出株数（前）の控え。現行導出の入力ではないが、旧モデル変換では最初のイベントのこの値と `avg_price_before` が開始保有状態の絶対値になる |
| `shares_after` | integer | | 記録時点の導出株数（後）の控え。現行導出の入力ではないが、旧モデル変換では保有状態へ変換されるイベントの絶対株数や差分単価の復元に使われる |
| `avg_price_before` | numeric | | 記録時点の平均取得単価（前）の控え。現行導出の入力ではないが、旧モデル変換では最初のイベントのこの値と `shares_before` が開始保有状態の絶対値になる |
| `avg_price_after` | numeric | | 記録時点の平均取得単価（後）の控え。現行導出の入力ではないが、旧モデル変換では保有状態へ変換されるイベントの平均取得単価や差分単価の復元に使われる |
| `created_at` | timestamptz | NN、既定 now() | 記録日時 |

### buy_lots（買い注文）

買いの注文と約定の記録。約定の進捗が保有イベントを
生む。`account_type` が NULL の行は保有に連動しない
履歴である。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 注文ID |
| `code` | text | | 銘柄コード |
| `name` | text | | 銘柄名の控え |
| `avg_price` | numeric | | 注文単価（円）。約定分はこの単価で保有に効く |
| `shares` | integer | | 注文株数 |
| `executed_shares` | integer | | 約定株数 |
| `status` | text | 既定 '約定済' | 約定状態。語彙は注文中／一部約定／約定済の3つ（`TRADE_STATUSES`） |
| `order_start_date` | date | | 注文日 |
| `executed_date` | date | | 約定日 |
| `account_type` | text | CHECK（NULLまたは許可リスト） | 口座区分。NULL＝保有に連動しない履歴 |
| `broker` | text | | 証券会社名 |
| `cancelled_at` | timestamptz | | 取消日時。NULL でない行は取消済み |
| `trigger_note` | text | | 旧・買い判断のきっかけメモ |
| `note` | text | | 備考 |

### sales（売り注文）

売りの注文と約定の記録。約定の進捗が保有イベントを
生む。`account_type` が NULL の行は保有に連動しない
履歴である。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 注文ID |
| `code` | text | | 銘柄コード |
| `name` | text | | 銘柄名の控え |
| `buy_price` | numeric | | 取得単価（円）。保有に連動する売り（差分イベントのある売り）では導出値が正で、登録時の明示入力も含め、保有の再導出のたびに導出値（売却イベント直前の導出平均取得単価を約定株数で加重平均した値。根拠が無ければNULL）で無条件に上書きされる。連動しない売り（口座区分なし）や約定のない売りでは明示入力を保持し、未入力なら登録時に売却時点の導出平均取得単価で補う（連動しない場合は補われない） |
| `sell_price` | numeric | | 売却単価（円） |
| `sell_shares` | integer | | 注文株数 |
| `executed_shares` | integer | 既定 0 | 約定株数 |
| `status` | text | 既定 '注文中' | 約定状態（注文中／一部約定／約定済） |
| `order_start_date` | date | | 注文日 |
| `executed_date` | date | | 約定日 |
| `profit` | numeric | | 売却損益（円）。保有に連動する売り（差分イベントのある売り）では導出値が正で、登録時の明示入力も含め、保有の再導出のたびに導出値（各売却イベントについて（イベント単価 − 直前の導出平均取得単価）× 約定株数の合計。根拠が無ければNULL）で無条件に上書きされる。連動しない売り（口座区分なし）や約定のない売りでは明示入力を保持し、未入力なら取得単価・売却単価・約定株数から補う |
| `account_type` | text | CHECK（NULLまたは許可リスト） | 口座区分。NULL＝保有に連動しない履歴 |
| `broker` | text | | 証券会社名 |
| `cancelled_at` | timestamptz | | 取消日時。NULL でない行は取消済み |
| `memo` | text | | 備考 |

### benefits（優待）

優待の有無・権利確定月・公式優待ページURL・体感額・
内容と、申込・到着・期限の手続きを1つの概念として
持つ。手続きは銘柄に紐づいた単一レコードで履歴は取らず、
年2回は上書きで回す（Issue #625）。自動取得できないため手編集する（編集は保有銘柄一覧・
購入候補の優待モードと銘柄詳細、Issue #579・#956）。優待体感額は銘柄ごとに
受け取る総額（株数に比例しない）として扱う。
購入候補と保有銘柄（重複なし）分の行を持つ。候補登録時と
保有になったときに初期値「未設定」で行を作り、既存行は
上書きしない。既存分はマイグレーションで補填する
（Issue #605）。保有銘柄一覧と購入候補は共通View
`stock_list_view`（保有∪購入候補∪優待レコード）から引く
（Issue #956。旧 `dividend_benefits` は廃止し、登録日は
`created_on` へ移した）。配当予想自体は
持たず、表示・計算は最新開示の配当予想から引く（ADR 029）。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `code` | text | PK | 銘柄コード |
| `benefit_status` | text | NN、既定 '未設定' | 優待ステータス。許可値は未設定／なし／あり／廃止（`BENEFIT_STATUSES`。検証はAPI側で、DB制約はない） |
| `benefit_value` | numeric | | 優待体感額（円、総額）。優待込み利回りの計算に使う |
| `benefit_desc` | text | | 優待内容 |
| `benefit_record_months` | integer[] | NN、既定 '{}' | 優待の権利確定月。複数月可で、1〜12の整数配列を昇順・重複なしで保持し、未入力は空配列（検証・正規化はAPI側で、DB制約はない） |
| `benefit_official_url` | text | | 公式優待ページURL。http／https の絶対URLのみ受け付け、未入力はNULL（検証はAPI側で、DB制約はない） |
| `shareholder_no` | text | | 株主番号 |
| `benefit_type` | text | | 型。許可値は自動送付型／申込型、未設定はNULL（検証はAPI側で、DB制約はない。Issue #625） |
| `form_arrival_dates` | date[] | NN、既定 '{}' | 申込書到着日。複数登録可で、時系列（昇順）の日付配列として保持し、未入力は空配列（Issue #629） |
| `application_deadline` | date | | 申込期限。優待期限アラート（`benefit_deadline_alert_days`）の対象 |
| `item_arrival_dates` | date[] | NN、既定 '{}' | 優待品到着日。複数登録可で、時系列（昇順）の日付配列として保持し、未入力は空配列（Issue #629） |
| `application_status` | text | | 申込状態。許可値は未申込／配達待ち／到着済、未設定はNULL（検証はAPI側で、DB制約はない） |
| `memo` | text | | メモ（自由記載。頼んだ品物など） |
| `created_on` | date | | 登録日（旧マスタ登録日から引き継ぐ。既定値は無く、優待が「あり」になったときにその日を入れる。それ以外は空。データだけ残し、画面・Viewには出さない。Issue #956） |
| `benefit_updated_on` | date | | 優待更新日。優待の事実（状態・権利確定月・優待内容・優待体感額・公式優待ページURL）が実際に変わった日（JST）。同じ値での保存、自動作成、優待メモ・判断の更新では進めない。既存行は空から始める（Issue #956） |

### stock_judgments（判断）

銘柄への判断。配当・優待の事実とは分けて持つ。
方針は銘柄に対して1つで、正はここである（ADR 030）。保有銘柄一覧・銘柄詳細・購入候補・買い注文一覧・AI相談文脈はこの値を表示し、購入候補の編集・買い注文の追加で変えたらここへ反映する。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `code` | text | PK | 銘柄コード |
| `policy` | text | | 方針 |
| `judgment_on` | date | | 判断日 |
| `judgment_note` | text | | 判断メモ |
| `funding_target` | boolean | | 資金確保の対象かどうか |
| `memo` | text | | 購入候補のメモ（#624。候補削除でも消えない） |
| `target_price` | numeric | | 希望購入価格（円） |
| `judgment_updated_on` | date | | 判断更新日。候補のときに方針（銘柄の方針）・メモ・希望購入価格・優先度のいずれかが変化した日 |

### candidates（購入候補）

買いを検討中の銘柄。検討中という状態と優先度だけを持ち、
判断の事実（メモ・希望購入価格・判断更新日）は
stock_judgments に持つ（#624）。保有ではないため、サマリーの
集計には含めないが、夜間バッチの反映対象には含める。
優待レコードは候補登録時に「未設定」で作る。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `code` | text | PK | 銘柄コード |
| `added_at` | timestamptz | NN、既定 now() | 候補に追加した日時 |
| `priority` | text | | 優先度（A／B／C。NULL＝未設定。検証はAPI側で、DB制約はない） |

### current_prices（現在値、VIEW）

現在値の導出（VIEW）。実テーブルではなく、日次
スナップショットから銘柄ごとに1行を返す。値は終値が
入っている直近の `snap_date` の終値で、直近行の終値が
NULL の銘柄はそれより前の終値を採用する。終値が一度も
無い銘柄は行を持たない（現在値なし＝未取得）。正は
`daily_snapshots` であり、この VIEW へ書き込む経路はない
（ADR 028）。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `code` | text | | 銘柄コード |
| `price` | numeric | | 現在値（円）。直近の終値 |
| `captured_at` | timestamptz | | 取得日時。終値の日の15:30 JST |

### current_indicators（指標・配当の読み口、VIEW）

指標・配当の表示用導出（VIEW）。実テーブルではなく、日次
スナップショットから銘柄ごとに1行を返す。指標（PER・PBR・
自己資本比率・時価総額・ROE）は項目ごとに値が入っている
直近の行の値と根拠開示日を組で返し、配当は最新開示の配当
予想（開示日が最も新しい値。開示日未記録の行は行の日付を
実効日として比べるが、最新開示と同値の未記録行は開示日表示を
消さないよう競合から外す）を返す。相場表取り込み直後で最新行の
指標・配当が空でも、候補・詳細・データ更新・AI文脈の表示が
空欄にならないための読み口で、定義はこの VIEW に集約する
（ADR 029）。`snap_date`／`prev_close` は最新行のもの。
正は `daily_snapshots` であり、この VIEW へ書き込む経路はない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `code` | text | | 銘柄コード |
| `snap_date` | date | | 最新スナップショット行の日付 |
| `prev_close` | numeric | | 最新行の前日終値（円） |
| `dividend_forecast` | numeric | | 最新開示の配当予想（円） |
| `dividend_disc_date` | date | | その配当予想の開示日（未記録はNULL） |
| `dividend_yield` | numeric | | その配当行に保存された配当利回り |
| `dividend_effective_date` | date | | 配当の実効日（開示日、未記録なら行の日付） |
| `per`／`pbr`／`equity_ratio`／`market_cap_m`／`roe` | numeric | | 項目ごとに値のある直近行の指標 |
| `pbr_disc_date`／`equity_ratio_disc_date`／`market_cap_disc_date`／`roe_disc_date` | date | | 各指標の根拠開示日（値を取った行のもの） |

### daily_snapshots（日次スナップショット）

日次の終値と指標。時系列グラフや前日比較の土台。
終値は株式相場表から取り込み、配当予想・PERはJ-Quantsの
予想から、PBR・自己資本比率・時価総額・ROEはEDINET財務系列の
直近年度と最新終値から一般的な定義で計算して最新行へ
反映する（根拠開示日＝使った年度の提出日も保持する）。
取れなかった項目はNULL。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `code` | text | PK | 銘柄コード |
| `snap_date` | date | PK | 対象日 |
| `close_price` | numeric | | 終値（円） |
| `prev_close` | numeric | | 前日終値（円） |
| `open_price` | numeric | | 始値（円） |
| `day_high` | numeric | | 高値（円） |
| `day_low` | numeric | | 安値（円） |
| `volume` | bigint | | 出来高（株） |
| `market_cap_m` | numeric | | 時価総額（百万円）。終値×(発行済株式総数−自己株式数)÷1,000,000（EDINET財務系列の直近年度、自己株式を除く） |
| `market_cap_disc_date` | date | | 時価総額の根拠開示日（使った年度の提出日）。計算できない場合はNULL |
| `dividend_forecast` | numeric | | その行に反映した時点の1株配当（会社予想、円）。表示は履歴の中で開示日（未記録なら行の日付を実効日とする）が最も新しい行の値を使う（最新開示の配当予想、ADR 029） |
| `dividend_disc_date` | date | | 配当予想の開示日（J-Quants）。移行前のマスタ値など開示日が分からない値はNULLのまま移し、行の日付を実効日として扱う |
| `dividend_yield` | numeric | | 配当利回り（1株配当÷終値×100） |
| `per` | numeric | | PER（終値÷予想EPS） |
| `pbr` | numeric | | PBR（終値÷（自己資本÷自己株式を除く株式数）、EDINET財務系列の直近年度。自己資本は日本基準では株主資本＋評価・換算差額等、IFRSでは親会社帰属持分そのもの） |
| `pbr_disc_date` | date | | PBRの根拠開示日（使った年度の提出日）。計算できない場合はNULL |
| `equity_ratio` | numeric | | 自己資本比率（%値。自己資本÷総資産×100、EDINET財務系列の直近年度） |
| `equity_ratio_disc_date` | date | | 自己資本比率の根拠開示日（使った年度の提出日）。計算できない場合はNULL |
| `roe` | numeric | | ROE（%値。親会社株主に帰属する純利益÷期末自己資本×100、EDINET財務系列の直近年度） |
| `roe_disc_date` | date | | ROEの根拠開示日（使った年度の提出日）。計算できない場合はNULL |

インデックス：`daily_snapshots_current_price_idx`
（`code`、`snap_date` 降順、`close_price` を INCLUDE、
`close_price IS NOT NULL` の部分インデックス）。
`current_prices` VIEW が銘柄ごとの直近終値を
全件走査せずに引くためのもの。

### fetch_runs（取得履歴）

株価取得の実行単位。起動時に未完了のまま残った行は
自動で閉じる。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 実行ID |
| `started_at` | timestamptz | | 開始日時 |
| `finished_at` | timestamptz | | 終了日時。NULL＝実行中（または未完了） |
| `total_count` | integer | | 取得対象の総件数 |
| `done_count` | integer | 既定 0 | 処理済み件数 |
| `ok_count` | integer | | 成功件数 |
| `ng_count` | integer | | 失敗件数 |
| `note` | text | | 実行の種別・備考（手動／夜間などの区別と、異常の理由の追記） |

### dividend_changes（配当変化）

取得時に配当予想が変わった銘柄の記録。サマリー表示に
使う。反映前の最新開示の配当予想と比較し、初回取得では
記録しない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 行ID |
| `run_id` | integer | | 変化を検出した取得実行（`fetch_runs.id`） |
| `code` | text | NN | 銘柄コード |
| `old_div` | numeric | | 変更前の1株配当（円） |
| `new_div` | numeric | | 変更後の1株配当（円） |

### trading_holidays（取引日カレンダー：祝日）

国民の祝日（内閣府CSVから取得）。休場日の判定に使う。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `holiday_date` | date | PK | 祝日の日付 |
| `name` | text | | 祝日名 |

### trading_calendar_state（取引日カレンダー：取得状態）

祝日の年次取得の状態。1行だけを持つ。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | integer | PK | 行ID（単一行） |
| `last_success_date` | date | | 最後に取得に成功した日 |
| `refresh_failed` | boolean | NN、既定 false | 直近の年次取得が失敗したかどうか |

### settings（設定）

key/value 形式。値の意味と既定は「設定キー」の節に
記す。数値は文字列化して保存し、読み出し時に数値へ
戻す。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `key` | text | PK | 設定キー |
| `value` | text | | 設定値（文字列） |

### app_logs（動作ログ）

画面表示用のログ。OpenTelemetry のログデータモデルに
沿った形で、標準出力のJSONと対になる。秘密情報やAIの
回答本文・文脈は含めない。保持期間（設定
`log_retention_days`）を過ぎた行は削除される。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 行ID |
| `ts` | timestamptz | NN | 記録日時 |
| `severity` | text | | 深刻度の表示名 |
| `severity_number` | integer | | 深刻度の数値（OTelの SeverityNumber） |
| `body` | text | | ログ本文 |
| `attributes` | jsonb | | 付加属性 |
| `trace_id` | text | | トレースID |
| `span_id` | text | | スパンID |

インデックス：`app_logs_ts_idx`（`ts` 降順）。

### ai_connections（AIモデル接続）

AI相談で使うモデル接続。生成パラメータと往復上限は
任意設定で、NULL＝未設定（相談リクエストに含めない／
既定上限を使う）。基本姿勢（system）はアプリ固定で、
接続ごとのプロンプト設定は廃止済み。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 接続ID |
| `name` | text | NN | 接続名 |
| `endpoint` | text | NN | エンドポイントURL |
| `api_key` | text | | APIキー（秘密情報。ログ・画面表示に含めない） |
| `model` | text | NN | 使用モデル名 |
| `timeout_seconds` | integer | NN、既定 600 | 相談全体の制限時間（秒） |
| `tools_enabled` | boolean | NN、既定 false | 「Webの情報を参照する」の有効化。既定OFF |
| `temperature` | double precision | | 生成パラメータ |
| `top_p` | double precision | | 生成パラメータ |
| `top_k` | integer | | 生成パラメータ |
| `repeat_penalty` | double precision | | 生成パラメータ |
| `max_tool_rounds` | integer | | ツール往復上限。NULL＝既定上限 |
| `sort_order` | integer | NN、既定0 | 表示順。設定画面の↑↓で変更し、AIを選ぶ画面の選択肢の順と初期選択にも使う。新規追加は末尾 |

### ai_skills（AIスキル）

分析の方法を定義する Markdown。名前と説明は本文の
フロントマター（`name` / `description`）に持ち、列には
分けない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | スキルID |
| `markdown` | text | NN | スキル本文（フロントマター含む） |

### ai_request_templates（AI要望テンプレート）

相談の追加の要望の雛形。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | テンプレートID |
| `name` | text | NN | テンプレート名 |
| `body` | text | NN | 要望本文 |

### ai_screening_request_templates（AIスクリーニング要望テンプレート）

AIスクリーニング（Issue #667）専用の要望の雛形。個別銘柄の
AI相談の要望テンプレート（ai_request_templates）とは共有しない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | テンプレートID |
| `name` | text | NN | テンプレート名 |
| `body` | text | NN | 要望本文 |

### ai_screening_latest_run（AIスクリーニング直近実行）

AIスクリーニングの点数と理由は直近の1回だけ保存する
（Issue #769）。実行はこの単一行（id=1固定）で持ち、次回実行の
開始時に前回分を置き換えるため履歴は蓄積しない。サーバ再起動で
実行中のまま残った行は次回起動時に失敗として確定する。要望本文・
使用した接続は保存しない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | integer | PK、CHECK (id = 1) | 単一行の固定ID |
| `run_id` | text | NN | 実行ID（APIの実行識別子） |
| `status` | text | NN | 状態（`running`／`succeeded`／`failed`／`cancelled`） |
| `error` | text | | 実行全体の失敗理由 |
| `started_epoch_ms` | bigint | NN | 開始時刻（epochミリ秒。APIの公開形と同値） |

### ai_screening_latest_items（AIスクリーニング直近結果）

直近1回の銘柄ごとの点数と理由。銘柄コードで1行ずつ持ち、
銘柄ごとの完了のたびに更新する。銘柄コードに外部キーは付けない
（保有銘柄・購入候補から消えた銘柄の結果も次回実行まで残し、
戻れば表示に戻る）。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `code` | text | PK | 銘柄コード |
| `position` | integer | NN、UNIQUE | 実行順（表示中の並び） |
| `status` | text | NN | 状態（`pending`／`succeeded`／`failed`／`cancelled`） |
| `score` | double precision | | 点数（読み取れない・失敗時は空） |
| `reason` | text | | 理由（失敗時は失敗理由） |

### ai_consultations（AI相談）

相談1実行のレコード。スキル本文・文脈・生成設定は
実行開始時点の控えとして保存し、元のスキル・接続が
変わっても当時の内容で振り返れる。`status` の値は
`running`（回答作成中）／`succeeded`（完了）／`failed`（失敗）／
`cancelled`（取消）。サーバ再起動で `running` のまま
残った行は次回起動時に `failed` として確定する。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 相談ID |
| `created_at` | timestamptz | NN、既定 now() | 開始日時 |
| `code` | text | NN | 対象の銘柄コード |
| `skill_id` | integer | | 使ったスキル（`ai_skills.id`） |
| `skill_name` | text | | スキル名の控え |
| `skill_markdown` | text | | スキル本文の控え |
| `connection_id` | integer | | 使った接続（`ai_connections.id`） |
| `connection_name` | text | | 接続名の控え |
| `model` | text | | 使用モデル名の控え |
| `context` | text | | モデルへ渡した文脈の控え |
| `request` | text | | 追加の要望 |
| `answer` | text | | 回答本文 |
| `elapsed_seconds` | double precision | | 所要時間（秒） |
| `status` | text | NN、既定 'running' | 状態（上記） |
| `error` | text | | 失敗理由 |
| `tool_calls_count` | integer | NN、既定 0 | Web参照（ツール実行）回数 |
| `temperature` | double precision | | 実際に使った生成パラメータの控え |
| `top_p` | double precision | | 同上 |
| `top_k` | integer | | 同上 |
| `repeat_penalty` | double precision | | 同上 |
| `base_instruction` | text | | 実際に使った固定 system（基本姿勢）の控え。接続設定によらず常に同じ固定文が入る（画面表示しない） |
| `max_tool_rounds` | integer | | 実際に使った往復上限の控え（空欄接続では既定上限が入る） |

### ai_tool_results（AI相談のWeb取得結果）

`web_fetch` の取得本文の保存先（参照カードの実体）。
モデルには参照カードだけを返し、本文は `read_result`
で少しずつ読ませる。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 行ID（参照カードの識別子） |
| `consultation_id` | integer | NN、FK → `ai_consultations(id)` ON DELETE CASCADE | 紐づく相談 |
| `url` | text | | 取得元URL |
| `title` | text | | ページタイトル |
| `content` | text | | 取得本文 |
| `created_at` | timestamptz | NN、既定 now() | 取得日時 |

### ai_ir_check_runs（保有株のニュース取得の実行）

公式IRの確認（AI夜間チェック）の実行単位。結果は
保存され、サマリー再表示で前回結果と実行日時が見える。
サーバ再起動で実行中のまま残った行は次回起動時に
失敗として確定する。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 実行ID |
| `status` | text | NN | 状態（`running`／`succeeded`／`failed`） |
| `connection_id` | integer | | 使った接続（`ai_connections.id`） |
| `connection_name` | text | | 接続名の控え |
| `model` | text | | 使用モデル名の控え |
| `started_at` | timestamptz | | 開始日時 |
| `finished_at` | timestamptz | | 終了日時 |
| `total_count` | integer | NN、既定 0 | 対象銘柄数 |
| `done_count` | integer | NN、既定 0 | 処理済み銘柄数 |
| `error` | text | | 実行全体の失敗理由 |

### ai_ir_check_items（保有株のニュース取得の銘柄別結果）

インパクトのある銘柄と、失敗した銘柄だけを保存する。
特筆なしの銘柄は保存しない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 行ID |
| `run_id` | integer | NN、FK → `ai_ir_check_runs(id)` ON DELETE CASCADE | 紐づく実行 |
| `code` | text | NN | 銘柄コード |
| `name` | text | | 銘柄名の控え |
| `impact` | text | | インパクト度（高／中／低） |
| `summary` | text | | サマリ |
| `content` | text | | 内容 |
| `pdf_url` | text | | 開示PDFへの直接リンク |
| `error` | text | | この銘柄の失敗理由 |
| `created_at` | timestamptz | NN、既定 now() | 記録日時 |

### ai_benefit_fetch_runs（AIでの優待情報取得の実行）

AIでの優待情報取得（Issue #995）の実行単位。結果は保存され、
データ更新画面の再表示で実行中表示と前回結果が見える。
サーバ再起動で実行中のまま残った行は次回起動時に
失敗として確定する。

| 列 | 型 | 制約 | 意味・導出 |
|---|---|---|---|
| `id` | serial | PK | 実行ID |
| `status` | text | NN | 状態（`running`／`succeeded`／`failed`） |
| `connection_id` | integer | | 使った接続（`ai_connections.id`） |
| `connection_name` | text | | 接続名の控え |
| `model` | text | | 使用モデル名の控え |
| `started_at` | timestamptz | | 開始日時 |
| `finished_at` | timestamptz | | 終了日時 |
| `total_count` | integer | NN、既定 0 | 対象銘柄数 |
| `done_count` | integer | NN、既定 0 | 処理済み銘柄数 |
| `error` | text | | 実行全体の失敗理由 |

### ai_benefit_fetch_items（AIでの優待情報取得の銘柄別結果）

対象銘柄すべての結果を保存する。優待内容・権利確定月・
公式優待ページURLは反映後の値とし、入力済みと公式ページの
内容が食い違う項目だけ公式ページの値を出す。

| 列 | 型 | 制約 | 意味・導出 |
|---|---|---|---|
| `id` | serial | PK | 行ID |
| `run_id` | integer | NN、FK → `ai_benefit_fetch_runs(id)` ON DELETE CASCADE | 紐づく実行 |
| `code` | text | NN | 銘柄コード |
| `name` | text | | 銘柄名の控え |
| `result` | text | NN | 結果（更新成功／なしと判定／確認できず／要確認／取得できず） |
| `filled_fields` | text | | 埋めた項目（「・」区切り。埋めていない場合はNULL） |
| `benefit_desc` | text | | 結果表に出す優待内容 |
| `benefit_record_months` | integer[] | NN、既定 '{}' | 結果表に出す権利確定月 |
| `benefit_official_url` | text | | 結果表に出す公式優待ページURL |
| `detail` | text | | 食い違い・確認できなかった理由・取得できなかった理由 |
| `created_at` | timestamptz | NN、既定 now() | 記録日時 |

### ai_ir_list_urls（公式IR一覧URLの保持）

保有株のニュース（Issue #665）で、銘柄ごとに確認できた公式IR
一覧URLを1行保持する。次回からは保存済みURLを先に取得して成否を
判定し、一時障害が2回続いたとき（404／410はその場）だけ探し直し、
取得確認できた新しいURLで置き換える。保有しなくなった銘柄の行も
消さない。静的取得が403で描画取得で読めたURLは
`fetch_via_renderer` を立て、次回以降は最初から描画取得を使う
（Issue #739）。URLが置き換わったら新しいURLで成功したルートを
記録し直す。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `code` | text | PK | 銘柄コード |
| `list_url` | text | NN | 公式IR一覧URL |
| `found_at` | timestamptz | | そのURLを見つけて取得確認できた日時 |
| `last_success_at` | timestamptz | | 最後にそのURLを取得できた日時 |
| `consecutive_failures` | integer | NN、既定 0 | 保存済みURLの連続取得失敗回数（成功で0に戻る） |
| `fetch_via_renderer` | boolean | NN、既定 false | 静的取得が403で描画取得で読めた印。真なら次回から最初から描画取得を使う |

### ir_dividend_forecast_records（企業IR開示から拾った配当予想の記録）

公式IRの開示PDFから抽出した配当予想の履歴（Issue #538、
ADR 040・041）。第一段階は記録だけを行い、表示・計算には
使わない。記録は対象期間ごとに分け、1開示に当期・翌期両方の
予想があれば両方記録する。同一性は「開示＋対象期間」で、同じ
開示を複数経路で見つけても期ごとに二重記録しない。訂正開示は
新しい記録として積む。確定した記録（`recorded`・`undetermined`・
`rejected`）は再抽出せず、取得・抽出の失敗（`failed`）は次回
発見時に再抽出して更新する。対象期間が特定できない行は
`period_end_date` が NULL で、同じ開示では1件だけに保つ。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 記録ID |
| `code` | text | NN | 銘柄コード |
| `disclosure_key` | text | NN | 同じ開示の同一性キー（銘柄コード＋開示PDFのURL。PDFが無い場合は見出し・一覧URL・候補の開示日で代用）。記録の同一性は `period_end_date` との組で一意（NULL 同士も重複とみなす） |
| `headline` | text | | 開示の見出し |
| `list_url` | text | | 発見した公式IR一覧ページのURL |
| `pdf_url` | text | | 開示PDFへの直接リンク |
| `disclosure_date` | date | | 開示日（抽出値。無ければ候補の開示日） |
| `period_end_date` | date | | 対象期間の期末日 |
| `interim_dividend` | numeric | | 中間配当（1株あたり円。年間合計の構成としての中間分） |
| `year_end_dividend` | numeric | | 期末配当（1株あたり円） |
| `annual_dividend` | numeric | | 年間配当（1株あたり円。特別配当・記念配当を含む。無配明記は0） |
| `annual_is_calculated` | boolean | NN、既定 false | 年間額が中間＋期末のプログラム計算かどうか |
| `special_dividend` | numeric | | 特別配当・記念配当の額（1株あたり円。年間額に含まれる分の別記録） |
| `is_undetermined` | boolean | NN、既定 false | その対象期間の配当予想が「未定」開示かどうか。他の検証に落ちて `rejected` になった場合も真のまま残る |
| `is_no_dividend` | boolean | NN、既定 false | 無配明記かどうか |
| `evidence` | text | | 根拠箇所の引用 |
| `status` | text | NN、CHECK | 状態（`recorded` 検証通過・記録のみ／`undetermined` 未定で他の検証は通過（年間額は NULL、表示に含めるかは採用段階で決める）／`rejected` 検証で不採用／`failed` 取得・抽出失敗） |
| `reason` | text | | 不採用・失敗の理由。`undetermined` の場合は未定のため使わない旨 |
| `extracted_at` | timestamptz | | 抽出を実行した日時 |
| `created_at` | timestamptz | NN、既定 now() | 記録日時 |
| `updated_at` | timestamptz | NN、既定 now() | 更新日時（失敗記録の再抽出時） |

### ir_dividend_forecast_discoveries（配当予想記録の発見来歴）

同じ開示を複数の発見経路で見つけた場合の来歴。記録は期ごとに
分かれるため、発見来歴は期ごとの記録それぞれに両経路分残す。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 行ID |
| `record_id` | integer | NN、FK → `ir_dividend_forecast_records(id)` ON DELETE CASCADE | 紐づく記録 |
| `discovery_route` | text | NN | 発見経路（`summary_news` 保有株のニュース。将来の専用巡回もここに増える） |
| `discovery_run_id` | bigint | | 発見した実行のID（経路ごとの実行を指すため外部キーは付けない） |
| `candidate_disclosure_date` | date | | 発見時点で分かっていた開示日 |
| `discovered_at` | timestamptz | NN、既定 now() | 発見日時 |

### asset_items（資産項目）

現在の資産を属性ごとに持つ（Issue #117、ADR 018）。資産は
事実として共通に持ち、ケースごとに分けない。初期項目は
アプリが初回だけ用意し、削除できる項目は削除しても
再表示しない（`settings` の `asset_items_initialized` で
判定）。株（保有評価額の取り込み先）・公的年金・確定拠出年金・
iDeCo・投資信託は削除できず、公的年金は年金資産の先頭に
表示する。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 項目ID |
| `category` | text | NN、CHECK | 属性（`investing` 運用資産／`cash` 現金資産／`pension` 年金資産） |
| `kind` | text | NN、既定 `custom` | 種別（`stock` 株／`investment_trust` 投資信託／`bank_deposit` 銀行預金／`broker_cash` 証券会社預入金／`dc` 確定拠出年金／`ideco` iDeCo／`public_pension` 公的年金／`custom` 任意追加） |
| `name` | text | NN | 項目名（編集可能） |
| `amount_yen` | bigint | NN、既定 0、CHECK >= 0 | 金額（円）。公的年金だけは残高ではなく65歳時点の受給見込額（円／月）で、小計・合計に含めない（#865）。資産画面の年額換算は65歳時点の額（月額×12）で、繰上げ・繰下げ調整は資産推移グラフの試算側で掛ける（#887） |
| `monthly_contribution_yen` | bigint | CHECK >= 0 | 掛け金（円／月）。年金資産の項目（公的年金を除く。追加した任意項目を含む）だけが持つ |
| `imported_at` | timestamptz | | 株・投資信託へ評価額を取り込んだ時点。金額を手で直すと消える |
| `sort_order` | integer | NN、既定 0 | 属性内の並び順 |

### saved_asset_states（保存済み資産）／saved_asset_state_items（保存済み資産の項目）

任意の資産状態を名前をつけて保存したもの（ADR 042）。現在の
資産（`asset_items`）とは独立に、項目一覧を丸ごと複製して持つ。
対象日は持たず、保存日時は内部の記録として自動で残す。
取り込み時点は持ち込まない。合計・小計は項目から導出する。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 保存済み資産ID |
| `name` | text | NN、UNIQUE | 名前（同じ名前では保存できない。「現在の資産」も使えない） |
| `saved_at` | timestamptz | NN、既定 now() | 保存日時（上書き保存で更新。画面には出さない） |

項目側（`saved_asset_state_items`）は `state_id`（FK →
`saved_asset_states(id)` ON DELETE CASCADE）と、`asset_items`
と同じ `category`／`kind`／`name`／`amount_yen`／
`monthly_contribution_yen`／`sort_order` を持つ（`imported_at`
は持たない）。種類（`kind`）は項目名やIDから推測せず、保存時点
の値を複製して持つ（グラフ描画で種類を使うため。改名しても
種類は変わらない）。`amount_yen` の意味は `asset_items` と
同じで、公的年金だけは受給見込額（円／月）とする。必須項目の
縛りは無く、現在の資産に無い
項目がある状態でも保存できる（#850）。

### investment_trusts（投資信託）

非上場の一般投資信託の保有を持つ（ADR 035）。口座区分・
分配金の取扱い・分配金は未設定（NULL）を許し、投入時に
初期値で埋めない（Issue #657）。一意キーはファンド×証券会社×
口座区分×分配金の取扱いで、NULL同士は重複とみなさないため
未設定の行は複数並べられる。基準価額は自動取得せず手入力・
CSV取り込みで更新する。データ更新日は投入日を自動設定し、
入力項目は無い（Issue #655）。CSV取り込みでは分配金の
取扱い・分配金を上書きせず、口座区分はCSVの文字列をそのまま
入れて突き合わせもその文字列で行う（Issue #659）。評価額（口数×基準価額
÷10,000、四捨五入）と損益（評価額−口数×平均取得額÷10,000）
は表示時に計算し、
列には持たない。分配金は毎月分配される額で、1年分期待値は
空を0として合計×12で出す。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 投資信託ID |
| `fund_name` | text | NN、UNIQUE（broker・account_type・distribution_courseと組） | ファンド名 |
| `broker` | text | NN | 証券会社名（brokersマスタの名前。改名時に追随） |
| `account_type` | text | CHECK（最大100字、NULL可） | 口座区分（証券会社の記載そのままの文字列。正規化は前後の空白除去のみ。NULLは未設定） |
| `distribution_course` | text | CHECK（許可リスト、NULL可） | 分配金の取扱い（受取／再投資。許可値はアプリ側の DISTRIBUTION_COURSES が正。NULLは未設定） |
| `units` | bigint | NN、CHECK >= 0 | 保有口数 |
| `base_price_yen` | numeric | NN、CHECK >= 0 | 基準価額（1万口あたり、円） |
| `base_date` | date | NN | データ更新日（投入日を自動設定。表示名は「データ更新日」） |
| `avg_acquisition_amount_yen` | numeric | NN、CHECK >= 0 | 平均取得額（1万口あたり、円。CSVの平均取得単価を直接入れる） |
| `monthly_distribution_yen` | bigint | CHECK >= 0（NULL可） | 分配金（毎月、円。NULLは未設定） |

### investment_trust_daily_records（投資信託の日次記録）

資産の推移グラフ（Issue #980）用に、その日の投資信託の評価額
合計と取得額合計を1日1行で残す。基準価額は自動取得しない
（ADR 035）ため過去分は後から作れず、記録を始めた日以降だけを
グラフに出す。記録は保有の追加・編集・削除・CSV取り込みの当日と
夜間バッチ（前日分）で残し、同じ日の再記録は最新の合計で
上書きする。保有も記録も無い間は記録を始めない。評価額は
ファンドごとの口数×基準価額÷10,000（四捨五入）の和で一覧の
合計とそろえ、取得額は口数×平均取得額÷10,000（四捨五入）の和。

| 列 | 型 | 制約 | 意味・導出 |
|---|---|---|---|
| `record_date` | date | PK | 記録日（JST） |
| `evaluation_amount_yen` | bigint | NN、CHECK >= 0 | その日の評価額合計（円） |
| `acquisition_amount_yen` | bigint | NN、CHECK >= 0 | その日の取得額合計（円） |

### expense_items（費用項目）

年間のコストの基礎値を分類ごとに持つ（Issue #117、ADR 019）。
費用の基礎値は資産と同様に共通に持ち、ケースごとに分けない。
分類は生活費・住居費・個別費用・税・社会保険（Issue #822、
#854）。生活費と住居費・個別費用は初期項目を持たず空から足す。
初期項目はアプリが初回だけ用意し、削除しても再表示しない
（`settings` の `expense_items_initialized` で判定）。合計は
1年目の金額で出す。住居費・個別費用はタイプ・年数・金額・
毎月／毎年を持ち、入力途中の行は未設定（NULL）のまま残して
必須がそろうまで合計に含めない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 項目ID |
| `category` | text | NN、CHECK | 分類（`living_expenses` 生活費／`housing_individual` 住居費・個別費用／`tax_social_insurance` 税・社会保険） |
| `kind` | text | NN、既定 `custom` | 種別（`pension_premium` 年金保険料／`additional_pension` 付加年金／`health_insurance` 健康保険／`resident_tax` 住民税／`income_tax` 所得税／`custom` 任意追加） |
| `name` | text | NN | 項目名（編集可能）。住居費・個別費用の入力途中は空文字 |
| `amount_yen` | bigint | CHECK >= 0（NULL可） | 金額（円）。単位は `period` による。住居費・個別費用の入力途中はNULL（未設定）。生活費・税・社会保険はアプリが常に値を入れる |
| `period` | text | CHECK（NULL可） | 単位（`monthly` 円／月・毎月／`annual` 円／年・毎年）。初期項目は固定、追加項目は選べる。追加直後は生活費が `monthly`、税・社会保険が `annual`、住居費・個別費用はNULL（未設定）。住居費・個別費用ではタイプ切替後も保持する |
| `item_type` | text | CHECK（NULL可） | 住居費・個別費用のタイプ（`periodic` 定期的／`until` 期間限定／`from` 将来開始／`once` 一度だけ）。他分類と入力途中はNULL |
| `years` | integer | CHECK >= 1（NULL可） | 住居費・個別費用の年数（間隔／〇年目まで／〇年目以降／〇年目に）。他分類と入力途中はNULL |
| `sort_order` | integer | NN、既定 0 | 分類内の並び順 |

### saved_expense_states（保存済み費用）／saved_expense_state_items（保存済み費用の項目）

費用を分類ごとに名前をつけて保存したもの（ADR 043）。現在の
費用（`expense_items`）とは独立に、項目一覧を丸ごと複製して
持つ。分類は状態側のレコードに持ち、組み合わせを選んで
グラフ描画の元にできる形にする。対象日は持たず、保存日時は
内部の記録として自動で残す。合計・小計は項目から導出する。
完成した行だけ保存できるため、未完成行は入らない。必須項目の
縛りは無く、無い項目がある状態や項目が1つも無い状態でも
保存できる。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 保存済み費用ID |
| `category` | text | NN、CHECK | 分類（`expense_items.category` と同じ値） |
| `name` | text | NN、UNIQUE（`category` と組） | 名前（同じ分類の中で同じ名前では保存できない。「現在の○○」もその分類では使えない。別分類には同じ名前を付けられる） |
| `saved_at` | timestamptz | NN、既定 now() | 保存日時（上書き保存で更新。画面には出さない） |

項目側（`saved_expense_state_items`）は `state_id`（FK →
`saved_expense_states(id)` ON DELETE CASCADE）と、
`expense_items` と同じ `kind`／`name`／`amount_yen`／
`period`／`item_type`／`years`／`sort_order` を持つ
（`category` は状態側が持つ）。完成した行だけのため
`amount_yen` は NN で、`period` は定期的／一度だけでは
未設定（NULL）があり得る。種類（`kind`）は項目名やIDから
推測せず、保存時点の値を複製して持つ。

### income_items（年間収入項目）

公的年金以外の年間収入の基礎値（Issue #1008、ADR 054）。
金額は手取り額で入力する前提。配当（`dividend`）と分配金
（`distribution`）は必須項目として最上部に固定し、項目名変更・
削除はできない。他は任意項目（`custom`）で、住居費・個別費用と
同じ4タイプと年目指定を持つ。任意項目の定期的は毎月／毎年＋
金額とする。入力途中の任意項目は未設定（NULL）のまま残して
小計・グラフに含めない。小計は1年目の年額で、将来開始と
一度だけは含めない（一度だけは別合計）。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 項目ID |
| `kind` | text | NN、既定 `custom`、CHECK | 種別（`dividend` 配当／`distribution` 分配金／`custom` 任意追加） |
| `name` | text | NN | 項目名。配当・分配金は固定、任意項目は編集可能（入力途中は空文字） |
| `amount_yen` | bigint | CHECK >= 0（NULL可） | 金額（円）。配当・分配金は年額。任意項目の単位は `period` による。入力途中はNULL |
| `period` | text | CHECK（NULL可） | 毎月／毎年（`monthly`／`annual`）。配当・分配金は `annual` 固定。一度だけと入力途中はNULLがあり得る。タイプ切替後も保持する |
| `item_type` | text | CHECK（NULL可） | タイプ（`periodic` 定期的／`until` 期間限定／`from` 将来開始／`once` 一度だけ）。配当・分配金は `periodic` 固定 |
| `years` | integer | CHECK >= 1（NULL可） | 年数（〇年目まで／〇年目以降／〇年目に）。定期的と入力途中はNULL |
| `imported_at` | timestamptz | | 配当予想・分配金予想を取り込んだ時点。手で金額を直すと消える |
| `sort_order` | integer | NN、既定 0 | 並び順。配当・分配金は常時最上部に置き、任意項目はこの順に続ける |

初期項目（配当・分配金）はアプリが初回だけ用意する
（`settings` の `income_items_initialized` で判定）。

### saved_income_states（保存済み年間収入）／saved_income_state_items（保存済み年間収入の項目）

年間収入を名前をつけて保存したもの（ADR 054）。資産の保存とは
分けて収入だけ独立に持ち、現在の年間収入（`income_items`）とは
独立に項目一覧を丸ごと複製して持つ。対象日は持たず、保存日時は
内部の記録として自動で残す。小計・年ごとの合計は項目から
導出する。完成した行だけ保存でき、配当・分配金がそれぞれ
1つずつ無ければ保存できない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 保存済み年間収入ID |
| `name` | text | NN、UNIQUE | 名前（同じ名前では保存できない。「現在の年間収入」も使えない） |
| `saved_at` | timestamptz | NN、既定 now() | 保存日時（上書き保存で更新。画面には出さない） |

項目側（`saved_income_state_items`）は `state_id`（FK →
`saved_income_states(id)` ON DELETE CASCADE）と、
`income_items` と同じ `kind`／`name`／`amount_yen`／
`period`／`item_type`／`years`／`sort_order` を持つ。
完成した行だけのため `amount_yen` は NN で、`period` は
一度だけでは未設定（NULL）があり得る。

### asset_trend_combinations（資産推移グラフの組み合わせ）

資産推移グラフの組み合わせ（ADR 045）。資産／年間収入／生活費／
住居費・個別費用／税・社会保険の保存済みへの参照と試算の前提を
組み合わせごとに持つ。保存済みの内容は複製せず参照のまま
使うため、参照列に外部キーは付けない（削除された参照は
表示時に検出して「現在の○○」へ戻し、知らせる）。最大5つ、
全部非表示にはできない（アプリ側で担保）。編集中の
組み合わせは `settings` の
`asset_trend_editing_combination_id` に持つ。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 組み合わせID |
| `name` | text | NN | 組み合わせ名（最大30文字） |
| `is_visible` | boolean | NN、既定 true | グラフに表示するか |
| `asset_state_id` | integer | | 保存済み資産のID（NULLは「現在の資産」） |
| `income_state_id` | integer | | 保存済み年間収入のID（NULLは「現在の年間収入」） |
| `living_expense_state_id` | integer | | 保存済み生活費のID（NULLは「現在の生活費」） |
| `housing_expense_state_id` | integer | | 保存済み住居費・個別費用のID（NULLは「現在の住居費・個別費用」） |
| `tax_expense_state_id` | integer | | 保存済み税・社会保険のID（NULLは「現在の税・社会保険」） |
| `start_age` | integer | NN、CHECK 20〜99 | 1年目の年齢 |
| `yield_main_percent` | double precision | NN、CHECK -10〜20 | 運用利回り（運用資産・現金資産、年率%） |
| `yield_pension_percent` | double precision | NN、CHECK -10〜20 | 運用利回り（年金資産、年率%） |
| `cash_reserve_yen` | bigint | NN、CHECK >= 0 | 維持する現金枠（円。画面では万円） |
| `inflation_living_housing_percent` | double precision | NN、CHECK -5〜20 | 生活費・住居費・個別費用の上昇率（年率%） |
| `inflation_tax_percent` | double precision | NN、CHECK -5〜20 | 税・社会保険の上昇率（年率%） |
| `pension_start_age` | integer | NN、CHECK 60〜75 | 公的年金の受給開始年齢。試算の年間収入は、65歳時点の受給見込額（円／月）に繰上げ・繰下げ調整（月当たり。繰上げ1か月あたり0.4%減、繰下げ1か月あたり0.7%増。65歳との差を月数に換算）を掛けて月額×12×調整係数とし、円未満は四捨五入する（#887） |
| `contribution_end_age` | integer | NN、CHECK 20〜100 | 確定拠出年金・iDeCoの掛け金の終了年齢 |
| `dividend_growth_percent` | double precision | NN、既定 0、CHECK -5〜20 | 配当の上昇率（年率%。初期値0%。資産と収入画面の表示用上昇率とは連動しない） |
| `distribution_growth_percent` | double precision | NN、既定 0、CHECK -5〜20 | 分配金の上昇率（年率%。初期値0%。資産と収入画面の表示用上昇率とは連動しない） |
| `sort_order` | integer | NN、既定 0 | 組み合わせの並び順（線の色・線種の割り当て順） |

### quotation_imports（株式相場表の取り込み記録）

市場ごとの株式相場表（日報PDF）取り込みの成否の記録
（Issue #502、ADR 020）。サマリー画面の表示と、同じ
ファイルの再取り込みを冪等にする判定に使う。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | serial | PK | 行ID |
| `market` | text | NN、CHECK | 市場（東証／名証／福証／札証） |
| `snap_date` | date | | 相場表の日付 |
| `status` | text | NN、CHECK | 成否（`success`／`failed`） |
| `row_count` | integer | NN、既定 0 | 取り込んだ銘柄数 |
| `no_trade_count` | integer | NN、既定 0 | 売買なし銘柄数 |
| `error` | text | | 失敗理由（利用者向け文言） |
| `source` | text | | 取り込み元（ファイル名または日報PDFのURL） |
| `file_hash` | text | | PDF内容のSHA-256。成功済み判定に使う |
| `created_at` | timestamptz | NN、既定 now() | 記録日時 |

### quotation_master（相場表由来マスタ）

株式相場表の見出しから読んだ市場区分・カテゴリ・業種・
銘柄名略称を、市場ごとに最新取り込み分だけ保持する
（ADR 024）。J-Quants銘柄マスタに無い登録済み銘柄の
市場・業種を埋めるために使う。略称は表示には使わない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `code` | text | PK | 銘柄コード |
| `market` | text | PK、CHECK | 市場（東証／名証／福証／札証） |
| `segment` | text | | 市場区分（プライム／メイン／本則／Q-Board／アンビシャス／PRO等。区分が無いカテゴリは NULL） |
| `category` | text | | カテゴリ（内国株式／単独上場／重複上場／投資証券等。名証の通常株式は NULL） |
| `industry` | text | | 業種（33業種の正式名。REITは「REIT」、ETF系は「ETF」、業種が無いカテゴリは NULL） |
| `short_name` | text | | 銘柄名の略称（接頭辞除去済み） |
| `snap_date` | date | NN | 相場表の日付 |

### alembic_version（マイグレーション管理）

Alembic が管理する適用済みリビジョン。アプリは読み
書きしない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `version_num` | varchar(32) | PK | 適用済みリビジョンID |

## 設定キー（settings）

保存の正は `web/app/settings.py`。行が無いキーは既定値
で読む。数値キーは文字列化した数値、真偽キーは
`'true'` / `'false'`。

| キー | 型 | 既定 | 意味・導出 |
| --- | --- | --- | --- |
| `tax_rate` | 数値（割合） | 0.20315 | 源泉徴収税率。表示は%換算 |
| `target_dividend_total` | 数値（円） | 0 | 目標：年間配当予想（税引き前）。税引き後・月あたりは換算で出す |
| `target_yield_buy` | 数値（割合） | 0 | 目標：平均取得利回り |
| `target_yield_now` | 数値（割合） | 0 | 目標：平均配当利回り |
| `target_yield_portfolio` | 数値（割合） | 0.04 | 目標：保有株 配当利回り |
| `log_retention_days` | 数値（日） | 90 | 動作ログの保持期間 |
| `benefit_deadline_alert_days` | 数値（日） | 30 | 優待期限アラートの対象日数（0〜3650の範囲外は既定に戻す） |
| `otel_enabled` | 真偽 | false | OTLP/HTTP での外部送信の有効化 |
| `otel_endpoint` | 文字列 | 空 | OTLP コレクタのエンドポイント（接続先情報のためログに含めない） |
| `asset_items_initialized` | 文字列 | （行なし） | 資産の初期項目を用意済みであることの印。行があれば初期項目を再表示しない |
| `expense_items_initialized` | 文字列 | （行なし） | 費用の初期項目を用意済みであることの印。行があれば初期項目を再表示しない |
| `income_items_initialized` | 文字列 | （行なし） | 年間収入の必須項目（配当・分配金）を用意済みであることの印 |
| `asset_trend_editing_combination_id` | 文字列 | （行なし） | 資産推移グラフで編集中の組み合わせID。行が無い・消えた組み合わせを指す場合は先頭の組み合わせ |
| `swagger_enabled` | 真偽 | false | 開発者向けスイッチ。Swagger UI／ReDoc の表示 |
| `hide_result_dialog` | 真偽 | false | 操作結果のダイアログを表示しない。ONで成功結果ダイアログを対象名入りのトーストに置き換える（確認・エラー・インポート結果は常時表示） |
| `kpi_card_settings` | 文字列（JSON） | （行なし） | 保有銘柄一覧のKPIカードの表示／非表示・並び順・1行の表示項目数（`{columns, cards: [{id, visible}]}`）。行が無い・壊れている場合は既定（現行9枚を表示、追加5枚を非表示、1行3項目）。保存に無いカードは末尾へ非表示で足す |

導出値で保存しないもの：年間配当予想（税引き後）の目標は
`年間配当目標（税引き前）×（1 − 税率）`（四捨五入）、
月あたり配当（税引き後）の目標はその12分の1（四捨五入）
を表示時に換算する。保存行は持たない（旧キー
`target_monthly_income`・`confirm_dialogs_enabled`・
`fetch_start_time`（夜間バッチ開始時刻、01:00 JST固定化に
伴い廃止、Issue #637）は廃止済みで、マイグレーションで
削除される）。

## 解析用DB（stock_analysis）

EDINET の開示書類インデックス、抽出済み財務系列の
キャッシュと抽出ジョブ、J-Quants 財務サマリーの蓄積を
置く。本体DBとはスキーマもマイグレーションも分離し、
銘柄コードをキーに揃える（ADR 011、016）。スキーマは
`analysis-index` サービス側が冪等に作成し、本体の
Alembic には入れない。web は参照と抽出依頼のみを行う。

### edinet_documents（EDINET開示書類インデックス）

EDINET API の書類一覧を日単位で蓄積した索引。
初期構築は過去10年分の走査で、以後は毎日01:00 JST に
日次差分を取る。列は API 応答の項目の写しで、
`stock_code` だけ正規化した導出列である。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `doc_id` | text | PK | 書類管理番号（docID） |
| `edinet_code` | text | | 提出者の EDINET コード |
| `sec_code` | text | | 証券コード（APIの生値。5桁形式など） |
| `stock_code` | text | | 導出：`sec_code` を4桁英数字の銘柄コードへ正規化した値。検索キー |
| `doc_type_code` | text | | 書類種別コード |
| `period_start` | date | | 対象期間の開始日 |
| `period_end` | date | | 対象期間の終了日 |
| `submit_datetime` | timestamptz | | 提出日時 |
| `filer_name` | text | | 提出者名 |
| `doc_description` | text | | 書類の説明 |
| `parent_doc_id` | text | | 親書類の docID（訂正報告書など） |
| `csv_flag` | boolean | NN、既定 false | CSV形式の書類があるかどうか |
| `xbrl_flag` | boolean | NN、既定 false | XBRL形式の書類があるかどうか |
| `legal_status` | text | | 法的根拠の状態（APIの生値） |
| `withdrawal_status` | text | | 取下げの状態（APIの生値） |
| `issuer_edinet_code` | text | | 発行会社の EDINET コード（大量保有関係の対象会社。Issue #983） |
| `subject_edinet_code` | text | | 対象会社の EDINET コード（公開買付関係。意見表明報告書では買付者側を指す。Issue #983） |
| `form_code` | text | | 様式コード（APIの生値。Issue #983） |
| `ordinance_code` | text | | 府令コード（APIの生値。Issue #983） |
| `current_report_reason` | text | | 臨時報告書の提出理由（APIの生値。Issue #983） |

追加5列は過去分のうち対象種別（第三者提出10種別）を含む
提出日の再取得で埋めた分と今後の取得分だけに入り、それ
以外の過去分は空のままになる。

インデックス：`edinet_documents_stock_code_idx`
（`stock_code`）、`edinet_documents_issuer_edinet_code_idx`
（`issuer_edinet_code`）、
`edinet_documents_subject_edinet_code_idx`
（`subject_edinet_code`）、`edinet_documents_type_submit_idx`
（`doc_type_code`, `submit_datetime`）、
`edinet_documents_edinet_stock_idx`（`edinet_code`,
`submit_datetime` 降順、銘柄コードのある行だけの部分
インデックス。EDINETコードから銘柄コードへの対応を引く）。

### edinet_document_list_backfill（書類一覧の再取得記録）

第三者提出分の過去分を埋めるため書類一覧を再取得した日の
記録（Issue #983）。再取得しても発行会社・対象会社の
コードが空の書類で同じ日を繰り返し取得しないために持つ。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `day` | date | PK | 再取得した対象日 |
| `document_count` | integer | NN、既定 0 | その日の書類一覧の件数 |
| `fetched_at` | timestamptz | NN、既定 now() | 再取得日時 |

### edinet_index_progress（EDINETインデックス取得の進捗）

1行だけを持つ。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | integer | PK | 行ID（単一行） |
| `last_fetched_date` | date | | 取得済みの最新の対象日（差分の起点） |
| `updated_at` | timestamptz | | 最終更新日時 |

### edinet_financial_series（EDINET財務系列キャッシュ）

開示書類から抽出した財務系列のキャッシュ。実績の正は
EDINET であり、本表はその抽出結果の保存である。
対象書類が変われば再抽出で置き換わる。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `stock_code` | text | PK | 銘柄コード |
| `period_kind` | text | PK | 期間種別（`annual`＝通期／`interim`＝中間期） |
| `period_end` | date | PK | 対象期間の終了日 |
| `period_start` | date | | 対象期間の開始日 |
| `basis` | text | | 連結・単体の別（`consolidated`／`non_consolidated`） |
| `accounting_standard` | text | | 会計基準（日本基準／IFRSなど） |
| `values` | jsonb | NN | 抽出値。項目キー（正は `web/app/edinet_financial_items.py` の `ITEM_KEYS`、58項目）→数値。単位は円（EPS・1株配当は円/株、発行済株式総数・自己株式数は株で、小数表記の書類では端数を保持する）。評価・換算差額等は日本基準だけ抽出し、IFRSでは行なし（親会社帰属持分へ足さない）。自己株式数はメンバーなし合計行だけ。損益・貸借・キャッシュフローの内訳（#941）の定義分け：経常利益は日本基準だけ（IFRSは行なし）。税引前利益のIFRS分は継続事業からの税引前利益。営業債権及びその他の債権・営業債務及びその他の債務はIFRSの表示で、売上債権・仕入債務とは別キー。IFRSの投資有価証券は表示がほぼ無く、その他の金融資産で補わない。日本基準の棚卸資産は合計行、無ければ商品及び製品（商品／製品）＋仕掛品＋原材料及び貯蔵品（原材料／貯蔵品）＋販売用不動産（仕掛販売用不動産を含む）の合算。売上債権は受取手形＋売掛金＋電子記録債権（営業）の合算（契約資産は含めない。合計行しか無い書類では合計行＋電子記録債権で、受取手形・売掛金及び契約資産の合計行の場合は契約資産込み）。仕入債務は支払手形＋買掛金＋電子記録債務（営業）の合算（合計行しか無い書類では合計行＋電子記録債務）。法人税支払額は支払行と還付行が別にある書類では純額。利息・配当の受取額のIFRS分は合算行が無ければ利息と配当の分離表示の合算。利息支払額のIFRS分は営業・財務表示の合算。株式発行収入の日本基準分は通常の発行と新株予約権行使による発行の合算（非支配株主からの払込みは含めない）。キャッシュフローの支払系は支出が負、受取・発行収入は正。自己株式取得額・株式発行収入は行なしを0で埋めず `absent_items` に入れ、財務キャッシュフローの合計行が取れている期間では実施なし、取れていない期間では欠損と解釈する。特別利益・特別損失は日本基準だけ抽出し、IFRSでは行なし（#943、蓄積のみで文脈へ供給しない） |
| `dividend_window` | jsonb | | 有報の提出会社（単体）の経営指標等の表から抽出した1株配当（年間配当は特別配当込み・中間配当）の5年窓（当期＋過去4期、古い順）。年度期間の当期行だけが持ち、前期行・中間期行は空配列。旧キャッシュ行はNULLで、再抽出で埋まる（#523） |
| `segment_sales` | jsonb | | セグメント別外部顧客向け売上高。`total_external_sales`（合計、円）と `segments`（メンバーキー・種別 `reportable`／`other`／`reconciling`・外部顧客向け売上高（円、値が「－」の行はNULL）・日本語名 `name`（ラベルファイルから引けた報告セグメントのみ、#976）の列、書類の行順）。小計メンバーは保持しない。セグメント開示が無い期間は空の列と合計NULL。旧キャッシュ行はNULLで、再抽出で埋まる（#942） |
| `absent_items` | jsonb | NN | 書類に無かった項目キーの一覧。`values` と合わせて全項目キーを対象にする |
| `source_doc_id` | text | | 抽出元の書類（docID） |
| `source_doc_description` | text | | 抽出元書類の説明 |
| `source_submit_datetime` | timestamptz | | 抽出元書類の提出日時 |
| `extracted_at` | timestamptz | NN、既定 now() | 抽出日時 |

### edinet_financial_extractions（EDINET財務抽出の状態）

銘柄ごとの抽出結果の鮮度判定に使う。インデックス側の
対象書類と突き合わせ、古ければ再抽出を依頼する。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `stock_code` | text | PK | 銘柄コード |
| `status` | text | NN | 抽出状態 |
| `reason` | text | | 状態の理由（抽出できなかった場合など） |
| `source_doc_ids` | jsonb | NN | 抽出に使った書類の docID 一覧 |
| `mapping_version` | integer | | 抽出時の項目対応表の版（`EXTRACTION_MAPPING_VERSION`）。版が上がると再抽出対象になる |
| `extracted_at` | timestamptz | NN、既定 now() | 抽出日時 |

### edinet_financial_jobs（EDINET財務抽出ジョブ）

web からの抽出依頼の受け口。実行は `analysis-index`
側が担う。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | bigint（identity） | PK | ジョブID |
| `stock_code` | text | NN | 対象の銘柄コード |
| `status` | text | NN | 状態（`pending`／`running`／`done`／`failed`） |
| `reason` | text | | 状態の理由 |
| `requested_at` | timestamptz | NN、既定 now() | 依頼日時 |
| `updated_at` | timestamptz | NN、既定 now() | 最終更新日時 |

一意制約：`edinet_financial_jobs_active_idx`。
`status` が `pending` / `running` の行は銘柄ごとに
1件だけ（部分一意インデックス）。

### edinet_qualitative_history（EDINET定性情報の履歴）

有報の定性情報を、財務系列抽出が取得する同じ書類CSVから
抽出して書類ごとに履歴で保持する（#541、#943で文章
ブロックまで、#973で明細表まで拡張）。財務系列の
置き換えでは消さず、変化を後から読み取れる形にする。
AI相談文脈へ渡すのは
`CONSULTATION_SUPPLIED_QUALITATIVE_ITEM_KEYS`（27項目すべて）の
最新有報の分で、文章項目は項目別の上限付き抜粋、構造化項目は
単位を明示した表・行で出す。AIスクリーニングの常時文脈は
`SUPPLIED_QUALITATIVE_ITEM_KEYS` の従来7項目のままで、
財務系列ツールでの補完取得は27項目すべてを対象にする。
最新有報に無い項目は対象外、履歴が無い項目は不足として
明示し、古い書類で補わない。
供給は現在の選定書類（取り下げ等で選定から外れた書類を
含まない）かつ抽出に使った書類の行に限り、選定から
外れた書類の行も履歴としては残す。
訂正書類に無い項目は親書類で補って訂正書類の
スナップショットとし、親書類自身の分も残す。行なし・
空の項目も `text_value` NULL の行として残し、「最新
有報に無かった」ことと「未抽出」を区別する。半期
報告書は入れない。米国基準等で財務系列が対象外でも
保持する（定性情報は会計基準によらないため）。

項目キー（正は `web/app/edinet_financial_items.py` の
`QUALITATIVE_ITEM_KEYS`、27項目）：`dividend_policy`
（配当政策）、`business_description`（事業の内容）、
`major_shareholders`（大株主）、
`shareholding_by_category`（所有者別状況）、
`business_policy`（経営方針）に加え、
`business_risks`（事業等のリスク）、
`management_analysis`（MD&A）、
`sustainability`（サステナビリティの考え方・取組）、
`corporate_governance`（コーポレート・ガバナンスの概要）、
`affiliated_entities`（関係会社の状況）、
`capital_expenditures_overview`（設備投資等の概要）、
`research_and_development_activities`（研究開発活動）、
`critical_contracts`（重要な契約等）、
`subsequent_events`（重要な後発事象、連結注記。IFRS注記
含む）、`subsequent_events_nonconsolidated`（重要な後発
事象、単体注記。連結と文面が違うため分ける）、
`employees`（従業員の状況の文面と構造化行）、
`research_and_development_expenses`（研究開発費）に加え、
明細表（#973）として `policy_shareholdings`（政策保有
株式）、`directors_remuneration`（役員報酬の文面と区分別
構造化行）、`audit_fees`（監査報酬）、`outside_directors`
（社外役員。社外取締役比率の構造化行は無いため文面のみ）、
`borrowings_schedule`／
`borrowings_schedule_nonconsolidated`（借入金等明細表、
連結／単体の文面）、`corporate_bonds_schedule`／
`corporate_bonds_schedule_nonconsolidated`（社債明細表、
連結／単体の文面）、`major_customers`（主要顧客情報。
受注高・受注残高の標準タグは無いため文面のみ）、
`ghg_emissions`（GHG排出量）。

構造化行の形：大株主は順位・名称・所有株式数・割合の
配列。従業員は連結・単体の従業員数、平均年齢・平均勤続
年数（年・月）、平均年間給与、管理職に占める女性労働者
の割合、男女の賃金の差異（全労働者・正規・非正規）で、
割合は小数（0.12＝12%）。所有者別状況は文面に加え、
1単元の株式数・単元未満株式数と、区分ごとの所有株式数
（単元）・割合（小数）の配列を持つ。研究開発費は金額
（円）と出所（`activities`＝研究開発活動の行、
`included_in_general_and_administrative_and_manufacturing`
＝一般管理費及び当期製造費用に含まれる研究開発費の行）
を持ち、販管費内の研究開発費は範囲が違うため使わない。
明細表の構造化行の形：政策保有株式は提出会社とグループ内
最大保有会社（会社名付き）ごとに、非上場／その他別の
銘柄数・貸借対照表計上額・増加／減少の銘柄数と取得／
売却価額・増加理由の要約、特定投資株式の明細（順位・
銘柄名・株式数と前期株式数・計上額と前期計上額・保有
目的・相手方保有の有無・注記）の配列、純投資目的の
銘柄数・計上額（前期分を含む）・配当・売却損益・評価
損益を持つ。役員報酬は区分メンバーキーごとの人数・
総額（円）と、要素のローカル名をキーにした内訳金額
（円）の配列。監査報酬は監査／非監査×提出会社／連結
子会社／合計とネットワークファーム分の同じ組み合わせを
当期・前期で持つ（円）。主要顧客情報は当期文面を
`text_value` に、前期文面を構造化値に持つ。GHG排出量は
Scope1・Scope2・Scope1+2合計・Scope3・Scope1+2+3合計を
定義分けして当期・前期で持つ（tCO2e）。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `stock_code` | text | PK | 銘柄コード |
| `item_key` | text | PK | 定性情報の項目キー（上記27項目） |
| `source_doc_id` | text | PK | 抽出元の書類（docID） |
| `source_doc_description` | text | | 抽出元書類の説明 |
| `source_submit_datetime` | timestamptz | | 抽出元書類の提出日時 |
| `period_start` | date | | 対象期間の開始日 |
| `period_end` | date | | 対象期間の終了日 |
| `text_value` | text | | テキストブロックの文面（HTML除去・空白正規化済み）。行なし・空はNULL。大株主は構造化行がある場合、文面が住所の列を含むためNULLとし構造化行を正とする |
| `structured_value` | jsonb | | 構造化行（大株主・従業員・所有者別状況・研究開発費・明細表、上記の形）。住所は抽出・保存しない。文面だけの項目はNULL |
| `extracted_at` | timestamptz | NN、既定 now() | 抽出日時 |

### edinet_issuer_document_targets（別書類種別の蓄積対象）

発行者提出・第三者提出の別書類種別（下記）の蓄積対象の銘柄。夜間反映が
登録銘柄（stocks）と同期し、新規登録銘柄は翌日の同期から
対象になる。対象から外れた銘柄の蓄積済み行は消さない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `stock_code` | text | PK | 銘柄コード |
| `updated_at` | timestamptz | NN、既定 now() | 同期日時 |

### edinet_issuer_documents（別書類種別の蓄積状態）

臨時報告書・自己株券買付状況報告書・内部統制報告書・
四半期報告書・有価証券届出書・発行登録書とその訂正・追補
（発行者提出13種別、正は `web/app/edinet_issuer_store.py` の
`ISSUER_DOC_TYPES`）と、大量保有報告書・変更報告書とその
訂正、公開買付届出書・報告書・意見表明報告書・対質問回答
報告書とその訂正・撤回（第三者提出10種別、正は同
`THIRD_PARTY_DOC_TYPES`）を、
登録銘柄分について書類単位で蓄積した状態。第三者提出分は
対象会社のEDINETコード（種別ごとに発行会社欄・対象会社欄・
提出者のいずれか）から発行者提出書類の組で銘柄コードへ
引いて対応付ける（ADR 051）。訂正書類は親書類との関係を保って別書類として
持ち、訂正前の書類も消さない。取得できない書類、書類CSVが
無い書類（発行登録書の訂正は全件CSV・XBRLとも無い）、
取下げ等も状態として記録し、充足の分母から落とさない。
画面表示はせず、AI相談の文脈には蓄積書類索引（種別ごとの蓄積状況と直近書類）だけを供給し、本文は検索・取得ツール（`search_edinet_documents`／`get_edinet_document`）で必要時に引く。AIスクリーニングの常時文脈には索引を入れない（ツールは使える）（ADR 050・051・053）。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `doc_id` | text | PK | 書類管理番号（docID） |
| `stock_code` | text | NN | 対象銘柄の銘柄コード（第三者提出分は対応付けした対象銘柄で、提出者のものではない） |
| `doc_type_code` | text | NN | 書類種別コード |
| `parent_doc_id` | text | | 親書類の docID（訂正報告書など） |
| `period_start` | date | | 対象期間の開始日 |
| `period_end` | date | | 対象期間の終了日 |
| `submit_datetime` | timestamptz | | 提出日時 |
| `status` | text | NN | 状態（`ok`＝蓄積済み／`unavailable`＝閲覧期間切れ等で恒常的に取得不可／`failed`＝一時失敗、間隔を空けて再試行／`no_csv`＝書類CSVなし／`withdrawn`＝取下げ等） |
| `reason` | text | | 状態の理由（取得できなかった場合など） |
| `row_count` | integer | NN、既定 0 | 蓄積した行数（住所系の要素の除外後） |
| `mapping_version` | integer | | 抽出形式の版（`ISSUER_MAPPING_VERSION`）。版が上がると再取得対象になる |
| `attempts` | integer | NN、既定 0 | 取得を試みた回数 |
| `last_attempt_at` | timestamptz | | 最終試行日時 |
| `extracted_at` | timestamptz | | 蓄積日時（`ok` のときだけ） |

インデックス：`edinet_issuer_documents_stock_idx`
（`stock_code`, `doc_type_code`）。

### edinet_issuer_document_rows（発行者提出書類の全行）

書類CSV（type=5）のZIPに含まれる全CSV（本体と監査報告書）
の全行。要素ID・項目名・コンテキスト・単位・値をそのまま
保持し、項目の選別はしない。住所系の要素だけ抽出・保存
しない。将来の項目抽出はこの行から行い、再取得を伴わない。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `doc_id` | text | PK | 書類管理番号（docID） |
| `row_no` | integer | PK | 行番号（ファイル名順・行順、住所系の除外後の通し番号） |
| `csv_file_name` | text | NN | ZIP内のCSVファイル名 |
| `element_id` | text | NN | 要素ID |
| `item_name` | text | | 項目名 |
| `context_id` | text | | コンテキストID |
| `relative_year` | text | | 相対年度 |
| `consolidated_individual` | text | | 連結・個別 |
| `period_instant` | text | | 期間・時点 |
| `unit_id` | text | | ユニットID |
| `unit` | text | | 単位 |
| `value_text` | text | | 値（生の文字列。数値への変換は供給の段階で行う） |

インデックス：`edinet_issuer_document_rows_element_idx`
（`element_id`）。

### jquants_fins_summary（J-Quants財務サマリー）

J-Quants API v2 `/fins/summary` を開示単位で全銘柄分
蓄積する。無料枠は過去2年・12週間遅延。業績予想と
配当予想の正として使う（ADR 016・021）。切り出す予想項目は
連結の予想列のみで、単体のみ開示は対象外。応答の
全項目は `payload` に保持し、予想の主要項目だけを列に
切り出す。修正開示は別行として残る。

予想列の接頭辞：`f_`＝当期予想、`nx_f_`＝翌期予想。
金額は円、EPS・配当は1株あたり円。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `disc_no` | text | PK | 開示番号（DiscNo） |
| `code` | text | NN | 銘柄コード（APIの生値、5桁形式） |
| `stock_code` | text | | 導出：`code` を4桁英数字の銘柄コードへ正規化した値。検索キー |
| `disc_date` | date | NN | 開示日 |
| `disc_time` | time | | 開示時刻 |
| `doc_type` | text | | 開示書類種別（DocType） |
| `cur_per_type` | text | | 当期の期間種別（CurPerType） |
| `cur_fy_start` | date | | 当期会計年度の開始日 |
| `cur_fy_end` | date | | 当期会計年度の終了日 |
| `nxt_fy_start` | date | | 翌期会計年度の開始日 |
| `nxt_fy_end` | date | | 翌期会計年度の終了日 |
| `f_sales` | numeric | | 当期予想：売上高 |
| `f_op` | numeric | | 当期予想：営業利益 |
| `f_np` | numeric | | 当期予想：純利益 |
| `f_eps` | numeric | | 当期予想：EPS |
| `f_div_ann` | numeric | | 当期予想：年間配当（1株） |
| `f_div_fy` | numeric | | 当期予想：期末配当（1株） |
| `nx_f_sales` | numeric | | 翌期予想：売上高 |
| `nx_f_op` | numeric | | 翌期予想：営業利益 |
| `nx_f_np` | numeric | | 翌期予想：純利益 |
| `nx_f_eps` | numeric | | 翌期予想：EPS |
| `nx_f_div_ann` | numeric | | 翌期予想：年間配当（1株） |
| `nx_f_div_fy` | numeric | | 翌期予想：期末配当（1株） |
| `payload` | jsonb | NN | API応答の全項目（将来の項目追加で再取得が要らないように保持） |
| `fetched_at` | timestamptz | NN、既定 now() | 取得日時（再取得で更新） |

インデックス：`jquants_fins_summary_stock_code_idx`
（`stock_code`, `disc_date` 降順）。

### jquants_equities_master（J-Quants銘柄マスタ）

J-Quants API v2 `/equities/master` の最新基準日分を銘柄ごとに
蓄積する。無料枠の基準日は12週間遅延で、対象は東証上場銘柄
のみ。市場区分・業種（33業種）の正として使い、銘柄名は
EDINET 提出者名で引けない場合の補いに使う（ADR 021・033）。
応答の全項目は `payload` に保持する。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `code` | text | PK | 銘柄コード（APIの生値、5桁形式。Code） |
| `stock_code` | text | | 導出：`code` を4桁英数字の銘柄コードへ正規化した値。検索キー |
| `as_of_date` | date | NN | 基準日（Date、12週間遅延） |
| `name` | text | NN | 銘柄名（CoName） |
| `name_en` | text | | 銘柄名（英語、CoNameEn） |
| `sector17` | text | | 17業種コード（S17） |
| `sector17_name` | text | | 17業種名（S17Nm） |
| `sector33` | text | | 33業種コード（S33） |
| `sector33_name` | text | | 33業種名（S33Nm） |
| `scale_category` | text | | 規模区分（ScaleCat） |
| `market_code` | text | | 市場区分コード（Mkt） |
| `market_name` | text | | 市場区分名（MktNm、プライム等） |
| `margin_code` | text | | 信用区分コード（Mrgn） |
| `margin_name` | text | | 信用区分名（MrgnNm） |
| `product_category` | text | | 商品区分（ProdCat） |
| `payload` | jsonb | NN | 応答の全項目 |
| `fetched_at` | timestamptz | NN、既定 now() | 取得日時（再取得で更新） |

インデックス：`jquants_equities_master_stock_idx`
（`stock_code`, `as_of_date` 降順）。

### jquants_fetch_progress（J-Quants取得の進捗）

1行だけを持つ。日次差分と初回埋め（過去2年分）の
両方の進捗を持つ。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | integer | PK | 行ID（単一行） |
| `latest_fetched_date` | date | | 取得済みの最新の開示日（差分の起点） |
| `backfill_next_date` | date | | 初回埋めで次に取る開示日（新しい日から遡る） |
| `backfill_from_date` | date | | 初回埋めの最古日（開始時点の境界の2年前） |
| `updated_at` | timestamptz | | 最終更新日時 |

### jquants_daily_bars（J-Quants日足株価）

J-Quants API v2 `/equities/bars/daily` を日付単位で全銘柄分
蓄積する。無料枠は過去2年・12週間遅延。過去株価の補完として
使い、現在の株価の正は株式相場表のままである（ADR 026）。
payload は持たず、調整後終値は保存せず調整前終値×調整係数で
計算する。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `bar_date` | date | PK | 日付（Date） |
| `code` | text | PK | 銘柄コード（APIの生値、5桁形式） |
| `stock_code` | text | | 導出：`code` を4桁英数字の銘柄コードへ正規化した値。検索キー |
| `open` | numeric | | 始値（調整前、O） |
| `high` | numeric | | 高値（調整前、H） |
| `low` | numeric | | 安値（調整前、L） |
| `close` | numeric | | 終値（調整前、C）。約定のない日は空 |
| `volume` | numeric | | 出来高（Vo） |
| `turnover_value` | numeric | | 売買代金（Va、円） |
| `adj_factor` | numeric | | 調整係数（AdjFactor）。調整後終値＝`close`×`adj_factor` |
| `fetched_at` | timestamptz | NN、既定 now() | 取得日時（再取得で更新） |

インデックス：`jquants_daily_bars_stock_idx`
（`stock_code`, `bar_date` 降順）。

### jquants_daily_bars_progress（J-Quants日足取得の進捗）

1行だけを持つ。日次差分と初回埋め（過去2年分）の
両方の進捗を持つ。

| 列 | 型 | 制約 | 意味・導出 |
| --- | --- | --- | --- |
| `id` | integer | PK | 行ID（単一行） |
| `latest_fetched_date` | date | | 取得済みの最新の日付（差分の起点） |
| `backfill_next_date` | date | | 初回埋めで次に取る日付（新しい日から遡る） |
| `backfill_from_date` | date | | 初回埋めの最古日（開始時点の境界の2年前。取得可能範囲が進んで範囲外になった分は現在の境界の2年前へ切り上げる） |
| `updated_at` | timestamptz | | 最終更新日時 |
