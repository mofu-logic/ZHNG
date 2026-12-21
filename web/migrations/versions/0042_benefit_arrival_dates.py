"""優待メモの届いた日を複数登録できるようにする（Issue #629）。

申込書到着日・優待品到着日は年2回分など複数あり得るため、
単一レコード（Issue #625）のまま date[] 配列カラム
（form_arrival_dates / item_arrival_dates、NOT NULL、既定は
空配列）で持ち、単数形の列は廃止する。テキスト連結・分解は
せず、別テーブルにも正規化しない。既存の単一日付は要素1つの
配列へ、null は空配列へ移す。他の項目は触らない。

再適用（stamp を戻して head を当て直す既存テストの流儀）では
0041 が単数形の列を空で足し戻すため、既存の配列を消さないよう
単数形の日付は配列へ和集合として足し込む形にする。

downgrade は最も古い日付を単数形の列へ戻す（2件目以降は
戻り先が無く失われる）。空配列は null へ戻る。
"""
from alembic import op

revision = "0042_benefit_arrival_dates"
down_revision = "0041_benefit_single_record"
branch_labels = None
depends_on = None

_PAIRS = (
    ("form_arrival_date", "form_arrival_dates"),
    ("item_arrival_date", "item_arrival_dates"),
)


def upgrade() -> None:
    op.execute(
        "ALTER TABLE benefits"
        " ADD COLUMN IF NOT EXISTS form_arrival_dates"
        " date[] NOT NULL DEFAULT '{}',"
        " ADD COLUMN IF NOT EXISTS item_arrival_dates"
        " date[] NOT NULL DEFAULT '{}'"
    )
    for singular, plural in _PAIRS:
        # 移行元（単数形）がある場合だけ移す。既存の配列は
        # 消さず、単数形の日付を昇順の和集合として足し込む。
        op.execute(
            "DO $$ BEGIN"
            " IF EXISTS (SELECT 1 FROM information_schema.columns"
            " WHERE table_name = 'benefits'"
            f" AND column_name = '{singular}') THEN"
            f" UPDATE benefits SET {plural} = CASE"
            f" WHEN {singular} IS NULL THEN {plural}"
            f" ELSE (SELECT array_agg(d ORDER BY d)"
            f" FROM (SELECT DISTINCT unnest({plural}) AS d"
            f" UNION SELECT {singular}) s) END;"
            " END IF; END $$"
        )
        op.execute(
            f"ALTER TABLE benefits DROP COLUMN IF EXISTS {singular}"
        )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE benefits"
        " ADD COLUMN IF NOT EXISTS form_arrival_date date,"
        " ADD COLUMN IF NOT EXISTS item_arrival_date date"
    )
    for singular, plural in _PAIRS:
        op.execute(
            "DO $$ BEGIN"
            " IF EXISTS (SELECT 1 FROM information_schema.columns"
            " WHERE table_name = 'benefits'"
            f" AND column_name = '{plural}') THEN"
            f" UPDATE benefits SET {singular} ="
            f" COALESCE({singular},"
            f" (SELECT min(d) FROM unnest({plural}) AS d));"
            " END IF; END $$"
        )
        op.execute(
            f"ALTER TABLE benefits DROP COLUMN IF EXISTS {plural}"
        )
