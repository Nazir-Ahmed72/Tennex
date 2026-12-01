"""jobs.runner: where a job is processed (local PC or Google Colab)

Phase 4b. Jobs that already started before this migration ran on this PC, so they are marked
'local'. Queued jobs keep NULL: they get a runner when they start.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-01

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0003'
down_revision: str | Sequence[str] | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('jobs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('runner', sa.String(length=10), nullable=True))
    op.execute("UPDATE jobs SET runner = 'local' WHERE status <> 'queued'")


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('jobs', schema=None) as batch_op:
        batch_op.drop_column('runner')
