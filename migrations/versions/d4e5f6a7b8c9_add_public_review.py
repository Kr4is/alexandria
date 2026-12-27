"""add public_review to book

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-27 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'd4e5f6a7b8c9'
down_revision = 'c3d4e5f6a7b8'
branch_labels = None
depends_on = None


def upgrade():
    # Idempotent: the app's startup db.create_all() may already have added it.
    existing = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('book')}
    if 'public_review' not in existing:
        with op.batch_alter_table('book') as batch_op:
            batch_op.add_column(sa.Column('public_review', sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table('book') as batch_op:
        batch_op.drop_column('public_review')
