"""revert Docs Being Chased status back to Docs Owed

Revision ID: f8d3b5a7c2e4
Revises: e7c2a4f9d1b3
Create Date: 2026-11-02 17:30:00.000000

The prior rename (a1c9e2f4b716) assumed "Docs Owed" was legacy text being
phased out via a Sheet dropdown pointed at "Docs Being Chased". Checked
against the real, live sheet today: "Docs Owed" is still the term
actually in use on current rows, not just historical ones (79 of 393 real
rows at last count) -- the rename never took hold in practice. Reverting
so the canonical enum value matches what the team actually types/selects.

"""
from typing import Sequence, Union

from alembic import op

revision: str = "f8d3b5a7c2e4"
down_revision: Union[str, None] = "e7c2a4f9d1b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TYPE master_log_status RENAME VALUE 'Docs Being Chased' TO 'Docs Owed'")


def downgrade() -> None:
    op.execute("ALTER TYPE master_log_status RENAME VALUE 'Docs Owed' TO 'Docs Being Chased'")
