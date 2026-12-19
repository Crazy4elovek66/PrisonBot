"""Sprint OPT-3: persistent paid_sub_paused_at column on accounts.

Revision ID: 0003_opt3_paid_sub_paused_at
Revises: 0002_sprint4_idx_cleanup
Create Date: 2026-12-19 20:40:00
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0003_opt3_paid_sub_paused_at"
down_revision: Union[str, Sequence[str], None] = "0002_sprint4_idx_cleanup"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        text(
            "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS paid_sub_paused_at TIMESTAMPTZ NULL"
        )
    )
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_accounts_paid_sub_paused_at "
            "ON accounts (paid_sub_paused_at)"
        )
    )


def downgrade() -> None:
    op.execute(text("DROP INDEX IF EXISTS ix_accounts_paid_sub_paused_at"))
    op.execute(text("ALTER TABLE accounts DROP COLUMN IF EXISTS paid_sub_paused_at"))
