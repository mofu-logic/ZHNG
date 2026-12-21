"""優待の手続きを単一レコードへ移す（Issue #625）。

履歴は取らず、銘柄に紐づいた単一レコードを上書きで回す。
属性と手続きは benefits 1テーブルに同居させたまま、旧2回分
スロット（期限1/2、申込書到着日1/2、優待品到着日1/2、配達
待ち、自由記述ステータス）を、株主番号／型（自動送付型・
申込型）／申込書到着日／申込期限／優待品到着日／申込状態
（未申込／配達待ち／到着済）／メモへ移す。

移行する回は直近の回とし、現行の表示する回と同じ選び方に
する: 期限がある回は期限で選ぶ（今日以降で最も近い期限の回、
両方とも過ぎていたら期限の遅い方）。期限が無い場合は申込書
到着日・優待品到着日の遅い方がある回。選んだ回の3つの日付を
組のまま移し、回を混ぜない。

型と申込状態は旧データから導く: 選んだ回に申込書到着日・
申込期限があるか配達待ちなら「申込型」、優待品到着日だけなら
「自動送付型」、手がかりが無ければ未設定。申込状態は配達待ち
なら「配達待ち」、選んだ回に優待品到着日があれば「到着済」、
申込型でそのどちらでもなければ「未申込」、手がかりが無ければ
未設定。自由記述ステータスはメモへ移す。

downgrade は単一レコードを1回目スロットへ戻す（型は戻り先が
無いため失われ、申込状態は配達待ちだけが配達待ちフラグへ
戻る）。
"""
from alembic import op

revision = "0041_benefit_single_record"
down_revision = "0040_candidate_judgment_to_stock"
branch_labels = None
depends_on = None

_NEW_COLUMNS = (
    "benefit_type text",
    "form_arrival_date date",
    "application_deadline date",
    "item_arrival_date date",
    "application_status text",
    "memo text",
)

_OLD_COLUMNS = (
    "deadline_1 date",
    "deadline_2 date",
    "delivery_waiting boolean NOT NULL DEFAULT false",
    "handling_status text",
    "form_arrival_1 date",
    "form_arrival_2 date",
    "item_arrival_1 date",
    "item_arrival_2 date",
)


def _add_columns(table, columns):
    op.execute(
        f"ALTER TABLE {table} "
        + ", ".join(f"ADD COLUMN IF NOT EXISTS {c}" for c in columns)
    )


def _drop_columns(table, columns):
    op.execute(
        f"ALTER TABLE {table} "
        + ", ".join(
            f"DROP COLUMN IF EXISTS {c.split()[0]}" for c in columns)
    )


def upgrade() -> None:
    _add_columns("benefits", _NEW_COLUMNS)
    # 再適用（alembic_version を落として head を当て直す既存テストの
    # 流儀）でも壊れないよう、移行元列がある場合だけ移す。
    op.execute(
        """
        DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'benefits'
                     AND column_name = 'deadline_1') THEN
            UPDATE benefits b SET
                form_arrival_date = s.form_arrival,
                application_deadline = s.deadline,
                item_arrival_date = s.item_arrival,
                benefit_type = CASE
                    WHEN s.form_arrival IS NOT NULL
                      OR s.deadline IS NOT NULL
                      OR b.delivery_waiting THEN '申込型'
                    WHEN s.item_arrival IS NOT NULL THEN '自動送付型'
                    ELSE NULL END,
                application_status = CASE
                    WHEN b.delivery_waiting THEN '配達待ち'
                    WHEN s.item_arrival IS NOT NULL THEN '到着済'
                    WHEN s.form_arrival IS NOT NULL
                      OR s.deadline IS NOT NULL THEN '未申込'
                    ELSE NULL END,
                memo = b.handling_status
            FROM (
                SELECT code,
                    CASE idx WHEN 1 THEN form_arrival_1
                             ELSE form_arrival_2 END AS form_arrival,
                    CASE idx WHEN 1 THEN deadline_1
                             ELSE deadline_2 END AS deadline,
                    CASE idx WHEN 1 THEN item_arrival_1
                             ELSE item_arrival_2 END AS item_arrival
                FROM (
                    SELECT *,
                        CASE
                        WHEN deadline_1 IS NOT NULL
                          OR deadline_2 IS NOT NULL THEN
                            CASE
                            WHEN deadline_1 >= today
                             AND (deadline_2 IS NULL
                               OR deadline_2 < today
                               OR deadline_1 <= deadline_2) THEN 1
                            WHEN deadline_2 >= today THEN 2
                            WHEN deadline_2 IS NULL
                              OR (deadline_1 IS NOT NULL
                              AND deadline_1 >= deadline_2) THEN 1
                            ELSE 2 END
                        WHEN GREATEST(form_arrival_2, item_arrival_2)
                           > GREATEST(form_arrival_1, item_arrival_1)
                          OR (GREATEST(form_arrival_1, item_arrival_1)
                                IS NULL
                              AND GREATEST(form_arrival_2,
                                           item_arrival_2)
                                IS NOT NULL) THEN 2
                        ELSE 1 END AS idx
                    FROM benefits,
                        (SELECT (now() AT TIME ZONE 'Asia/Tokyo')::date
                                AS today) t
                ) picked
            ) s
            WHERE s.code = b.code
              AND (b.deadline_1 IS NOT NULL OR b.deadline_2 IS NOT NULL
                   OR b.delivery_waiting
                   OR b.handling_status IS NOT NULL
                   OR b.form_arrival_1 IS NOT NULL
                   OR b.form_arrival_2 IS NOT NULL
                   OR b.item_arrival_1 IS NOT NULL
                   OR b.item_arrival_2 IS NOT NULL);
        END IF; END $$
        """
    )
    _drop_columns("benefits", _OLD_COLUMNS)


def downgrade() -> None:
    _add_columns("benefits", _OLD_COLUMNS)
    op.execute(
        """
        DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'benefits'
                     AND column_name = 'application_deadline') THEN
            UPDATE benefits SET
                deadline_1 = application_deadline,
                delivery_waiting =
                    COALESCE(application_status = '配達待ち', false),
                handling_status = memo,
                form_arrival_1 = form_arrival_date,
                item_arrival_1 = item_arrival_date;
        END IF; END $$
        """
    )
    _drop_columns("benefits", _NEW_COLUMNS)
