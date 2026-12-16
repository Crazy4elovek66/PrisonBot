"""Sprint 4 composite indexes and historical JSON 'null' cleanup.

Revision ID: 0002_sprint4_indexes_and_snapshot_cleanup
Revises: 0001_baseline_schema
Create Date: 2026-12-16 00:05:00
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0002_sprint4_idx_cleanup"
down_revision: Union[str, Sequence[str], None] = "0001_baseline_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS idx_player_snapshots_acc_created "
            "ON player_snapshots (account_id, created_at)"
        )
    )
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS idx_action_logs_acc_created "
            "ON action_logs (account_id, created_at)"
        )
    )
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS idx_boss_friend_damage_acc_created "
            "ON boss_friend_damage_logs (account_id, created_at)"
        )
    )
    op.execute(
        text(
            "CREATE INDEX IF NOT EXISTS idx_notifications_acc_created "
            "ON notifications (account_id, created_at DESC)"
        )
    )
    op.execute(
        text(
            "UPDATE player_snapshots SET raw_payload = NULL "
            "WHERE raw_payload IS NOT NULL AND raw_payload::text = 'null'"
        )
    )
    op.execute(
        text(
            "UPDATE action_logs SET details = NULL "
            "WHERE details IS NOT NULL AND details::text = 'null'"
        )
    )


def downgrade() -> None:
    op.execute(text("DROP INDEX IF EXISTS idx_boss_friend_damage_acc_created"))
