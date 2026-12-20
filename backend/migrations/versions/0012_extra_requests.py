"""extra AI requests: people can ask for more, and an admin can give them some

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-20 18:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0012'
down_revision: Union[str, Sequence[str], None] = '0011'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('accounts', sa.Column('extra_requests', sa.Integer(), server_default='0', nullable=False))
    op.add_column('accounts', sa.Column('asked_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('accounts', sa.Column('asking', sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('accounts', 'asking')
    op.drop_column('accounts', 'asked_at')
    op.drop_column('accounts', 'extra_requests')
