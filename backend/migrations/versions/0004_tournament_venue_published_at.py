"""Tournament venue and unique names; publish date of public matches

Role features (2026-12-03): the Tournaments screen (FR13.2: name, dates and venue; names unique
per organizer) and the public match list, which shows and sorts by the publish date (FR3.1, FR3.3).
Matches that are already public get their last update time as publish date.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-03

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0004'
down_revision: str | Sequence[str] | None = '0003'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('tournaments', schema=None) as batch_op:
        batch_op.add_column(sa.Column('venue', sa.String(length=200), nullable=True))
        batch_op.create_unique_constraint('uq_tournaments_organizer_id_name', ['organizer_id', 'name'])
    with op.batch_alter_table('matches', schema=None) as batch_op:
        batch_op.add_column(sa.Column('published_at', sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE matches SET published_at = updated_at WHERE visibility = 'public'")


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('matches', schema=None) as batch_op:
        batch_op.drop_column('published_at')
    with op.batch_alter_table('tournaments', schema=None) as batch_op:
        batch_op.drop_constraint('uq_tournaments_organizer_id_name', type_='unique')
        batch_op.drop_column('venue')
