# migrations/versions/846c0aa349f1_add_recurrence_and_occurrence_exceptions.py
"""Add recurrence and occurrence exceptions

Revision ID: 846c0aa349f1
Revises: d106acafc919
Create Date: 2026-11-28 12:42:37.919831

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '846c0aa349f1'
down_revision = 'd106acafc919'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('reminders') as batch_op:
        batch_op.add_column(sa.Column('repeat_unit', sa.String(length=8), nullable=True))
        batch_op.add_column(sa.Column('repeat_interval', sa.Integer(), server_default='1', nullable=False))
        batch_op.add_column(sa.Column('repeat_until', sa.Date(), nullable=True))
        batch_op.add_column(sa.Column('schedule_end', sa.Date(), nullable=True))
        batch_op.add_column(sa.Column('anchor_day', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('series_id', sa.Integer(), nullable=True))
        batch_op.create_index(batch_op.f('ix_reminders_series_id'), ['series_id'], unique=False)
        batch_op.create_foreign_key('fk_reminders_series_id', 'reminders', ['series_id'], ['id'])
    op.create_table(
        'occurrence_exceptions',
        sa.Column('reminder_id', sa.Integer(), nullable=False),
        sa.Column('original_date', sa.Date(), nullable=False),
        sa.Column('scheduled_date', sa.Date(), nullable=True),
        sa.Column('skipped', sa.Boolean(), nullable=False),
        sa.Column('overrides', sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(['reminder_id'], ['reminders.id']),
        sa.PrimaryKeyConstraint('reminder_id', 'original_date'),
    )
    op.create_index(
        'ix_occurrence_exceptions_scheduled_date', 'occurrence_exceptions', ['scheduled_date'],
    )


def downgrade():
    op.drop_table('occurrence_exceptions')
    # Remove self-references before SQLite batch mode rebuilds the table.
    reminders = sa.table('reminders', sa.column('series_id', sa.Integer()))
    op.execute(reminders.update().where(reminders.c.series_id.is_not(None)).values(series_id=None))
    with op.batch_alter_table('reminders') as batch_op:
        batch_op.drop_constraint('fk_reminders_series_id', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_reminders_series_id'))
        batch_op.drop_column('series_id')
        batch_op.drop_column('anchor_day')
        batch_op.drop_column('schedule_end')
        batch_op.drop_column('repeat_until')
        batch_op.drop_column('repeat_interval')
        batch_op.drop_column('repeat_unit')
