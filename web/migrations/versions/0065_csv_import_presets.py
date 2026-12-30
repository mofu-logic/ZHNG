"""CSVインポートのカラム設定の名前付き保存テーブル（Issue #914）。

株式と投資信託で種類（kind）を分け、名前の重複は種類内のみ不可。
保存するのはカラム対応（mapping）＋ヘッダ行の有無＋証券会社。
証券会社は名前文字列で持ち、名称変更には追随するが、削除を
止める参照にはしない（削除済みを指す設定は選択時に選び直しを
促す）。
downgrade はテーブルごと落とす。
"""
from alembic import op

revision = "0065_csv_import_presets"
down_revision = "0064_public_pension_monthly"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS csv_import_presets("
        " id serial PRIMARY KEY,"
        " kind text NOT NULL"
        " CHECK (kind IN ('holdings', 'investment_trusts')),"
        " name text NOT NULL CHECK (btrim(name) <> ''),"
        " mapping jsonb NOT NULL,"
        " has_header boolean NOT NULL DEFAULT true,"
        " broker text NOT NULL,"
        " created_at timestamptz NOT NULL DEFAULT now(),"
        " updated_at timestamptz NOT NULL DEFAULT now(),"
        " UNIQUE (kind, name))"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS csv_import_presets")
