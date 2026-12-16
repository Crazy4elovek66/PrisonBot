"""Baseline schema matching existing PostgreSQL 18 models (idempotent).

Revision ID: 0001_baseline_schema
Revises:
Create Date: 2026-12-16 00:00:00
"""
from typing import Sequence, Union

from alembic import op
from core.models import Base

revision: str = "0001_baseline_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind, checkfirst=True)


def downgrade() -> None:
    # Baseline schema is non-destructive; never drop live production tables on downgrade.
    pass
