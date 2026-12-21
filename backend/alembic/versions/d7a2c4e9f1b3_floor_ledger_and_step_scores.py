"""floor ledger mirror (Touch Log / Color Log / Deal History / Lender
Response) + Brain step-model scores

Revision ID: d7a2c4e9f1b3
Revises: c9e4a7d2b1f5
Create Date: 2026-12-21 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'd7a2c4e9f1b3'
down_revision: Union[str, None] = 'c9e4a7d2b1f5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _id():
    return sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True)


def _lead_fk(ondelete: str = 'SET NULL'):
    return sa.Column('lead_uid', postgresql.UUID(as_uuid=True), sa.ForeignKey('master_log_entries.lead_uid', ondelete=ondelete), nullable=True)


def _ingested():
    return sa.Column('ingested_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        'floor_touch_events', _id(),
        sa.Column('sheet_row', sa.Integer(), nullable=False),
        sa.Column('occurred_on', sa.Date()),
        sa.Column('occurred_time', sa.String(8)),
        sa.Column('lead_name', sa.String(512)),
        sa.Column('calendar_event_id', sa.String(256)),
        _lead_fk(),
        sa.Column('voice', sa.String(64)),
        sa.Column('line', sa.String(64)),
        sa.Column('alias', sa.String(64)),
        sa.Column('channel', sa.String(32)),
        sa.Column('result', sa.String(32)),
        sa.Column('handoff_chain', sa.String(256)),
        sa.Column('merchant_said', sa.Text()),
        sa.Column('promise_due', sa.String(64)),
        sa.Column('color_at_time', sa.String(32)),
        sa.Column('evidence', sa.Text()),
        sa.Column('source', sa.String(64)),
        _ingested(),
    )
    for col in ('sheet_row', 'occurred_on', 'calendar_event_id', 'lead_uid', 'result'):
        op.create_index(f'ix_floor_touch_events_{col}', 'floor_touch_events', [col])

    op.create_table(
        'floor_color_moves', _id(),
        sa.Column('sheet_row', sa.Integer(), nullable=False),
        sa.Column('seen_at', sa.DateTime(timezone=False)),
        sa.Column('lead_name', sa.String(512)),
        sa.Column('phone', sa.String(64)),
        sa.Column('old_color', sa.String(32)),
        sa.Column('new_color', sa.String(32)),
        sa.Column('stage', sa.String(128)),
        sa.Column('reason', sa.Text()),
        sa.Column('worked_by', sa.String(256)),
        _ingested(),
    )
    for col in ('sheet_row', 'seen_at', 'lead_name'):
        op.create_index(f'ix_floor_color_moves_{col}', 'floor_color_moves', [col])

    op.create_table(
        'floor_deal_milestones', _id(),
        sa.Column('sheet_row', sa.Integer(), nullable=False),
        sa.Column('occurred_on', sa.Date()),
        sa.Column('lead_name', sa.String(512)),
        sa.Column('calendar_event_id', sa.String(256)),
        _lead_fk(),
        sa.Column('stage', sa.String(48)),
        sa.Column('worked_by', sa.String(256)),
        sa.Column('lead_source', sa.String(256)),
        sa.Column('evidence', sa.Text()),
        sa.Column('color', sa.String(32)),
        _ingested(),
    )
    for col in ('sheet_row', 'occurred_on', 'calendar_event_id', 'lead_uid', 'stage'):
        op.create_index(f'ix_floor_deal_milestones_{col}', 'floor_deal_milestones', [col])

    op.create_table(
        'floor_lender_responses', _id(),
        sa.Column('sheet_row', sa.Integer(), nullable=False),
        sa.Column('occurred_on', sa.Date()),
        sa.Column('lead_name', sa.String(512)),
        sa.Column('calendar_event_id', sa.String(256)),
        _lead_fk(),
        sa.Column('stage', sa.String(32)),
        sa.Column('lender', sa.String(128)),
        sa.Column('amount', sa.String(64)),
        sa.Column('factor', sa.String(32)),
        sa.Column('term', sa.String(64)),
        sa.Column('declined_by', sa.String(32)),
        sa.Column('decline_reason', sa.Text()),
        sa.Column('hours_to_respond', sa.String(32)),
        sa.Column('chain', sa.String(256)),
        sa.Column('note', sa.Text()),
        _ingested(),
    )
    for col in ('sheet_row', 'occurred_on', 'calendar_event_id', 'lead_uid', 'stage'):
        op.create_index(f'ix_floor_lender_responses_{col}', 'floor_lender_responses', [col])

    op.create_table(
        'brain_step_scores', _id(),
        sa.Column('calendar_event_id', sa.String(256)),
        _lead_fk('CASCADE'),
        sa.Column('lead_name', sa.String(512)),
        sa.Column('step', sa.String(32), nullable=False),
        sa.Column('probability', sa.Numeric(5, 4), nullable=False),
        sa.Column('best_line', sa.String(64)),
        sa.Column('best_hour', sa.String(16)),
        sa.Column('reasons', postgresql.JSONB()),
        sa.Column('model_version', sa.String(64), nullable=False),
        sa.Column('mode', sa.String(16), nullable=False),
        sa.Column('training_set_size', sa.Integer(), nullable=False),
        sa.Column('holdout_auc', sa.Numeric(5, 4)),
        sa.Column('computed_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    for col in ('calendar_event_id', 'lead_uid', 'step', 'computed_at'):
        op.create_index(f'ix_brain_step_scores_{col}', 'brain_step_scores', [col])


def downgrade() -> None:
    op.drop_table('brain_step_scores')
    op.drop_table('floor_lender_responses')
    op.drop_table('floor_deal_milestones')
    op.drop_table('floor_color_moves')
    op.drop_table('floor_touch_events')
