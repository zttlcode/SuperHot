"""Per-user email notification recipients."""
from alembic import op
import sqlalchemy as sa

revision = 'c3f8a1b9d2e4'
down_revision = 'b6e2d9a14f03'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('users') as batch:
        batch.add_column(sa.Column('notify_emails', sa.JSON(), nullable=False, server_default='[]'))


def downgrade():
    with op.batch_alter_table('users') as batch:
        batch.drop_column('notify_emails')
