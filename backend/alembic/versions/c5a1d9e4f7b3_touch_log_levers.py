"""Touch Log levers (floor_touch_events.levers, col S)

Revision ID: c5a1d9e4f7b3
Revises: b3e8f2a6c1d7
Create Date: 2026-12-22 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c5a1d9e4f7b3'
down_revision: Union[str, None] = 'b3e8f2a6c1d7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('floor_touch_events', sa.Column('levers', sa.String(length=256), nullable=True))


def downgrade() -> None:
    op.drop_column('floor_touch_events', 'levers')
