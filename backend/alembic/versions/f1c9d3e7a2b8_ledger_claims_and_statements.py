"""mirror Said vs Real (floor_claims) and Statement Math (floor_statement_months)

Revision ID: f1c9d3e7a2b8
Revises: e3b8f2a6c4d1
Create Date: 2026-12-21 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'f1c9d3e7a2b8'
down_revision: Union[str, None] = 'e3b8f2a6c4d1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _common():
    return [
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('sheet_row', sa.Integer(), nullable=False),
        sa.Column('lead_name', sa.String(512)),
        sa.Column('calendar_event_id', sa.String(256)),
        sa.Column('lead_uid', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('master_log_entries.lead_uid', ondelete='SET NULL'), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        'floor_claims', *_common(),
        sa.Column('said_on', sa.Date()),
        sa.Column('claim_type', sa.String(32)),
        sa.Column('merchant_said', sa.Text()),
        sa.Column('said_to', sa.String(64)),
        sa.Column('real', sa.Text()),
        sa.Column('verified_on', sa.Date()),
        sa.Column('verified_from', sa.String(256)),
        sa.Column('gap', sa.Text()),
        sa.Column('verdict', sa.String(32)),
        sa.Column('source', sa.String(64)),
        sa.Column('ingested_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    for col in ('sheet_row', 'calendar_event_id', 'lead_uid', 'said_on', 'claim_type', 'verdict'):
        op.create_index(f'ix_floor_claims_{col}', 'floor_claims', [col])

    op.create_table(
        'floor_statement_months', *_common(),
        sa.Column('bank', sa.String(128)),
        sa.Column('month', sa.Date()),
        sa.Column('deposits', sa.Numeric(14, 2)),
        sa.Column('revenue', sa.Numeric(14, 2)),
        sa.Column('end_balance', sa.Numeric(14, 2)),
        sa.Column('avg_balance', sa.Numeric(14, 2)),
        sa.Column('low_balance', sa.Numeric(14, 2)),
        sa.Column('low_date', sa.Date()),
        sa.Column('nsfs', sa.Integer()),
        sa.Column('lender_debits', sa.Text()),
        sa.Column('new_fundings', sa.Text()),
        sa.Column('flags', sa.Text()),
        sa.Column('source', sa.String(256)),
        sa.Column('ingested_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    for col in ('sheet_row', 'calendar_event_id', 'lead_uid', 'month'):
        op.create_index(f'ix_floor_statement_months_{col}', 'floor_statement_months', [col])


def downgrade() -> None:
    op.drop_table('floor_statement_months')
    op.drop_table('floor_claims')
