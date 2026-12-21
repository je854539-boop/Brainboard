"""Touch Log column R: pitch angle

Revision ID: e3b8f2a6c4d1
Revises: d7a2c4e9f1b3
Create Date: 2026-12-21 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'e3b8f2a6c4d1'
down_revision: Union[str, None] = 'd7a2c4e9f1b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('floor_touch_events', sa.Column('angle', sa.String(96), nullable=True))


def downgrade() -> None:
    op.drop_column('floor_touch_events', 'angle')
