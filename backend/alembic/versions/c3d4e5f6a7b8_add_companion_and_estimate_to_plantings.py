"""add is_companion and estimated_end_date to plantings

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-12-26 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'c3d4e5f6a7b8'
down_revision: Union[str, None] = 'b2c3d4e5f6a7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'plantings',
        sa.Column('is_companion', sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column('plantings', sa.Column('estimated_end_date', sa.Date(), nullable=True))
    # Completed plantings already had their estimate overwritten, so theirs stays unknown
    op.execute("UPDATE plantings SET estimated_end_date = end_date WHERE status != 'complete'")


def downgrade() -> None:
    op.drop_column('plantings', 'estimated_end_date')
    op.drop_column('plantings', 'is_companion')
