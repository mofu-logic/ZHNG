"""公的年金を先頭へ移し、掛け金の列名を月額へ合わせる（Issue #117）。

公的年金は国民の義務のため基礎値として必須で、年金資産の先頭に
表示する。既存DBでは確定拠出年金・iDeCo・公的年金の順で登録
されているため、公的年金の sort_order を年金資産内の最小値より
前に是正する。他の項目の相対的な並びは変えない。公的年金が
無いDB（削除済み等）では並びについては何もしない。

掛け金は iDeCo が月額のため月額（円／月）で持つ。入力済みの
値は月額のまま入れた値であることが確認済みのため、値はその
ままにし、列名だけ annual_contribution_yen から
monthly_contribution_yen へ改名する（値変換なし）。
downgrade は列名を戻し、公的年金を年金資産の末尾へ戻す。

stamp を戻して再実行されても壊れないよう、列の改名は改名元列が
あるときだけ行い、並びの是正も必要なときだけ行う。
"""
from alembic import op

revision = "0021_monthly_contribution"
down_revision = "0020_asset_items"
branch_labels = None
depends_on = None


def _rename_check_constraint(old, new):
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM pg_constraint"
        f" WHERE conname = '{old}') THEN"
        f" ALTER TABLE asset_items RENAME CONSTRAINT {old} TO {new};"
        " END IF; END $$"
    )


def _column_exists(name):
    return (
        "EXISTS (SELECT 1 FROM information_schema.columns"
        " WHERE table_name = 'asset_items'"
        f" AND column_name = '{name}')"
    )


def upgrade() -> None:
    op.execute(
        "UPDATE asset_items SET sort_order = ("
        " SELECT COALESCE(min(sort_order), 1) - 1 FROM asset_items"
        " WHERE category = 'pension')"
        " WHERE category = 'pension' AND kind = 'public_pension'"
        " AND EXISTS (SELECT 1 FROM asset_items other"
        "  WHERE other.category = 'pension'"
        "  AND other.id <> asset_items.id"
        "  AND (other.sort_order < asset_items.sort_order"
        "   OR (other.sort_order = asset_items.sort_order"
        "    AND other.id < asset_items.id)))"
    )
    # 改名は旧列名が残っているときだけ。値は月額のまま入れた
    # 値なので変換しない。
    op.execute(
        "DO $$ BEGIN"
        f" IF {_column_exists('annual_contribution_yen')} THEN"
        "  ALTER TABLE asset_items"
        "   RENAME COLUMN annual_contribution_yen"
        "   TO monthly_contribution_yen;"
        " END IF; END $$"
    )
    _rename_check_constraint(
        "asset_items_annual_contribution_yen_check",
        "asset_items_monthly_contribution_yen_check",
    )


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN"
        f" IF {_column_exists('monthly_contribution_yen')} THEN"
        "  ALTER TABLE asset_items"
        "   RENAME COLUMN monthly_contribution_yen"
        "   TO annual_contribution_yen;"
        " END IF; END $$"
    )
    _rename_check_constraint(
        "asset_items_monthly_contribution_yen_check",
        "asset_items_annual_contribution_yen_check",
    )
    op.execute(
        "UPDATE asset_items SET sort_order = ("
        " SELECT COALESCE(max(sort_order), 0) + 1 FROM asset_items"
        " WHERE category = 'pension')"
        " WHERE category = 'pension' AND kind = 'public_pension'"
        " AND EXISTS (SELECT 1 FROM asset_items other"
        "  WHERE other.category = 'pension'"
        "  AND other.id <> asset_items.id"
        "  AND (other.sort_order > asset_items.sort_order"
        "   OR (other.sort_order = asset_items.sort_order"
        "    AND other.id > asset_items.id)))"
    )
