# migrations/versions/5a0c2c699bc1_add_payment_ledger.py
"""Add payment ledger

Revision ID: 5a0c2c699bc1
Revises: b5f5bb59f054
Create Date: 2026-11-28 13:03:31.691937

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '5a0c2c699bc1'
down_revision = 'b5f5bb59f054'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('reminders', sa.Column('expected_cents', sa.BigInteger()))
    op.add_column('reminders', sa.Column('obligation_cents', sa.BigInteger()))
    op.add_column('reminders', sa.Column('currency', sa.String(3), server_default='USD', nullable=False))
    op.create_table(
        'payments',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('reminder_id', sa.Integer(), sa.ForeignKey('reminders.id'), nullable=False),
        sa.Column('original_date', sa.Date()),
        sa.Column('scheduled_date', sa.Date()),
        sa.Column('amount_cents', sa.BigInteger(), nullable=False),
        sa.Column('expected_cents', sa.BigInteger()),
        sa.Column('obligation_cents', sa.BigInteger()),
        sa.Column('currency', sa.String(3), nullable=False),
        sa.Column('paid_at', sa.DateTime(), nullable=False),
        sa.Column('notes', sa.Text()),
        sa.Column('idempotency_key', sa.String(64), nullable=False),
        sa.Column('reverses_id', sa.Integer(), sa.ForeignKey('payments.id'), unique=True),
        sa.Column('completion_event_id', sa.Integer(), sa.ForeignKey('history_events.id'), unique=True),
        sa.Column('event_id', sa.Integer(), sa.ForeignKey('history_events.id'), nullable=False, unique=True),
        sa.CheckConstraint('amount_cents > 0', name='ck_payment_amount'),
        sa.CheckConstraint('expected_cents IS NULL OR expected_cents > 0', name='ck_payment_expected'),
        sa.UniqueConstraint('owner_id', 'idempotency_key', name='uq_payment_owner_key'),
    )
    op.create_index('ix_payments_owner_series_occurrence', 'payments', ['owner_id', 'reminder_id', 'original_date'])
    op.create_index('ix_payments_owner_time', 'payments', ['owner_id', 'paid_at'])


def downgrade():
    op.drop_table('payments')
    op.execute(sa.text("DELETE FROM history_events WHERE kind IN ('payment_recorded', 'payment_reversed')"))
    op.drop_column('reminders', 'currency')
    op.drop_column('reminders', 'obligation_cents')
    op.drop_column('reminders', 'expected_cents')
