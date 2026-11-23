"""add calendar color (the floor's color code) to master log entries

Revision ID: c9e4a7d2b1f5
Revises: b3f7d2a9c614
Create Date: 2026-11-23 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c9e4a7d2b1f5'
down_revision: Union[str, None] = 'b3f7d2a9c614'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('master_log_entries', sa.Column('calendar_color_id', sa.String(length=8), nullable=True))
    op.add_column('master_log_entries', sa.Column('calendar_color_seen_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('master_log_entries', 'calendar_color_seen_at')
    op.drop_column('master_log_entries', 'calendar_color_id')
