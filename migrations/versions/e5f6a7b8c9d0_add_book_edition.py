"""add book_edition: the same book in other languages

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-27 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'e5f6a7b8c9d0'
down_revision = 'd4e5f6a7b8c9'
branch_labels = None
depends_on = None


def upgrade():
    # Idempotent: the app's startup db.create_all() may already have created it.
    if sa.inspect(op.get_bind()).has_table('book_edition'):
        return
    op.create_table(
        'book_edition',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('book_id', sa.Integer(), sa.ForeignKey('book.id', ondelete='CASCADE'), nullable=False),
        sa.Column('lang', sa.String(length=5), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=True),
        sa.Column('isbn', sa.String(length=20), nullable=True),
        sa.Column('thumbnail', sa.String(length=500), nullable=True),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('manual', sa.Boolean(), nullable=False),
        sa.Column('checked_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('book_id', 'lang', name='uq_book_edition_book_lang'),
    )


def downgrade():
    op.drop_table('book_edition')
