"""Color Log revisit date (floor_color_moves.revisit_on)

Revision ID: b3e8f2a6c1d7
Revises: a4d7e1c3b9f2
Create Date: 2026-12-22 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'b3e8f2a6c1d7'
down_revision: Union[str, None] = 'a4d7e1c3b9f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('floor_color_moves', sa.Column('revisit_on', sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column('floor_color_moves', 'revisit_on')
