"""accounts: each person's role, status and tier

Everyone who already has data gets an account with complimentary access, so
nothing changes for them.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-20 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0011'
down_revision: Union[str, Sequence[str], None] = '0010'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Every table with student data at this point.
STUDENT_TABLES = [
    'profiles', 'user_skills', 'cards', 'issued_items', 'attempts', 'word_sentences',
    'coach_messages', 'coach_notes', 'ai_usage', 'confusions', 'placement_runs', 'user_params',
]


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'accounts',
        sa.Column('user_id', sa.String(length=64), nullable=False),
        sa.Column('email', sa.Text(), nullable=True),
        sa.Column('role', sa.String(length=16), server_default='student', nullable=False),
        sa.Column('status', sa.String(length=16), server_default='active', nullable=False),
        sa.Column('granted_tier', sa.String(length=16), nullable=True),
        sa.Column('granted_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('user_id'),
    )
    # Like every table (see 0002): no access through Supabase's Data API.
    op.execute('ALTER TABLE "accounts" ENABLE ROW LEVEL SECURITY')
    everyone = ' UNION '.join(f'SELECT user_id FROM {table}' for table in STUDENT_TABLES)
    op.execute(f"""
        INSERT INTO accounts (user_id, granted_tier, created_at)
        SELECT u.user_id, 'complimentary', COALESCE(p.created_at, now())
        FROM ({everyone}) u LEFT JOIN profiles p ON p.user_id = u.user_id
    """)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('accounts')
