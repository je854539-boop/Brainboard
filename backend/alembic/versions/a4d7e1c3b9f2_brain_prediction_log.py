"""brain phase 5: prediction log (brain_predictions)

Revision ID: a4d7e1c3b9f2
Revises: f1c9d3e7a2b8
Create Date: 2026-12-21 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'a4d7e1c3b9f2'
down_revision: Union[str, None] = 'f1c9d3e7a2b8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'brain_predictions',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('pick_date', sa.Date(), nullable=False),
        sa.Column('made_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('lead_key', sa.String(300), nullable=False),
        sa.Column('calendar_event_id', sa.String(256)),
        sa.Column('lead_name', sa.String(512)),
        sa.Column('color', sa.String(32)),
        sa.Column('model_version', sa.String(64), nullable=False),
        sa.Column('model_mode', sa.String(16), nullable=False),
        sa.Column('p_1d', sa.Numeric(6, 4), nullable=False),
        sa.Column('p_3d', sa.Numeric(6, 4), nullable=False),
        sa.Column('p_7d', sa.Numeric(6, 4), nullable=False),
        sa.Column('p_14d', sa.Numeric(6, 4), nullable=False),
        sa.Column('rank', sa.Integer(), nullable=False),
        sa.Column('arm', sa.String(16), nullable=False),
        sa.Column('propensity', sa.Numeric(6, 4), nullable=False),
        sa.Column('reasons', postgresql.JSONB()),
        sa.Column('resolved_on', sa.Date()),
        sa.Column('worked_1d', sa.Boolean()),
        sa.Column('first_worked_on', sa.Date()),
        sa.Column('docs_on', sa.Date()),
        sa.Column('docs_7d', sa.Boolean()),
        sa.Column('docs_14d', sa.Boolean()),
        sa.UniqueConstraint('pick_date', 'lead_key', name='uq_brain_predictions_day_lead'),
    )
    for col in ('pick_date', 'lead_key', 'calendar_event_id', 'arm', 'resolved_on'):
        op.create_index(f'ix_brain_predictions_{col}', 'brain_predictions', [col])


def downgrade() -> None:
    op.drop_table('brain_predictions')
