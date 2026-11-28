# migrations/versions/b5f5bb59f054_add_occurrence_completion_and_history.py
"""Add occurrence completion and history

Revision ID: b5f5bb59f054
Revises: 846c0aa349f1
Create Date: 2026-11-28 12:51:02.560488

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b5f5bb59f054'
down_revision = '846c0aa349f1'
branch_labels = None
depends_on = None


def upgrade():
    history = op.create_table(
        'history_events',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('reminder_id', sa.Integer(), sa.ForeignKey('reminders.id'), nullable=False),
        sa.Column('kind', sa.String(24), nullable=False),
        sa.Column('original_date', sa.Date(), nullable=False),
        sa.Column('scheduled_date', sa.Date(), nullable=False),
        sa.Column('previous_date', sa.Date()),
        sa.Column('occurred_at', sa.DateTime()),
        sa.Column('title', sa.String(120), nullable=False),
        sa.Column('category', sa.String(24)),
        sa.Column('notes', sa.Text()),
    )
    op.create_index('ix_history_events_owner_time', 'history_events', ['owner_id', 'occurred_at', 'id'])
    op.create_index('ix_history_events_reminder_original', 'history_events', ['reminder_id', 'original_date'])
    op.create_table(
        'occurrence_completions',
        sa.Column('reminder_id', sa.Integer(), sa.ForeignKey('reminders.id'), primary_key=True),
        sa.Column('original_date', sa.Date(), primary_key=True),
        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('scheduled_date', sa.Date(), nullable=False),
        sa.Column('completed_at', sa.DateTime(), nullable=False),
        sa.Column('event_id', sa.Integer(), sa.ForeignKey('history_events.id'), nullable=False, unique=True),
    )
    op.create_index('ix_occurrence_completions_owner_id', 'occurrence_completions', ['owner_id'])
    op.add_column('reminders', sa.Column('one_time_original_date', sa.Date()))
    if not op.get_context().as_sql:
        backfill_exceptions(history)


def backfill_exceptions(history):
    reminders = sa.table(
        'reminders', sa.column('id', sa.Integer()), sa.column('owner_id', sa.Integer()),
        sa.column('title', sa.String()), sa.column('category', sa.String()),
    )
    exceptions = sa.table(
        'occurrence_exceptions', sa.column('reminder_id', sa.Integer()),
        sa.column('original_date', sa.Date()), sa.column('scheduled_date', sa.Date()),
        sa.column('skipped', sa.Boolean()), sa.column('overrides', sa.JSON()),
    )
    connection = op.get_bind()
    rows = connection.execute(sa.select(
        reminders.c.owner_id, reminders.c.title, reminders.c.category, exceptions,
    ).join_from(exceptions, reminders, reminders.c.id == exceptions.c.reminder_id))
    for batch in rows.partitions(250):
        entries = []
        for row in batch:
            fields = row.overrides or {}
            scheduled = row.scheduled_date or row.original_date
            kinds = []
            if scheduled != row.original_date:
                kinds.append('rescheduled')
            if row.skipped:
                kinds.append('skipped')
            if not kinds and fields:
                kinds.append('occurrence_updated')
            for kind in kinds:
                entries.append({
                    'owner_id': row.owner_id, 'reminder_id': row.reminder_id, 'kind': kind,
                    'original_date': row.original_date, 'scheduled_date': scheduled,
                    'previous_date': row.original_date if kind == 'rescheduled' else None,
                    'title': fields.get('title', row.title), 'category': fields.get('category', row.category),
                })
        if entries:
            connection.execute(history.insert(), entries)


def downgrade():
    op.drop_column('reminders', 'one_time_original_date')
    op.drop_table('occurrence_completions')
    op.drop_table('history_events')
