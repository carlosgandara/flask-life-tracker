# migrations/versions/91bf372e1c8a_create_reminders.py
"""Create reminders

Revision ID: 91bf372e1c8a
Revises: 2b41d4456a60
Create Date: 2026-11-28 12:30:09.070580

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '91bf372e1c8a'
down_revision = '2b41d4456a60'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'reminders',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('owner_id', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(length=120), nullable=False),
        sa.Column('scheduled_date', sa.Date(), nullable=False),
        sa.Column('scheduled_time', sa.Time(), nullable=True),
        sa.Column('category', sa.String(length=24), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('deleted_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['owner_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ix_reminders_owner_deleted_date', 'reminders', ['owner_id', 'deleted_at', 'scheduled_date'],
    )


def downgrade():
    op.drop_index('ix_reminders_owner_deleted_date', table_name='reminders')
    op.drop_table('reminders')
