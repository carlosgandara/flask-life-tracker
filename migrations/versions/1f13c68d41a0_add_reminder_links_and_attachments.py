# migrations/versions/1f13c68d41a0_add_reminder_links_and_attachments.py
"""Add reminder links and attachments

Revision ID: 1f13c68d41a0
Revises: 5a0c2c699bc1
Create Date: 2026-11-28 13:16:39.998106

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '1f13c68d41a0'
down_revision = '5a0c2c699bc1'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'reminder_links',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('reminder_id', sa.Integer(), sa.ForeignKey('reminders.id'), nullable=False),
        sa.Column('original_date', sa.Date()),
        sa.Column('label', sa.String(120)),
        sa.Column('url', sa.String(2048), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_reminder_links_scope', 'reminder_links', ['owner_id', 'reminder_id', 'original_date', 'id'])
    op.create_table(
        'attachments',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('reminder_id', sa.Integer(), sa.ForeignKey('reminders.id'), nullable=False),
        sa.Column('original_date', sa.Date()),
        sa.Column('payment_id', sa.Integer(), sa.ForeignKey('payments.id')),
        sa.Column('filename', sa.String(180), nullable=False),
        sa.Column('content_type', sa.String(32), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('description', sa.Text()),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('size_bytes BETWEEN 1 AND 5242880', name='ck_attachment_size'),
        sqlite_autoincrement=True,
    )
    op.create_index('ix_attachments_payment', 'attachments', ['payment_id', 'owner_id', 'id'])
    op.create_index('ix_attachments_scope', 'attachments', ['owner_id', 'reminder_id', 'original_date', 'id'])
    op.create_table(
        'attachment_contents',
        sa.Column('attachment_id', sa.Integer(), sa.ForeignKey('attachments.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('data', sa.LargeBinary(), nullable=False),
    )


def downgrade():
    op.drop_table('attachment_contents')
    op.drop_table('attachments')
    op.drop_table('reminder_links')
    op.execute(sa.text("DELETE FROM history_events WHERE kind IN ('notes_updated', 'attachment_removed')"))
