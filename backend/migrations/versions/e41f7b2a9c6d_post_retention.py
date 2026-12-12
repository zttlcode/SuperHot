"""Keep identifiers for expired posts with unknown publication dates."""
from alembic import op
import sqlalchemy as sa

revision = 'e41f7b2a9c6d'
down_revision = 'c3f8a1b9d2e4'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'expired_undated_posts',
        sa.Column('monitor_id', sa.String(length=32), sa.ForeignKey('monitors.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('platform_id', sa.String(length=100), primary_key=True),
    )


def downgrade():
    op.drop_table('expired_undated_posts')
