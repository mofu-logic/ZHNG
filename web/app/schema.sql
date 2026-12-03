-- アプリのスキーマ定義。db.py が起動時にこのファイルを読み込み、
-- そのまま実行する。
-- 口座区分の許可リストは、このファイル内の目印を読み込み時に
-- app.config.ACCOUNT_TYPES から生成したリテラル列へ置換して
-- 差し込む。許可値の正の定義は ACCOUNT_TYPES 側にあり、この
-- ファイルへ値は複写しない。
CREATE TABLE IF NOT EXISTS stocks(
  code text PRIMARY KEY, name text NOT NULL, market text);
CREATE TABLE IF NOT EXISTS holdings(
  id serial PRIMARY KEY, code text NOT NULL,
  account_type text NOT NULL
    CONSTRAINT holdings_account_type_allowlist
    CHECK (account_type IN (__ACCOUNT_TYPE_LIST__)),
  avg_price numeric NOT NULL, shares integer NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS holdings_code_account_uidx
  ON holdings (code, account_type);
CREATE TABLE IF NOT EXISTS buy_lots(
  id serial PRIMARY KEY, code text, name text, avg_price numeric, shares integer,
  purchase_date date, policy text, trigger_note text, note text,
  status text DEFAULT '約定済');
CREATE TABLE IF NOT EXISTS sales(
  id serial PRIMARY KEY, code text, name text, buy_price numeric,
  sell_price numeric, sell_shares integer,
  executed_shares integer DEFAULT 0, order_start_date date, executed_date date,
  profit numeric, status text DEFAULT '注文中', memo text);
CREATE TABLE IF NOT EXISTS dividend_benefits(
  code text PRIMARY KEY, dividend_forecast numeric, dividend_auto numeric,
  benefit_value numeric, benefit_desc text,
  funding_target boolean, judgment_on date, judgment_note text);
CREATE TABLE IF NOT EXISTS price_points(
  id serial PRIMARY KEY, code text NOT NULL, captured_at timestamptz NOT NULL,
  price numeric NOT NULL, day_high numeric, day_low numeric,
  volume bigint);
CREATE TABLE IF NOT EXISTS settings(key text PRIMARY KEY, value text);
CREATE TABLE IF NOT EXISTS fetch_runs(
  id serial PRIMARY KEY, started_at timestamptz, finished_at timestamptz,
  ok_count integer, ng_count integer, note text);
ALTER TABLE fetch_runs ADD COLUMN IF NOT EXISTS total_count integer;
ALTER TABLE fetch_runs ADD COLUMN IF NOT EXISTS done_count integer DEFAULT 0;
CREATE TABLE IF NOT EXISTS dividend_changes(
  id serial PRIMARY KEY, run_id integer, code text NOT NULL,
  old_div numeric, new_div numeric, changed_at timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS daily_snapshots(
  code text NOT NULL, snap_date date NOT NULL,
  close_price numeric, prev_close numeric, open_price numeric,
  day_high numeric, day_low numeric, volume bigint,
  market_cap_m numeric, dividend_forecast numeric, dividend_yield numeric,
  per numeric, pbr numeric, equity_ratio numeric,
  PRIMARY KEY (code, snap_date));
CREATE TABLE IF NOT EXISTS app_logs(
  id serial PRIMARY KEY, ts timestamptz NOT NULL, severity text,
  severity_number integer, body text, attributes jsonb,
  trace_id text, span_id text);
CREATE INDEX IF NOT EXISTS app_logs_ts_idx ON app_logs(ts DESC);
CREATE TABLE IF NOT EXISTS candidates(
  code text PRIMARY KEY, added_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS benefit_memos(
  code text PRIMARY KEY, shareholder_no text,
  deadline_1 date, deadline_2 date,
  delivery_waiting boolean NOT NULL DEFAULT FALSE, status text,
  form_arrival_1 date, form_arrival_2 date,
  item_arrival_1 date, item_arrival_2 date);
CREATE TABLE IF NOT EXISTS holding_events(
  id serial PRIMARY KEY, code text NOT NULL,
  account_type text NOT NULL
    CONSTRAINT holding_events_account_type_allowlist
    CHECK (account_type IN (__ACCOUNT_TYPE_LIST__)),
  kind text NOT NULL, source_type text NOT NULL, source_id integer,
  delta_shares integer NOT NULL,
  shares_before integer NOT NULL, shares_after integer NOT NULL,
  avg_price_before numeric, avg_price_after numeric,
  reverses_event_id integer, created_at timestamptz NOT NULL DEFAULT now());
ALTER TABLE buy_lots ADD COLUMN IF NOT EXISTS account_type text;
ALTER TABLE buy_lots ADD COLUMN IF NOT EXISTS order_start_date date;
ALTER TABLE buy_lots ADD COLUMN IF NOT EXISTS executed_date date;
ALTER TABLE buy_lots ADD COLUMN IF NOT EXISTS executed_shares integer;
-- 買いの日付の移行（既存DB向け。冪等：移行済みの行は executed_date が
-- 入っているため対象にならない）。従来の買付日（purchase_date）を
-- 約定日（executed_date）として引き継ぐ。注文日は移行元が無いため
-- 空（NULL）のまま。purchase_date 自体は移行元として残す。
UPDATE buy_lots SET executed_date = purchase_date
  WHERE executed_date IS NULL AND purchase_date IS NOT NULL;
-- 買いの約定株数の移行（既存DB向け。冪等：executed_shares が NULL の
-- 行だけを対象にする）。移行前の行は約定状態だけが手がかりで、
-- 約定済みの行は注文株数（shares）の全部が約定したものとして埋め、
-- それ以外の行は 0 にする。埋めないと表で「0 / 注文株数」と表示され、
-- 約定済みの購入が未約定に見える。
UPDATE buy_lots SET executed_shares = shares
  WHERE executed_shares IS NULL AND status = '約定済';
UPDATE buy_lots SET executed_shares = 0
  WHERE executed_shares IS NULL AND status IS DISTINCT FROM '約定済';
ALTER TABLE buy_lots ADD COLUMN IF NOT EXISTS cancelled_at timestamptz;
ALTER TABLE sales ADD COLUMN IF NOT EXISTS account_type text;
ALTER TABLE sales ADD COLUMN IF NOT EXISTS cancelled_at timestamptz;
ALTER TABLE candidates ADD COLUMN IF NOT EXISTS policy text;
ALTER TABLE candidates ADD COLUMN IF NOT EXISTS memo text;
ALTER TABLE candidates ADD COLUMN IF NOT EXISTS target_price numeric;
ALTER TABLE dividend_benefits ADD COLUMN IF NOT EXISTS policy text;
ALTER TABLE dividend_benefits ADD COLUMN IF NOT EXISTS created_on date DEFAULT CURRENT_DATE;
ALTER TABLE stocks ADD COLUMN IF NOT EXISTS industry text;
ALTER TABLE stocks ADD COLUMN IF NOT EXISTS industry_fetched_on date;
-- 口座区分の移行（既存DB向け。すべて冪等で、起動のたびに走っても
-- 安全な形にしてある）。口座区分は許可リスト（ACCOUNT_TYPES）の
-- 値だけを許し、保有とその変更記録では NULL を許さない。買い・
-- 売り履歴では NULL（保有に連動しない印）は従来どおり許す。
-- SET NOT NULL は繰り返し実行してもエラーにならない。
ALTER TABLE holdings ALTER COLUMN account_type SET NOT NULL;
ALTER TABLE holding_events ALTER COLUMN account_type SET NOT NULL;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                 WHERE conname = 'holdings_account_type_allowlist') THEN
    ALTER TABLE holdings ADD CONSTRAINT holdings_account_type_allowlist
      CHECK (account_type IN (__ACCOUNT_TYPE_LIST__));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                 WHERE conname = 'holding_events_account_type_allowlist') THEN
    ALTER TABLE holding_events
      ADD CONSTRAINT holding_events_account_type_allowlist
      CHECK (account_type IN (__ACCOUNT_TYPE_LIST__));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                 WHERE conname = 'buy_lots_account_type_allowlist') THEN
    ALTER TABLE buy_lots ADD CONSTRAINT buy_lots_account_type_allowlist
      CHECK (account_type IS NULL
             OR account_type IN (__ACCOUNT_TYPE_LIST__));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                 WHERE conname = 'sales_account_type_allowlist') THEN
    ALTER TABLE sales ADD CONSTRAINT sales_account_type_allowlist
      CHECK (account_type IS NULL
             OR account_type IN (__ACCOUNT_TYPE_LIST__));
  END IF;
END $$;
-- 一意インデックスは部分インデックス（口座区分が NULL の行を対象
-- 外にする旧定義）から通常の一意インデックスへ張り替える。
-- CREATE ... IF NOT EXISTS では既存の部分定義は置き換わらないため、
-- 部分定義のときだけ落としてから作り直す。
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_indexes
             WHERE indexname = 'holdings_code_account_uidx'
               AND indexdef LIKE '%WHERE%') THEN
    DROP INDEX holdings_code_account_uidx;
  END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS holdings_code_account_uidx
  ON holdings (code, account_type);

-- 未使用カラムの削除（既存DB向け。カラム棚卸しで、コードでの
-- 読み書きが無く保持する意味も薄いと判断した14列を落とす。
-- すべて冪等で、起動のたびに走っても安全な形にしてある）。
ALTER TABLE holdings DROP COLUMN IF EXISTS custody_type;
ALTER TABLE holdings DROP COLUMN IF EXISTS lent_shares;
ALTER TABLE holdings DROP COLUMN IF EXISTS ordered_shares;
ALTER TABLE holdings DROP COLUMN IF EXISTS updated_at;
ALTER TABLE holding_events DROP COLUMN IF EXISTS custody_type_before;
ALTER TABLE holding_events DROP COLUMN IF EXISTS lent_shares_before;
ALTER TABLE holding_events DROP COLUMN IF EXISTS ordered_shares_before;
ALTER TABLE sales DROP COLUMN IF EXISTS purchase_date;
ALTER TABLE sales DROP COLUMN IF EXISTS shares;
ALTER TABLE daily_snapshots DROP COLUMN IF EXISTS source;
ALTER TABLE daily_snapshots DROP COLUMN IF EXISTS captured_at;
ALTER TABLE price_points DROP COLUMN IF EXISTS prev_close;
ALTER TABLE price_points DROP COLUMN IF EXISTS source;
ALTER TABLE dividend_benefits DROP COLUMN IF EXISTS info_updated_on;

-- Issue #127 基盤（売買履歴ライフサイクル再設計の新データモデル）。
-- 証券会社マスタと新モデルの列を追加する。すべて冪等で、起動の
-- たびに走っても安全な形にしてある。既存の列（shares_before /
-- shares_after / avg_price_before / avg_price_after /
-- reverses_event_id）は現行の連動コードがまだ使うため残す。
CREATE TABLE IF NOT EXISTS brokers(
  name text PRIMARY KEY);
ALTER TABLE holding_events ADD COLUMN IF NOT EXISTS broker text;
ALTER TABLE holding_events ADD COLUMN IF NOT EXISTS event_date date;
ALTER TABLE holding_events ADD COLUMN IF NOT EXISTS price numeric;
ALTER TABLE holding_events ADD COLUMN IF NOT EXISTS abs_shares integer;
ALTER TABLE holding_events ADD COLUMN IF NOT EXISTS abs_avg_price numeric;
ALTER TABLE holding_events ADD COLUMN IF NOT EXISTS corrects_event_id integer;
ALTER TABLE holding_events ADD COLUMN IF NOT EXISTS voided_at timestamptz;
ALTER TABLE holding_events ADD COLUMN IF NOT EXISTS not_in_baseline boolean NOT NULL DEFAULT FALSE;
-- 比率イベント（株式分割・併合）の倍率はこの列に持つ（Issue #128）。
ALTER TABLE holding_events ADD COLUMN IF NOT EXISTS ratio numeric;
-- 対になる株式イベント（移管など）をまとめる識別子（Issue #133 の土台）。
ALTER TABLE holding_events ADD COLUMN IF NOT EXISTS event_group_id text;
-- 倍率の分母・分子（Issue #133 レビュー要対応）。倍率を Decimal の商で
-- 保持すると循環小数になる比率（3→1 等）で端数判定と導出が壊れるため、
-- 導出と端数計算の正はこの分数（ratio_to / ratio_from）とする。
-- ratio 列への記録（後÷前の Decimal）も従来どおり続ける。
ALTER TABLE holding_events ADD COLUMN IF NOT EXISTS ratio_from integer;
ALTER TABLE holding_events ADD COLUMN IF NOT EXISTS ratio_to integer;
-- 新モデルでは基点イベント等が差分・前後の値を持たないため、
-- NOT NULL を外す。DROP NOT NULL は繰り返し実行しても安全。
ALTER TABLE holding_events ALTER COLUMN delta_shares DROP NOT NULL;
ALTER TABLE holding_events ALTER COLUMN shares_before DROP NOT NULL;
ALTER TABLE holding_events ALTER COLUMN shares_after DROP NOT NULL;
ALTER TABLE holdings ADD COLUMN IF NOT EXISTS broker text;
ALTER TABLE buy_lots ADD COLUMN IF NOT EXISTS broker text;
ALTER TABLE sales ADD COLUMN IF NOT EXISTS broker text;
-- 保有の一意インデックスを (code, account_type, broker) へ張り替える。
-- broker が NULL 同士の行も同一キーとして重複を弾くため、
-- NULLS NOT DISTINCT を付ける（通常の一意インデックスでは
-- NULL 同士は別物として扱われ、証券会社未指定の重複が通ってしまう）。
-- CREATE ... IF NOT EXISTS では既存の旧定義は置き換わらないため、
-- 旧定義（broker を含まない、または NULLS NOT DISTINCT を含まない）
-- のときだけ落としてから作り直す。
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_indexes
             WHERE indexname = 'holdings_code_account_uidx'
               AND (indexdef NOT LIKE '%broker%'
                    OR indexdef NOT LIKE '%NULLS NOT DISTINCT%')) THEN
    DROP INDEX holdings_code_account_uidx;
  END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS holdings_code_account_uidx
  ON holdings (code, account_type, broker) NULLS NOT DISTINCT;

-- Issue #137 取引日カレンダー。国民の祝日（内閣府CSVから取得）と、
-- 年次取得の状態（最終成功日と失敗フラグ）を保持する。
CREATE TABLE IF NOT EXISTS trading_holidays(
  holiday_date date PRIMARY KEY, name text);
CREATE TABLE IF NOT EXISTS trading_calendar_state(
  id integer PRIMARY KEY, last_success_date date,
  refresh_failed boolean NOT NULL DEFAULT FALSE);

-- Issue #112 購入候補の自己資本比率。PER・PBR と同じ
-- daily_snapshots に持つ（既存DB向け。冪等）。
ALTER TABLE daily_snapshots ADD COLUMN IF NOT EXISTS equity_ratio numeric;
