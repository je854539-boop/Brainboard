"""add call_analysis to activity_event_type enum

Revision ID: b3f7d2a9c614
Revises: a9e4c2b7d815
Create Date: 2026-11-19 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op

revision: str = "b3f7d2a9c614"
down_revision: Union[str, None] = "a9e4c2b7d815"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ActivityEventType.CALL_ANALYSIS existed in Python but was never added
    # to the Postgres enum, so call_analysis.analyze_call's log_activity on
    # any lead-linked recording failed the whole commit at runtime (found by
    # running services/lead_calls.py against a real migrated database).
    # Same ADD VALUE pattern as 184d67a952e4 / 732ba8f05592.
    op.execute("ALTER TYPE activity_event_type ADD VALUE IF NOT EXISTS 'call_analysis'")


def downgrade() -> None:
    # Postgres has no DROP VALUE -- no-op, same as every other ADD VALUE
    # migration in this project.
    pass
