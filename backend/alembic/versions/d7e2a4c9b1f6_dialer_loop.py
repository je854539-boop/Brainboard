"""Dialer loop: frozen queue tier / reason / explore flag, Touch Log + Deal History writeback markers

Revision ID: d7e2a4c9b1f6
Revises: c5a1d9e4f7b3
Create Date: 2026-12-22 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'd7e2a4c9b1f6'
down_revision: Union[str, None] = 'c5a1d9e4f7b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('dialer_call_attempts', sa.Column('queue_tier', sa.String(length=8), nullable=True))
    op.add_column('dialer_call_attempts', sa.Column('queue_reason', sa.String(length=512), nullable=True))
    op.add_column('dialer_call_attempts', sa.Column('explore', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('dialer_call_attempts', sa.Column('touch_logged_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('dialer_call_attempts', sa.Column('lead_source_logged_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for col in ('lead_source_logged_at', 'touch_logged_at', 'explore', 'queue_reason', 'queue_tier'):
        op.drop_column('dialer_call_attempts', col)
