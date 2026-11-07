"""add agent_first (click-to-call) mode to dialer campaigns

Revision ID: a9e4c2b7d815
Revises: f8d3b5a7c2e4
Create Date: 2026-11-07 18:00:00.000000

Agent-first rings the rep's own phone first and dials the merchant only
once the rep answers, so faster per-rep pacing (30s) can't create
merchant-side dead air while reps also work the company dialer. Defaults
to false so every existing campaign keeps its merchant-first behavior.

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a9e4c2b7d815"
down_revision: Union[str, None] = "f8d3b5a7c2e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "dialer_campaigns",
        sa.Column("agent_first", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("dialer_campaigns", "agent_first")
